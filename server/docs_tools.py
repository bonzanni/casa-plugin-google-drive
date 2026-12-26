"""Google Docs' tools, served by the server module handed to `register` (Docs design 2 to 6a): read_doc under
Google's name, the plugin's replace_in_doc and add_to_doc, add_image_to_doc behind the tap, Google's update_doc,
comment_on_doc and settle_doc_suggestions.

read_doc reads the whole document and lists it (`doc_model`); it never answers Google's prompt: when Google asks
first, the result says how to ask the user (`allow_reading`, to which it is added). The three text tools read the
document, plan their requests from that read (`doc_edits`) and send them once to Google's update_doc, tied to the
revision read, so that a document changed in between is refused by Google instead of edited in the wrong place.
update_doc sends the agent's own requests, held to the plugin's rules, tied to the revision it gives. Whatever stops a
write before it is sent reads "Not done:"; a write is done only on its own receipt (`doc_edits.judge`), and only
read_doc's result holds a revision.

The tools reach the server only through `_app`, so that this module never imports it: run as a script, the server
is `__main__`, and an import would build a second one."""
from typing import Annotated, Literal

from casa_google_signin import ConfirmationRequired, GoogleSignInNeeded
from pydantic import ConfigDict, Field, with_config
from typing_extensions import NotRequired, TypedDict

import doc_edits
import doc_model
import doc_threads
import raw_edits
from drive_shape import GOOGLE_DOC
from google_args import ARGUMENTS as GOOGLE_ARGUMENTS
from outcomes import NotConfirmed, NotDone

_app = None         # the server module, set by `register`

# Where to look after a write that is not confirmed (server._finish's `look`), and what the three text tools add:
# their requests, sent again, would apply again.
LOOK_AT_DOC = "read the document: read_doc"
TWICE = "Read the document first: sent again, the change could land twice."
CHANGED = ("The document has changed since the first part, so positions have moved. Read it again from the"
           " start.")
WORD_FILE = "This is a Word file: it can be read here but not edited in place."
# Measured on 2026-12-23 (issue #33), once: 0.6 seconds after a Word file's content was replaced, Google's read_doc still
# gave the version before; 3.3 seconds after, the new one. A later part of a listing is of the first part's revision, and
# the first part carries this.
WORD_JUST_CHANGED = (" It was changed {ago} before this read, and Google's reading of a Word file gave the version before"
                     " in the first seconds after a change when measured, so this may still be the version before."
                     " download_file gets the file's bytes as they are now, within its size limit.")
REPLACES_ALONE = ("Give replaces without after_text, before_text, at_end, at_index, segment, width and height: a"
                  " replaced image keeps its place and its size.")
REVISION_WITH_INDEX = "Give revision with at_index: the revision of the read_doc the position comes from."
POSITION_MOVED = ("The document has changed since the read_doc at_index comes from, so positions have moved. Read it"
                  " again and give the new position and revision.")
NOTHING_ADDED = "nothing was added"
NO_REVISION = ("Google's read of the document gave no revision to tie the change to, so nothing was sent. Try"
               " again.")

_ERRORS = ' An error that begins "Not done:" {nothing}. One that begins "Not confirmed:" may have {done}.'


@with_config(ConfigDict(extra="forbid"))
class Replacement(TypedDict):
    old_text: Annotated[str, Field(description="The passage as read_doc lists it, within one paragraph.")]
    new_text: Annotated[str, Field(description="What takes its place; empty to delete it.")]
    all: NotRequired[Annotated[bool, Field(description="true: every place it occurs; else it must occur once.")]]


@with_config(ConfigDict(extra="forbid"))
class NewParagraph(TypedDict):
    text: Annotated[str, Field(description="The paragraph's plain text, without a line break.")]
    style: Annotated[str, Field(description="body, heading 1 to heading 6, bullet or numbered.")]


