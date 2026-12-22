"""The rule for Google's raw edit tools, update_spreadsheet (service "sheets") and update_doc ("docs"), and the
text describe_edits gives per kind of edit (design 4 and 6).

Each request names exactly one kind, spelled as Google's catalogue spells it and on the plugin's list; anything else
is refused before sending, and nothing of the batch is sent. It is a list of what is allowed: Google also takes other
spellings and adds kinds over time, and a new kind is taken up by a plugin release. Left out are the kinds that
have tools of their own (comments, settling a Doc's suggestions, a Doc's images), and those Google does not take
from this sign-in or from agents (data sources; deleting a comment, a reply or a suggestion).

What a request clears, it must name: whatever `fields` covers without a value is emptied, with a success receipt, so
a `fields` with `*` in it is refused in every kind. Kinds that do more than their name says are explained (NOTES),
not checked."""
from google_kinds import KINDS

COMMENTS = ("insertComment", "addCommentReply", "updateCommentPost", "deleteComment", "deleteCommentReply")
_DATA_SOURCES = ("addDataSource", "updateDataSource", "deleteDataSource", "refreshDataSource",
                 "cancelDataSourceRefresh")
_SUGGESTIONS = ("acceptSuggestion", "rejectSuggestion", "deleteSuggestion")
_IMAGES = ("insertInlineImage", "replaceImage")
LEFT_OUT = {"sheets": frozenset({*COMMENTS, *_DATA_SOURCES}),
            "docs": frozenset({*COMMENTS, *_SUGGESTIONS, *_IMAGES})}
ALLOWED = {service: tuple(kind for kind in KINDS[service] if kind not in LEFT_OUT[service]) for service in KINDS}

_COMMENTS_INSTEAD = {
    "sheets": "Comments go through add_sheet_comment, add_comment_reply and resolve_comment_thread.",
    "docs": "Comments, replies and a new text for a post go through comment_on_doc."}
_DELETE_POST = ("Google lets no agent delete a comment or a reply: change its text or resolve the thread with"
                " comment_on_doc.")
_SETTLE = ("Suggestions are accepted and rejected with settle_doc_suggestions; to make one, give suggest: true to"
           " replace_in_doc, add_to_doc or update_doc.")
INSTEAD = {
    "sheets": {**dict.fromkeys(COMMENTS, _COMMENTS_INSTEAD["sheets"]),
               **dict.fromkeys(_DATA_SOURCES, "Google does not give this sign-in access to data sources.")},
    "docs": {**dict.fromkeys(COMMENTS, _COMMENTS_INSTEAD["docs"]),
             "deleteComment": _DELETE_POST, "deleteCommentReply": _DELETE_POST,
             "acceptSuggestion": _SETTLE, "rejectSuggestion": _SETTLE,
             "deleteSuggestion": "Google lets no agent delete a suggestion: reject it with settle_doc_suggestions.",
             **dict.fromkeys(_IMAGES, "Images go through add_image_to_doc, which asks the user first.")}}

_EMPTIES = ("Empties every cell in its range for a field that fields names and the request gives no value for. Values"
            " and formulas go through update_values, append_values and update_formulas.")
_CLEARED = "A field that fields names and the request gives no value for is cleared."
_FIRST_TAB = "Without sectionBreakLocation it acts on the first tab only; for another tab name its section."
NOTES = {
    "sheets": {
        "mergeCells": "Keeps only the first cell's content in each merged cell it makes; the rest is lost.",
        "textToColumns": "Writes over the columns to the right of the source.",
        "cutPaste": "Empties the source whatever pasteType says, PASTE_FORMAT too.",
        "copyPaste": "Writes the whole source, also when the destination named is smaller.",
        "pasteData": "Writes over as many cells as the data has.",
        "updateCells": _EMPTIES,
        "repeatCell": _EMPTIES,
        "appendCells": "For formats and notes; values go through append_values."},
    "docs": {
        "deleteTableRow": "At a merged cell it deletes every row the cell spans.",
        "deleteTableColumn": "At a merged cell it deletes every column the cell spans.",
        "updateTextStyle": _CLEARED,
        "updateParagraphStyle": _CLEARED,
        "createHeader": _FIRST_TAB,
        "createFooter": _FIRST_TAB}}

# Before Google's text of every kind that takes fields: Google's text offers "*", which check refuses.
NAME_THEM = 'Name the fields you mean; "*" is refused.'
NO_REQUESTS = "Give at least one request."
NOT_ONE_KIND = 'Request {at} must be an object with exactly one kind of edit in it, such as {{"{example}": {{...}}}}.'
NOT_AN_OBJECT = "Request {at} ({kind}): its value must be an object."
NOT_SENT = "this plugin does not send {kind}. {why}"
# For a kind the plugin does not know: the kinds there are, as Google's catalogue spells them.
SPELLED = {service: "The kinds are: " + ", ".join(sorted(kinds)) + "." for service, kinds in ALLOWED.items()}
NAME_THE_FIELDS = ('Request {at} ({kind}): name the fields you mean in fields, separated by commas. Whatever fields'
                   ' covers without a value is emptied, so "*" would clear everything the request does not give.')
NOTHING_SENT = " Nothing was sent."
_EXAMPLE = {"sheets": "addSheet", "docs": "insertText"}


class RawEditRefused(ValueError):
    """A batch of edits, or a kind asked about, that the plugin does not send; its text says why."""


def _not_sent(service: str, kind: str) -> str:
    return NOT_SENT.format(kind=kind, why=INSTEAD[service].get(kind, SPELLED[service]))


def _kind_of(service: str, at: int, request) -> tuple[str, dict]:
    """The one kind `request` names and its object, or RawEditRefused."""
    if not isinstance(request, dict) or len(request) != 1:
        raise RawEditRefused(NOT_ONE_KIND.format(at=at, example=_EXAMPLE[service]))
    [(kind, edit)] = request.items()
    if kind not in ALLOWED[service]:
        raise RawEditRefused(f"Request {at}: {_not_sent(service, kind)}")
    if not isinstance(edit, dict):
        raise RawEditRefused(NOT_AN_OBJECT.format(at=at, kind=kind))
    if "fields" in edit and (not isinstance(edit["fields"], str) or "*" in edit["fields"]):
        raise RawEditRefused(NAME_THE_FIELDS.format(at=at, kind=kind))
    return kind, edit


def check(service: str, requests: list) -> list[tuple[str, dict]]:
    """Each request of a batch for `service` as (kind, its object), when every one is on the list; otherwise
    RawEditRefused for the first that is not, saying that nothing was sent."""
    try:
        if not requests:
            raise RawEditRefused(NO_REQUESTS)
        return [_kind_of(service, at, request) for at, request in enumerate(requests, start=1)]
    except RawEditRefused as refused:
        raise RawEditRefused(f"{refused}{NOTHING_SENT}") from None


def _text(service: str, kind: str) -> str:
    google = KINDS[service][kind]
    parts = (NOTES[service].get(kind), NAME_THEM if "`fields`" in google else None, google)
    return "\n\n".join(part for part in parts if part)


def described(service: str, kinds: list[str]) -> dict[str, str]:
    """Google's text for each of `kinds`, after the plugin's note where it has one and, for a kind whose text has
    a fields parameter, NAME_THEM; a blank line between them. A kind not on the list is refused as `check`
    refuses it."""
    for kind in kinds:
        if kind not in ALLOWED[service]:
            sentence = _not_sent(service, kind)
            raise RawEditRefused(sentence[0].upper() + sentence[1:])
    return {kind: _text(service, kind) for kind in kinds}
