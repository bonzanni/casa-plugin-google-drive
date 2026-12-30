"""Listing Google Docs threads, commenting and settling suggestions."""
import html
import itertools
import json
import re
from dataclasses import dataclass

import doc_edits
from doc_edits import DocRefused
from doc_model import Doc
from outcomes import Judge

THREADS_LIMIT = 12_000
SHORTEST = 30       # no text is cut shorter: a listing that does not fit with its texts this short leaves the posts out
CUT = " …(cut)"
RESOLVED_LEFT_OUT = "{count} resolved comment threads are not shown."
_WHOLE = " read_file_content with includeComments gives the comments whole."
DETAILS_LEFT_OUT = ("To fit, the posts' times are left out, and a first post's postId where it is its thread's"
                    " commentId.")
TEXTS_SHORTENED = "The texts are cut short to fit;" + _WHOLE
POSTS_LEFT_OUT = "The posts are left out to fit;" + _WHOLE
POSTS_LEFT_OUT_TEXTS_CUT = "The posts are left out and the other texts cut short to fit;" + _WHOLE
ONLY_IDS = "Only the IDs fit;" + _WHOLE


def _suggested(value, under=""):
    """Each ID with the suggested… key it stands under: IDs can be list entries or keys of change maps, anywhere
    under such a key."""
    if isinstance(value, dict):
        for key, child in value.items():
            if under:
                yield key, under
            yield from _suggested(child, under or (key if key.startswith("suggested") else ""))
    elif isinstance(value, list):
        for child in value:
            yield from _suggested(child, under)
    elif under and isinstance(value, str):
        yield value, under


def _paragraphs(content, contents_start=None):
    """Each body paragraph with the start of its listing line, shared in a table of contents."""
    for item in content:
        start = item.get("startIndex", 0) if contents_start is None else contents_start
        if "paragraph" in item:
            yield start, item["paragraph"]
        elif "table" in item:
            for row in item["table"].get("tableRows", []):
                for cell in row.get("tableCells", []):
                    yield from _paragraphs(cell.get("content", []), contents_start)
        elif "tableOfContents" in item:
            yield from _paragraphs(item["tableOfContents"].get("content", []), start)


def _tabs(tabs):
    for tab in tabs:
        yield tab
        yield from _tabs(tab.get("childTabs", []))


def _marked(document, doc, suggestions):
    """Per open suggestion, from the bodies of all tabs: its first ten distinct lines, and the suggested… keys it
    stands under."""
    lines = {s["suggestionId"]: [] for s in suggestions}
    keys = {s["suggestionId"]: set() for s in suggestions}
    for tab in _tabs(document.get("tabs", [])):
        name = tab.get("tabProperties", {}).get("tabId", "")
        body = tab.get("documentTab", {}).get("body", {})
        starts = {}
        for start, paragraph in _paragraphs(body.get("content", [])):
            for key, under in _suggested(paragraph):
                if key in lines:
                    starts.setdefault(key, set()).add(start)
                    keys[key].add(under)
        for key, positions in starts.items():
            for start in sorted(positions)[:10 - len(lines[key])]:
                lines[key].append(f"{name} {start}" if len(doc.tabs) > 1 else start)
    return lines, keys


# What a suggestion is when Google gives no words for it, by the key the document holds it under, in this order.
MARKS = {"suggestedInsertionIds": "something added", "suggestedDeletionIds": "something deleted",
         "suggestedTextStyleChanges": "the look or the link of text", "suggestedParagraphStyleChanges": "a paragraph's style",
         "suggestedBulletChanges": "a list item's bullet or number"}
NO_WORDS = "Google gives no description of this one."
NO_WORDS_BUT = NO_WORDS + " The document marks it as: {marks}."