D_DOCUMENT_ID = "The ID of the document, as read_doc and Drive's tools give it."
D_TAB = "The ID of a tab, as read_doc lists it."
D_AFTER = "Add after the paragraph that holds this text, quoted as read_doc lists it; it must occur once."
D_BEFORE = "Add before the paragraph that holds this text, quoted as read_doc lists it; it must occur once."
D_AT_END = "true: add at the end of the body."
D_TAB_TO_ADD = D_TAB + " Where to look for the text, or whose end; at_end needs it in a document with several tabs."
D_SUGGEST = "true: make the change as a suggestion (tracked change) that somebody accepts or rejects in Docs."
SUGGESTED_NOTE = ("These are suggestions: nothing in the document has changed, and this result describes it as it"
                  " will read once they are accepted. read_doc with threads lists them with their IDs.")
LAST_PARAGRAPH_NOTE = " The style and the list of the last new paragraph show in Docs as suggestions of their own."
NOTHING_SUGGESTED = "Nothing matched, so no suggestion was made."
# A suggested result must not read as a change made: the plan's result keys are renamed.
SUGGESTED_KEYS = {"places_changed": "places_suggested", "changed": "would_read", "added": "paragraphs_suggested"}


# ── read_doc ───────────────────────────────────────────────────────────────────────────────────

def _doc(answer: dict) -> doc_model.Doc:
    """Google's read_doc answer as a Doc; an answer that is not data is not passed on."""
    if not isinstance(answer.get("content"), dict):
        raise ValueError(_app.UNREADABLE.format(tool="read_doc"))
    return doc_model.read(answer)


async def _details(documentId: str, *, confirm: str):
    """The file's details (`FileFacts`), or None when they cannot be read: unless Google asks first or the sign-in has
    ended, they only add to the listing."""
    try:
        return await _app._facts(documentId, confirm=confirm)
    except (ConfirmationRequired, GoogleSignInNeeded):
        raise
    except Exception:
        return None


FROM_RENDERING = ("Google gives no passage for a comment that came in with an uploaded file. Its \"on\" here is from"
                  " Google's text of the document, read a moment later: close to the document's words, not always the"
                  " same (Markdown signs such as ** around bold words can be in it). Find the words in the listing"
                  " before you quote them.")


def _is_doc(facts) -> bool:
    """A Google Doc, as far as is known: Google's text rendering marks the comments of one, not of a Word file."""
    return facts is None or facts.mime_type == GOOGLE_DOC


async def _passages(documentId: str, comments: list[str], *, confirm: str) -> dict:
    """The passages of comments the listing shows without one (those that came in with an uploaded file), from
    Google's text rendering of the document: one more read. Unless Google asks first or the sign-in has ended, a
    rendering that cannot be read or made sense of leaves them without one."""
    try:
        rendering = await _app._call("read_file_content", {"fileId": documentId, "includeComments": True},
                                     confirm=confirm)
        return doc_threads.passages(rendering.get("fileContent"), comments)
    except (ConfirmationRequired, GoogleSignInNeeded):
        raise
    except Exception:           # the read refused or failed, or an answer that is not Google's usual one
        return {}


async def _read_listing(documentId: str, tabId: str | None = None, styles: bool = False,
                        from_line: Annotated[int, Field(ge=0)] = 0, revision: str | None = None,
                        threads: bool = False, *, confirm: str) -> str:
    """read_doc's call to Google and its listing, marked. A part after the first is refused unless the document is
    still at the revision of the first, which is not empty. The first part reads the file's details too: Drive's
    title, which Google's read can give as "Untitled" for a document just made, and whether it is a Word file. A later
    part has no title."""
    arguments = {"documentId": documentId}
    if threads and not from_line:
        arguments["commentsIncluded"] = True
    answer = await _app._call("read_doc", arguments, confirm=confirm, service="docs")
    doc = _doc(answer)
    if from_line and (not doc.revision or revision != doc.revision):
        raise ValueError(CHANGED)
    result = doc_model.listing(doc, tab=tabId or "", styles=styles, from_line=from_line)
    facts = None if from_line else await _details(documentId, confirm=confirm)
    if from_line:
        del result["title"]
    elif threads:
        listing = doc_threads.listed(answer, doc)
        unquoted = doc_threads.unquoted(listing)
        passages = await _passages(documentId, unquoted, confirm=confirm) if unquoted and _is_doc(facts) else {}
        fuller = doc_threads.listed(answer, doc, passages) if passages else listing
        # passages that push the listing past its budget down to the IDs alone would cost what it showed without them
        if passages and doc_threads.ONLY_IDS not in fuller.get("threads_note", ""):
            listing = {**fuller, "passages_note": FROM_RENDERING}
        result.update(listing)
    if facts:
        result["title"] = facts.title
        if facts.mime_type != GOOGLE_DOC:
            ago = _app._changed_ago(facts)
            result["note"] = WORD_FILE + (WORD_JUST_CHANGED.format(ago=ago) if ago else "")
    return _app._ok(_app._marked(result))


async def read_doc(
        documentId: Annotated[str, Field(description=GOOGLE_ARGUMENTS["read_doc"]["documentId"])],
        tabId: Annotated[str | None, Field(description=D_TAB + " Only that tab is listed.")] = None,
        styles: Annotated[bool, Field(description=(
            "true: also the font, size, weight, colour and spacing of each style in use, and the looks of the"
            " text."))] = False,
        from_line: Annotated[int, Field(ge=0, description=(
            "Where to read on, as more.from_line of the part before gave it; with its revision."))] = 0,
        revision: Annotated[str | None, Field(description=(
            "With from_line: more.revision of the part before."))] = None,
        threads: Annotated[bool, Field(description=(
            "true: also the comment threads and the open suggestions, with their IDs."))] = False) -> str:
    ("Read a Google Doc, or a Word file, as a listing: per tab its body, then its headers, footers and footnotes,"
     " one line per paragraph as start-end [kind] text, with Google's positions (UTF-16 code units, the end"
     " excluded) and kinds such as body, heading 2, bullet, numbered, or \"heading 2, numbered\" for a heading that a"
     " list numbers; table cells are labelled by row and column; tables, section breaks and a table of contents"
     " have lines of their own. Marks in ⟦ ⟧ stand for what is not text: an image with its ID, a chip, a footnote"
     " mark, a page break, and text in a suggestion somebody still has to accept or reject. Quote text from here"
     " for replace_in_doc and add_to_doc. The positions and the revision are for update_doc and hold for this"
     " revision only. A long document comes in parts: more says how to read on. With threads, the first part also"
     " lists the whole document's comment threads and open suggestions with their IDs for comment_on_doc and"
     " settle_doc_suggestions. An author name ending in the app's name marks a post made through this plugin. If"
     " Google asks the user first, the result says how: allow_reading.")
    return await _app._read_or_relay("read_doc", _app._given(locals()))


# ── The writes ─────────────────────────────────────────────────────────────────────────────────

def _write_result(result: dict, suggest: bool, more_note: str = "", *, made: bool = True) -> dict:
    """A suggested write describes the document once the suggestions are accepted; one that `made` none says so."""
    if not suggest:
        return result
    if not made:
        return {**result, "note": NOTHING_SUGGESTED}
    shown = {SUGGESTED_KEYS.get(key, key): value for key, value in result.items()}
    note = SUGGESTED_NOTE + more_note
    if result.get("note"):
        note += " Once accepted: " + result["note"]
    return {**shown, "suggested": True, "note": note}


async def _write(documentId: str, requests: list, revision: str, *, what: str, show, suggest: bool = False) -> str:
    """The one write: Google's update_doc with these requests tied to `revision`, its prompt answered once, done on
    its own receipt; then who can open the document when people outside the organisation can."""
    control = {"requiredRevisionId": revision}
    if suggest:
        control["writeMode"] = "SUGGEST"
    arguments = {"documentId": documentId, "requests": requests, "writeControl": control}
    written = await _app._call_write("update_doc", arguments, service="docs", judge=doc_edits.judge(len(requests)))
    return await _app._finish(written, what=what, target_id=documentId, show=show, look=LOOK_AT_DOC)