def _undescribed(keys) -> str:
    """`what` for a suggestion Google describes in no words: what the document marks it as, if it does."""
    marks = [words for key, words in MARKS.items() if key in keys] + sorted(set(keys) - set(MARKS))
    return NO_WORDS_BUT.format(marks=", ".join(marks)) if marks else NO_WORDS


def _author(post):
    author = post.get("author", {})
    return {"by": author.get("displayName"), "me": author.get("me"), "at": post.get("createTime")}


def _given(fields):
    return {key: value for key, value in fields.items() if value}


def _post(post):
    text = post.get("content", "")
    action = {"RESOLVE": "(resolved)", "REOPEN": "(reopened)"}.get(post.get("commentAction"))
    if action:
        text = f"{text} {action}" if text else action
    return _given({"postId": post.get("postId"), **_author(post), "text": text})


def _quote(thread):
    """The passage Google quotes for a comment, as the document reads. Google gives it written for HTML: & < > " and '
    as &amp; &lt; &gt; &quot; and &#39;, each once, so that a text which itself reads &lt; comes as &amp;lt; and
    turning it back once gives the text (measured 2026-12-29, issue #42). The posts' texts and a suggestion's
    `summaryText` come as written."""
    return html.unescape(thread.get("plainTextQuote") or "")


def _comment(thread, passages):
    posts = [*([thread["headPost"]] if "headPost" in thread else []), *thread.get("replies", [])]
    return _given({"commentId": thread["commentId"],
                   "on": _quote(thread) or passages.get(thread["commentId"]),
                   "resolved": thread.get("status") == "RESOLVED", "posts": [_post(post) for post in posts]})


def _suggestion(thread, lines, keys):
    return _given({"suggestionId": thread["suggestionId"], "what": thread.get("summaryText") or _undescribed(keys),
                   **_author(thread.get("headPost", {})),
                   "replies": [_post(post) for post in thread.get("replies", [])], "lines": lines})


def _texts(result):
    """Each displayed text, as the item that holds it and its key: a comment's passage and its posts, a suggestion's
    description and its replies. Names and IDs are not among them."""
    for comment in result["comments"]:
        yield comment, "on"
        for post in comment.get("posts", []):
            yield post, "text"
    for suggestion in result["suggestions"]:
        yield suggestion, "what"
        for post in suggestion.get("replies", []):
            yield post, "text"


def _size(result):
    return len(json.dumps(result, ensure_ascii=False))


def _without_details(result) -> bool:
    """Leaves out what in the posts is not text: their times, and a first post's ID where it is its thread's. Whether
    there was any."""
    found = False
    for comment in result["comments"]:
        for at, post in enumerate(comment.get("posts", [])):
            found |= post.pop("at", None) is not None
            if at == 0 and post.get("postId") == comment["commentId"]:
                found |= post.pop("postId") is not None
    for suggestion in result["suggestions"]:
        for post in (suggestion, *suggestion.get("replies", [])):
            found |= post.pop("at", None) is not None
    return found