async def _planned(documentId: str, plan_of, *, what: str, tapped: bool = False, current_title: str = "",
                   suggest: bool = False, more_note: str = "") -> str:
    """A text tool: the document read without answering Google, a read without a revision refused, the plan made
    from that read and, for a tool behind the tap, the title on the card checked; then the plan's requests written
    with the read's revision. Not confirmed, it says to read before sending them again."""
    with _app._nothing_sent():
        _app._signin.require()
        doc = _doc(await _app._read("read_doc", {"documentId": documentId}, service="docs"))
        if not doc.revision:
            _app._refuse(NO_REVISION)
        plan = plan_of(doc)
        if tapped:
            await _app._titled(documentId, current_title, NOTHING_ADDED)
    try:
        return await _write(documentId, plan.requests, doc.revision, what=what, suggest=suggest,
                            show=lambda receipt: _write_result(plan.result, suggest, more_note))
    except NotConfirmed as error:
        raise NotConfirmed(f"{error} {TWICE}") from error


async def replace_in_doc(
        documentId: Annotated[str, Field(description=D_DOCUMENT_ID)],
        replacements: Annotated[list[Replacement], Field(description="1 to 50 replacements, all done or none.")],
        tabId: Annotated[str | None, Field(description=D_TAB + " Only that tab is searched.")] = None,
        suggest: Annotated[bool, Field(description=D_SUGGEST)] = False) -> str:
    """Replace passages of a Google Doc named by their text. Read it with read_doc first and give old_text exactly as listed there (curly and straight quotes, and fixed and ordinary spaces, count as the same), within one paragraph; it must occur once in the whole document (or the tab named), else all: true changes every place. Give the smallest piece that changes: only the words that differ are touched, so the rest keeps its look, links and comments, and new words take the look of those they replace. Marks in ⟦ ⟧ in old_text must stand in new_text the same and in the same order; the things they stand for stay. An empty new_text deletes; when old_text is a whole paragraph, the paragraph goes too, except where Google keeps it (the last, one before a table or a break, one with an image beside it): it is left empty, and the result says so. A line break in new_text starts a new paragraph. Up to 50 replacements in one call: all are made, or none. The result gives the places changed and the changed paragraphs as they now read, as many as fit, and how many more: read the document for those. It also names the links whose words changed: check that each still leads where its words say. With suggest: true the change is a suggestion and nothing changes until it is accepted. An error that begins "Not done:" changed nothing. One that begins "Not confirmed:" may have made the change: read the document before trying again, or it could land twice."""
    return await _planned(documentId, lambda doc: doc_edits.plan_replacements(doc, replacements, tab=tabId or "",
                                                                                 suggest=suggest),
                          what="Changing the text", suggest=suggest)


async def add_to_doc(
        documentId: Annotated[str, Field(description=D_DOCUMENT_ID)],
        paragraphs: Annotated[list[NewParagraph], Field(description="1 to 100 paragraphs, in order.")],
        after_text: Annotated[str | None, Field(description=D_AFTER)] = None,
        before_text: Annotated[str | None, Field(description=D_BEFORE)] = None,
        at_end: Annotated[bool, Field(description=D_AT_END)] = False,
        tabId: Annotated[str | None, Field(description=D_TAB_TO_ADD)] = None,
        suggest: Annotated[bool, Field(description=D_SUGGEST)] = False) -> str:
    """Add paragraphs to a Google Doc: after or before the paragraph that holds after_text or before_text (in a table cell, in that cell), or at_end of the body; give one of the three. Each paragraph is a text and a style: body, heading 1 to heading 6, bullet or numbered, and gets the look of the document's nearest paragraph of its style. Bullets or numbers beside a list of their kind join it. Where a list numbers the headings, a new one gets its number where Google's tools allow it, and the result says when it has none. Text is plain: looks, links and tables are update_doc's. The result gives how many were added and where. With suggest: true the change is a suggestion and nothing changes until it is accepted. An error that begins "Not done:" changed nothing. One that begins "Not confirmed:" may have made the change: read the document before trying again, or it could land twice."""
    return await _planned(documentId, lambda doc: doc_edits.plan_paragraphs(
        doc, paragraphs, after_text=after_text or "", before_text=before_text or "", at_end=at_end, tab=tabId or "",
        suggest=suggest), what="Adding the text", suggest=suggest, more_note=LAST_PARAGRAPH_NOTE)


async def add_image_to_doc(
        documentId: Annotated[str, Field(description=D_DOCUMENT_ID)],
        image_url: Annotated[str, Field(description=(
            "The full https address of the image, which opens without signing in. The approval card shows it."))],
        current_title: Annotated[str, Field(description=(
            "The document's title, exactly as read (read_doc or get_file_metadata). The approval card shows it, and"
            " nothing is added if the title is now another."))],
        after_text: Annotated[str | None, Field(description=D_AFTER)] = None,
        before_text: Annotated[str | None, Field(description=D_BEFORE)] = None,
        at_end: Annotated[bool, Field(description=D_AT_END)] = False,
        at_index: Annotated[int | None, Field(description=(
            "A position: the first number of a paragraph's line in read_doc, 0 included. An empty paragraph (an empty"
            " table cell, a new header) takes the image itself; after any other the image gets a paragraph of its"
            " own. Give revision with it."))] = None,
        segment: Annotated[str | None, Field(description=(
            'With at_index, for a header or footer: its ID, as it stands in its line in read_doc ("--- header'
            ' kix.… ---"). Without it the position is in the body.'))] = None,
        revision: Annotated[str | None, Field(description=(
            "With at_index: the revision of the read_doc the position comes from. If the document has changed since,"
            " nothing is added."))] = None,
        replaces: Annotated[str | None, Field(description=(
            "The ID of an image, as read_doc shows it (⟦image ...⟧): the new one takes its place and its size."
            " Alone: without a place, width or height."))] = None,
        width: Annotated[float | None, Field(description="A new image's width, in points.")] = None,
        height: Annotated[float | None, Field(description="A new image's height, in points.")] = None,
        tabId: Annotated[str | None, Field(description=D_TAB_TO_ADD)] = None) -> str:
    """Add an image from a web address to a Google Doc, in a paragraph of its own after or before the paragraph that holds after_text or before_text, or at_end; or at a position (at_index, with segment for a header or footer) where words cannot name the place; or put it in the place of the image replaces names. Protected: requires the user's tap-approval. image_url is the full https address of an image that opens without signing in; Google fetches it the moment the change is sent. Before asking, say in your message where the image goes or which one it replaces, and give the whole address: the approval card reads the same for both and may show only the site. Nothing is added unless the document still has current_title and is not in the bin. The result has status "done"; outside says who can open the document when people outside the organisation can. An error that begins "Not done:" added nothing. One that begins "Not confirmed:" may have added it: read the document before trying again, or it could be there twice."""
    if replaces:
        if after_text or before_text or at_end or at_index is not None or segment or width or height:
            _app._refuse(REPLACES_ALONE)

        def plan_of(doc):
            return doc_edits.plan_image_swap(doc, image_url, replaces)
    else:
        if at_index is not None and not revision:
            _app._refuse(REVISION_WITH_INDEX)

        def plan_of(doc):
            if at_index is not None and revision != doc.revision:
                _app._refuse(POSITION_MOVED)
            return doc_edits.plan_image(doc, image_url, after_text=after_text or "", before_text=before_text or "",
                                        at_end=at_end, at_index=at_index, segment=segment or "", tab=tabId or "",
                                        width=width or 0, height=height or 0)
    return await _planned(documentId, plan_of, what="Replacing the image" if replaces else "Adding the image",
                          tapped=True, current_title=current_title)