def _fit(result):
    """A listing within the budget stays as it is: no text in it is cut. Past the budget, step by step until it fits:
    resolved threads left out, the last first; what in the posts is not text; the texts cut, all to the longest length
    at which it fits; the posts; all but the IDs. The note says how far it went, and from the first cut where the
    whole texts are (a post cut without that word cost an agent the end of a note it acted on: issue #46). Even past
    the budget every open ID stays."""
    if _size(result) <= THREADS_LIMIT:
        return
    comments = result["comments"]
    last = sum(1 for _ in itertools.takewhile(lambda comment: comment.get("resolved"), reversed(comments)))

    def without(count) -> dict:
        return {**result, "comments": comments[:len(comments) - count], "threads_note": RESOLVED_LEFT_OUT.format(count=count)}

    low, high = 1, last         # the fewest resolved threads to leave out, or all: with one more left out it is shorter
    while low < high:           # (by halving: a listing of whole texts is long, and one size taken per thread was slow)
        middle = (low + high) // 2
        low, high = (low, middle) if _size(without(middle)) <= THREADS_LIMIT else (middle + 1, high)
    if last:
        del comments[len(comments) - low:]
        result["threads_note"] = RESOLVED_LEFT_OUT.format(count=low)
    resolved = result.get("threads_note")

    def fits(*notes) -> bool:
        result["threads_note"] = " ".join(filter(None, (resolved, *notes)))
        return _size(result) <= THREADS_LIMIT

    if _size(result) <= THREADS_LIMIT:
        return
    details = DETAILS_LEFT_OUT if _without_details(result) else ""
    if details and fits(details):
        return
    whole = [(item, key, item[key]) for item, key in _texts(result) if item.get(key)]

    def fits_cut_to(length) -> bool:
        for item, key, text in whole:
            item[key] = text if len(text) <= length else text[:length - len(CUT)] + CUT
        return fits(details, TEXTS_SHORTENED)

    low, high = SHORTEST, max((len(text) for _, _, text in whole), default=0) - 1
    while low < high:           # the longest cut that fits: a cut text is the start of a longer cut one, so shorter fits too
        middle = (low + high + 1) // 2
        low, high = (middle, high) if fits_cut_to(middle) else (low, middle - 1)
    if low == high and fits_cut_to(low):
        return
    kept_cut = any(key != "text" and len(text) > SHORTEST for _, key, text in whole)
    for keep_text, note in ((True, POSTS_LEFT_OUT_TEXTS_CUT if kept_cut else POSTS_LEFT_OUT), (False, ONLY_IDS)):
        for kind, key, text in (("comments", "commentId", "on"), ("suggestions", "suggestionId", "what")):
            result[kind] = [_given({key: item[key], text: keep_text and item.get(text)}) for item in result[kind]]
        if fits(note):
            return


START, END = "<comment_start id={id}>", "<comment_end id={id}>"
_MARK = re.compile(r"<comment_(?:start|end) id=[^>\s]*>")
_LINE_END = re.compile(r"\s*\n\s*")
_ESCAPED = re.compile(r"\\([!-/:-@\[-`{-~])")        # a backslash before an ASCII punctuation sign, as Markdown escapes


def unquoted(listing: dict) -> list[str]:
    """The comments this listing shows without a passage, which Google gave none for: those that came in with an
    uploaded file. None when only the IDs fit: a passage would not be shown."""
    if ONLY_IDS in listing.get("threads_note", ""):
        return []
    return [comment["commentId"] for comment in listing["comments"] if "on" not in comment]


def passages(rendering, ids: list[str]) -> dict:
    """The passage of each of these comments in Google's text rendering of the document, which marks it with a start
    and an end that name the comment. Other comments' marks inside it are taken out, a passage across lines is made
    one line (the other spaces stay as they are, those at its ends too), and a sign the rendering put a backslash before is given as it is in the document (measured
    2026-12-26: `<`, `>`, `_` and a backtick typed in a document come as `\\<`, `\\>`, `\\_` and a backslash before
    the backtick, so text in a document is never read as a mark). The rendering's own Markdown, such as `**`, stays."""
    found = {}
    if not isinstance(rendering, str):
        return found
    for name in ids:
        start, end = START.format(id=name), END.format(id=name)
        begins = rendering.find(start)
        ends = rendering.find(end, begins + len(start)) if begins >= 0 else -1
        if ends < 0:
            continue
        passage = _ESCAPED.sub(r"\1", _LINE_END.sub(" ", _MARK.sub("", rendering[begins + len(start):ends])))
        if passage.strip():
            found[name] = passage
    return found


PASSAGES_NOTE = ("Google gives no passage for a comment that came in with an uploaded file. Its \"on\" here is from"
                 " Google's text of the document, read a moment later: close to the document's words, not always the"
                 " same (Markdown signs such as ** around bold words can be in it). Find the words in the listing"
                 " before you quote them.")