async def update_doc(
        documentId: str, requests: list[dict],
        revision: Annotated[str, Field(min_length=1, description=(
            "The revision of the read_doc the requests' positions come from."))],
        suggest: Annotated[bool, Field(description=(
            D_SUGGEST + " Google's guide says some kinds cannot be made as suggestions (tabs, named ranges, deleting"
            " a header or footer, table column properties, some document style); Google refuses a batch with one,"
            " and nothing is done. A suggested insertion or deletion that touches a pending one becomes part of"
            " it."))] = False) -> str:
    pairs = []      # each request as its kind and its object, once checked
    with _app._nothing_sent():
        pairs += doc_edits.check_edits(requests)
        _app._signin.require()
    return await _write(documentId, requests, revision, what="Editing the document", suggest=suggest,
                        show=lambda receipt: _write_result(doc_edits.edits_result(pairs, receipt, suggest), suggest,
                                                           made=not doc_edits.matched_nothing(pairs, receipt)))


update_doc.__doc__ = (
    "Edit a Google Doc with Google's own requests, for what the text tools cannot do: looks, tables, headers,"
    " footers, footnotes, tabs, page set-up, deleting a section. revision comes from a fresh read_doc, and every"
    " position from that same read: Google refuses the batch if the document changed since. Order the requests"
    " from the end of the document to the start, so that none moves another's. Index 0 of the body is no place for"
    " text: it starts at 1. Every request names its tab: tabId in its range, location or table, tabsCriteria for"
    " replaceAllText, replaceNamedRangeContent and deleteNamedRange; and segmentId outside the body."
    " createHeader and createFooter without sectionBreakLocation act on the first tab only; for another tab name its"
    " section. deleteTableRow and deleteTableColumn at a merged cell delete every row or column it spans. Name the"
    " fields you mean, never *: a field named without a value is cleared. describe_edits gives a kind's fields. The"
    " result has Google's reply to each request; read_doc again before the next batch."
    + _ERRORS.format(nothing="changed nothing", done="made the change: read the document before trying again")
    + " Kinds: " + ", ".join(raw_edits.ALLOWED["docs"]) + ".")


LOOK_AT_THREADS = "read the threads: read_doc with threads"
TWICE_THREADS = "Read the threads first (read_doc with threads): sent again, the comments could land twice."
UNKNOWN_THREAD = ('Google also says "Document not found" for a comment, post or suggestion ID it does not know:'
                  " take the IDs from read_doc with threads.")
STALE_AFTER = ("Comments, replies and changes to a post change the document's revision: read_doc again before a"
               " change tied to a revision.")


@with_config(ConfigDict(extra="forbid"))
class NewComment(TypedDict):
    on_text: Annotated[str, Field(description="Quote a passage within one paragraph, occurring once.")]
    comment: Annotated[str, Field(description="The comment's plain text.")]
    tabId: NotRequired[Annotated[str, Field(description=D_TAB + " Only that tab is searched.")]]


@with_config(ConfigDict(extra="forbid"))
class ThreadReply(TypedDict):
    commentId: NotRequired[Annotated[str, Field(description="The comment thread's ID, instead of suggestionId.")]]
    suggestionId: NotRequired[Annotated[str, Field(description="The suggestion's ID, instead of commentId.")]]
    reply: NotRequired[Annotated[str, Field(description="The reply's plain text. Required without action.")]]
    action: NotRequired[Annotated[Literal["resolve", "reopen"], Field(description="With commentId only.")]]


@with_config(ConfigDict(extra="forbid"))
class PostEdit(TypedDict):
    commentId: Annotated[str, Field(description="The ID of the thread holding the post.")]
    postId: Annotated[str, Field(description="The ID of the first post or a reply in that thread.")]
    text: Annotated[str, Field(description="The new plain text of the post.")]


async def comment_on_doc(
        documentId: Annotated[str, Field(description=D_DOCUMENT_ID)],
        comments: Annotated[list[NewComment] | None, Field(description="New threads on quoted passages.")] = None,
        replies: Annotated[list[ThreadReply] | None, Field(description="Replies or actions on threads.")] = None,
        edits: Annotated[list[PostEdit] | None, Field(description="New texts for existing posts.")] = None) -> str:
    comments, replies, edits = comments or [], replies or [], edits or []
    try:
        with _app._nothing_sent():
            doc_threads.check(comments, replies, edits)
            _app._signin.require()
            doc = None
            if comments:
                doc = _doc(await _app._read("read_doc", {"documentId": documentId}, service="docs"))
                if not doc.revision:
                    _app._refuse(NO_REVISION)
            plan = doc_threads.plan(doc, comments, replies, edits)
            arguments = {"documentId": documentId, "requests": plan.requests}
            if doc:
                arguments["writeControl"] = {"requiredRevisionId": doc.revision}
        written = await _app._call_write("update_doc", arguments, service="docs",
                                         judge=doc_threads.judge(plan.requests))
        return await _app._finish(written, what="Commenting on the document", target_id=documentId,
                                  show=lambda receipt: doc_threads.result(plan, replies, edits, receipt),
                                  more={"note": STALE_AFTER}, look=LOOK_AT_THREADS)
    except (NotDone, NotConfirmed) as error:
        words = str(error)
        if isinstance(error, NotConfirmed):
            words += " " + TWICE_THREADS
        if (replies or edits) and "Document not found" in words:
            words += " " + UNKNOWN_THREAD
        raise type(error)(words) from error


comment_on_doc.__doc__ = (
    "Comment on quoted passages in a Google Doc, reply in a comment's or a suggestion's thread, resolve or reopen"
    " a comment thread, or give a post already made a new text. Give 1 to 50 entries together, all or none."
    " Quote passages as read_doc lists them and take IDs from read_doc with threads. A reply on a resolved thread"
    " reopens it; to answer and keep it resolved, send the reply with action resolve."
    " Google may mail people who follow the thread or the document."
    " Google lets no agent delete a comment or a reply, so change its text or resolve the thread."
    + _ERRORS.format(nothing="changed nothing", done="made the change: read the threads before trying again"))


SETTLED_NOTE = "read_doc gives the text as it is now."


async def settle_doc_suggestions(
        documentId: Annotated[str, Field(description=D_DOCUMENT_ID)],
        accept: Annotated[list[str] | None, Field(description="Suggestion IDs to accept.")] = None,
        reject: Annotated[list[str] | None, Field(description="Suggestion IDs to reject.")] = None) -> str:
    accept, reject = accept or [], reject or []
    try:
        with _app._nothing_sent():
            requests = doc_threads.plan_settling(accept, reject)
            _app._signin.require()
            arguments = {"documentId": documentId, "requests": requests}
        written = await _app._call_write("update_doc", arguments, service="docs", judge=doc_edits.judge(len(requests)))
        return await _app._finish(written, what="Settling the suggestions", target_id=documentId,
                                  show=lambda receipt: {"accepted": len(accept), "rejected": len(reject)},
                                  more={"note": SETTLED_NOTE}, look=LOOK_AT_THREADS)
    except (NotDone, NotConfirmed) as error:
        if "Document not found" in str(error):
            raise type(error)(f"{error} {UNKNOWN_THREAD}") from error
        raise


settle_doc_suggestions.__doc__ = (
    "Accept or reject open suggestions in a Google Doc by ID. Give 1 to 50 IDs across both lists, all or none."
    " One change can be several suggestions (text, style, list). For the whole change, take every ID for it from"
    " read_doc with threads. To take back your own suggestion, reject it. Google lets no agent delete a suggestion."
    + _ERRORS.format(nothing="changed nothing", done="made the change: read the threads before trying again"))


def register(app) -> None:
    """Serve the Docs tools, adding Google's description to update_doc, and let allow_reading run read_doc."""
    global _app
    _app = app
    app._tool(read_doc)
    app._tool(replace_in_doc)
    app._tool(add_to_doc)
    app._tool(add_image_to_doc)
    app._tool(app._google_described(update_doc))
    app._tool(comment_on_doc)
    app._tool(settle_doc_suggestions)
    app._READERS["read_doc"] = _read_listing