def listed(answer: dict, doc: Doc, passages: dict | None = None) -> dict:
    """List comments and open suggestions for the whole document, even when only one tab is read. `passages`: the
    passage of a comment Google gives none for, by its ID, from Google's text rendering; `passages_note` says what
    such a passage is, counts in the budget, and is there only when the listing shows one."""
    document = answer["content"]
    comments = [_comment(thread, passages or {}) for thread in document.get("comments", [])]
    comments.sort(key=lambda thread: thread.get("resolved", False))
    suggestions = document.get("suggestions", [])
    pending = [s for s in suggestions if s.get("status") == "OPEN"]
    lines, keys = _marked(document, doc, pending)
    result = {"comments": comments,
              "suggestions": [_suggestion(s, lines[s["suggestionId"]], keys[s["suggestionId"]]) for s in pending],
              "settled": len(suggestions) - len(pending)}
    if passages:
        result["passages_note"] = PASSAGES_NOTE
    _fit(result)
    if passages and not any(comment.get("on") and comment["commentId"] in passages for comment in result["comments"]):
        del result["passages_note"]
    return result


MOST = 50
GIVE_SOME = f"Give 1 to {MOST} comments, replies and edits together."
NO_TEXT = "{what} {at}: its text is empty."
MORE_WORDS = "Give more of the words around it, or name the tab with tabId."
NO_PASSAGE = "Comment {at}: on_text is empty: quote the words the comment is on."
NO_WIDTH = ("Comment {at}: the words quoted hold no text of the document, only marks: quote the words the comment is"
            " on.")
ONE_THREAD = "Reply {at}: name its thread by commentId or by suggestionId, one of the two."
REPLY_OR_ACTION = "Reply {at}: give reply, action, or both."
NOT_FOR_A_SUGGESTION = ("Reply {at}: a suggestion's thread is not resolved or reopened. Accept or reject the"
                        " suggestion with settle_doc_suggestions.")
NOTHING_SENT = " Nothing was sent."


@dataclass(frozen=True)
class ThreadPlan:
    requests: list[dict]
    on: list[str]  # per new comment, in the order given: the passage as the document has it


def check(comments: list, replies: list, edits: list) -> None:
    """Refuse the whole batch before reading the document when a post cannot be sent."""
    if not 1 <= len(comments) + len(replies) + len(edits) <= MOST:
        raise DocRefused(GIVE_SOME + NOTHING_SENT)
    for at, comment in enumerate(comments, 1):
        if not comment["comment"]:
            raise DocRefused(NO_TEXT.format(what="Comment", at=at) + NOTHING_SENT)
        if not comment["on_text"].strip():
            raise DocRefused(NO_PASSAGE.format(at=at) + NOTHING_SENT)
    for at, reply in enumerate(replies, 1):
        if ("commentId" in reply) == ("suggestionId" in reply):
            raise DocRefused(ONE_THREAD.format(at=at) + NOTHING_SENT)
        if "reply" not in reply and "action" not in reply:
            raise DocRefused(REPLY_OR_ACTION.format(at=at) + NOTHING_SENT)
        if "reply" in reply and not reply["reply"]:
            raise DocRefused(NO_TEXT.format(what="Reply", at=at) + NOTHING_SENT)
        if "action" in reply and "suggestionId" in reply:
            raise DocRefused(NOT_FOR_A_SUGGESTION.format(at=at) + NOTHING_SENT)
    for at, edit in enumerate(edits, 1):
        if not edit["text"]:
            raise DocRefused(NO_TEXT.format(what="Edit", at=at) + NOTHING_SENT)


def plan(doc: Doc | None, comments: list, replies: list, edits: list) -> ThreadPlan:
    """Only new threads need the document. Replies and changes name existing posts by ID. A comment is on a range of
    some width: a quote of marks alone (such as where one suggestion ends and the next begins) holds none."""
    requests, on = [], []
    for at, comment in enumerate(comments, 1):
        try:
            match, = doc_edits.find(doc, comment["on_text"], tab=comment.get("tabId") or "", advice=MORE_WORDS)
        except DocRefused as refused:
            raise DocRefused(f"Comment {at}: {refused}{NOTHING_SENT}") from None
        passage = doc_edits.range_of(match)
        if passage["startIndex"] == passage["endIndex"]:
            raise DocRefused(NO_WIDTH.format(at=at) + NOTHING_SENT)
        requests.append({"insertComment": {"content": comment["comment"], "range": passage}})
        on.append("".join(unit.text for unit in match.paragraph.units[match.first:match.last]))
    for reply in replies:
        key = "commentId" if "commentId" in reply else "suggestionId"
        post = {}
        if "reply" in reply:
            post["content"] = reply["reply"]
        if "action" in reply:
            post["commentAction"] = reply["action"].upper()
        requests.append({"addCommentReply": {key: reply[key], "post": post}})
    for edit in edits:
        requests.append({"updateCommentPost": {"commentId": edit["commentId"], "postId": edit["postId"],
                                               "content": edit["text"]}})
    return ThreadPlan(requests, on)


def judge(requests: list[dict]) -> Judge:
    """A receipt must also name the new thread at every insertComment slot, and the new post at every
    addCommentReply slot, with a text when one was sent (not compared: Google may change its form) and the action
    asked when one was (Google's receipt repeats it). An action not asked is no reason for doubt."""
    batch = doc_edits.judge(len(requests))

    def words(answer: dict) -> str | None:
        errors = batch(answer)
        if errors is not None:
            return errors
        for request, reply in zip(requests, answer["replies"][0]["api_replies"]):
            if "insertComment" in request:
                match reply:
                    case {"insertComment": {"commentThread": {"commentId": str(name)}}} if name:
                        continue
                    case _:
                        return ""
            if "addCommentReply" in request:
                sent = request["addCommentReply"]["post"]
                action = sent.get("commentAction")
                match reply:
                    case {"addCommentReply": {"post": {"postId": str(name)} as post}} if name and (
                            not action or post.get("commentAction") == action) and (
                            "content" not in sent or isinstance(post.get("content"), str) and post["content"]):
                        continue
                    case _:
                        return ""
        return None

    return words


def result(plan: ThreadPlan, replies: list, edits: list, receipt: dict) -> dict:
    """New threads come first in the receipt. A reply with an action counts towards both. What was resolved or
    reopened is what Google's receipts say: a reply with text alone on a resolved thread reopens it."""
    answers = receipt["replies"][0]["api_replies"]
    comments = [{"commentId": answer["insertComment"]["commentThread"]["commentId"], "on": passage}
                for answer, passage in zip(answers, plan.on)]
    actions = [answer.get("addCommentReply", {}).get("post", {}).get("commentAction") for answer in answers]
    return {"comments": comments, "replies": sum("reply" in reply for reply in replies),
            "resolved": actions.count("RESOLVE"), "reopened": actions.count("REOPEN"), "edited": len(edits)}


GIVE_IDS = f"Give 1 to {MOST} suggestion IDs in accept and reject together."
NAMED_TWICE = "{id} is named twice."


def plan_settling(accept: list[str], reject: list[str]) -> list[dict]:
    """Each suggestion is named once, with all accepts before all rejects."""
    if not 1 <= len(accept) + len(reject) <= MOST:
        raise DocRefused(GIVE_IDS + NOTHING_SENT)
    seen = set()
    requests = []
    for kind, ids in (("acceptSuggestion", accept), ("rejectSuggestion", reject)):
        for name in ids:
            if name in seen:
                raise DocRefused(NAMED_TWICE.format(id=name) + NOTHING_SENT)
            seen.add(name)
            requests.append({kind: {"suggestionId": name}})
    return requests
