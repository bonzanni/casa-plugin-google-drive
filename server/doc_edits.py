"""Changes to a Google Doc, planned from its text: pure functions, from a `doc_model.Doc` to Google's requests.

The text is the address (design section 4). A passage is found in the text as `read_doc` lists it, and has to be there
once; only the words that differ are touched, so chips, comments and formatting around and between them survive; new
words get their look set outright, because Google gives inserted text the look of whatever stands before it. All
positions come from one read, so the requests go from the end of each segment to its start and none moves another's.
Whatever does not fit is refused in words, and then there is no plan at all.

New paragraphs and images go into the gap between two paragraphs, or at an end (sections 5 and 6a). Google gives them
the style and the list of the paragraph they are put into, so their own are set outright, after the document's nearest
paragraph of the same kind. The last part holds Google's raw update_doc to its rules: every request names its tab
(section 6), and what its answer says."""
import json
import re
import unicodedata
from collections import Counter
from dataclasses import dataclass, replace
from itertools import groupby, pairwise, takewhile
from operator import itemgetter
from urllib.parse import urlsplit

import raw_edits
from doc_model import LIMIT, LINE_BREAK, PS, TS, Doc, NoSuchTab, Paragraph, Unit, own_text, title_of
from outcomes import Judge

MOST = 50           # replacements in one call
MOST_PARAGRAPHS = 100   # new paragraphs in one call
QUOTED = 80         # characters of a text that a message or a note quotes
AROUND = 40         # characters shown on either side of a place
MOST_PAIRS = 500_000    # pairs of an old and a new word that read the same, up to which all are compared
PLACES = 10         # places, or paragraphs, that a message or a note names
SHOWN_BREAK = "⟦line break⟧"
REMOVED = "(paragraph removed)"
EMPTIED = "(paragraph emptied; the image beside it stays)"
EMPTIED_LAST = "(paragraph emptied; Google keeps the last paragraph, and one before a table or a break)"

NOTHING = " Nothing was changed."
HOW_MANY = f"Give 1 to {MOST} replacements."
NO_OLD_TEXT = "old_text is empty."
ONE_PARAGRAPH = "old_text must be within one paragraph."
NOT_FOUND = ("{text} is not in the document as read_doc lists it. Text copied from read_file_content can carry Markdown"
             " signs.")
SEVERAL = "{text} occurs {count} times:\n{places}\n{advice}"
_NO_MORE = "; where there are no more words, use update_doc with the position read_doc gives."
MORE_WORDS = "Give more of the words around it" + _NO_MORE
MORE_WORDS_FOR_IMAGE = ("Give more of the words around it; where there are no more words, give at_index: the position"
                        " of {which}; and segment for one in a header or footer.")
AFTER_IT = "the paragraph"
BEFORE_IT = ("the paragraph before it (an empty one takes the image itself; where there is none, make one with"
             " update_doc)")
MORE_WORDS_OR_ALL = "Give more of the words around it, or all: true to change every one" + _NO_MORE
CUTS_A_MARK = "{text} cuts through {mark}. Quote the mark whole, with ⟦ and ⟧{way}"
CUTS_A_BREAK = ", and it can be replaced like a word."
CUTS_AN_IMAGE = ". To put another image in its place, use add_image_to_doc (replaces)."
CUTS_ANOTHER = ". What it stands for is not text: change that with update_doc."
PLACES_OVERLAP = "{text}: its places overlap; give more of the words around it."
OVERLAP = "{text} overlaps with replacement {other}."
OWN_SIGN = ("This passage has the sign ⟦ in its own text, which read_doc uses for things that are not text. Change it"
            " with update_doc.")
MARKS_DIFFER = ("The marks in ⟦ ⟧ stand for things that are not text. new_text must hold the same ones in the same"
                " order: {marks}.")
_SETTLE_FIRST = (" Settle it with settle_doc_suggestions (read_doc with threads gives its ID) only if it is due to be"
                 " settled: a suggestion left for somebody to see is not accepted to get past this. Otherwise reject"
                 " your own and suggest the whole change again in one call, or leave it and say so.")
SUGGESTED = "{text}: it is in a suggestion somebody still has to accept or reject." + _SETTLE_FIRST
_TOUCHES = (" right beside one somebody still has to accept or reject. Beside a pending insertion or deletion Google"
            " makes one suggestion of the two; a pending look stays a suggestion of its own, but new words right"
            " after it can take it on." + _SETTLE_FIRST)
BESIDE_SUGGESTED = "{text}: as a suggestion it would stand" + _TOUCHES
ADDED_BESIDE_SUGGESTED = "As a suggestion the new paragraphs would stand" + _TOUCHES
SAME = "old_text and new_text: they are the same."
LEFT_OUT = "{what}: Google leaves out this character without a word: U+{code:04X}. Use an ordinary one."
LEFT_ONE = "{text}: 1 more is inside {marks}, left as it is."
LEFT = "{text}: {count} more are inside {marks}, left as they are."
MIXED = "The words replaced did not all look the same; the new text has the look of the first one."
NOW_LINKS = "{text} now links to {target}"

HOW_MANY_PARAGRAPHS = f"Give 1 to {MOST_PARAGRAPHS} paragraphs."
ONE_ENTRY_EACH = "there is a line break in it; give one entry per paragraph."
LEADING_TAB = "it starts with a tab; Google would make it a level."
NO_SUCH_STYLE = 'there is no style "{style}" here. The styles: {styles}.'
SAY_WHERE = "Say where: one of after_text, before_text or at_end."
SAY_WHERE_FOR_IMAGE = "Say where: one of after_text, before_text, at_end or at_index."
NOT_A_START = "No paragraph of {part} starts at {index}. Give the first number of its line in read_doc."
STARTS_ELSEWHERE = "No paragraph of the body starts at {index}. One does in {parts}: give that ID as segment."
NO_SUCH_SEGMENT = ('There is no header or footer "{segment}" here. Those there are: {parts}. Leave segment out for the'
                   " body.")
SEGMENT_ALONE = "segment goes with at_index alone."
NO_IMAGE_IN_FOOTNOTE = "Google puts no image into a footnote."
WHICH_TAB = "The document has several tabs; name the one to add to: {tabs}."
END_SUGGESTED = ("The end of the paragraph {text}, or its style or list, is in a suggestion somebody still has to"
                 " accept or reject." + _SETTLE_FIRST)
OPEN_ADDRESS = "Give the full https address of an image that opens without signing in."
NO_SUCH_IMAGE = 'The document has no image "{image}". Its images: {images}.'

SPARE = ("An empty paragraph follows {text}. It takes the line end that was there: on that one, a suggested paragraph that"
         " leaves one list for another can end with no list once accepted. Leave it until the suggestions are accepted."
         " It can go then: with update_doc, deleteContentRange from the position before its start to its start (the line"
         " end of the paragraph it follows, which keeps its list; measured in the body and in a table cell).")
APART = ("{names}: added directly, {they} would stay in the list of the paragraph {side} the place. As a suggestion {they}"
         " cannot be hung on that paragraph, where the new text would stand right beside a suggestion somebody still has"
         " to accept or reject (beside a pending insertion or deletion Google makes one suggestion of the two), so"
         " {they_get} a list made for {them}. Measured: Google put such a list into the list right before it where that"
         " was Docs' own list of the kind asked for (numbers as 1., a., i.; bullets as ●, ○, ■), and left it a list of its"
         " own after a list of the other kind and after a list from a Word file numbered 1., 1.1. If {they} must be in"
         " that list and {are} not, reject this whole addition of yours and suggest it again once that suggestion is"
         " settled, which is done only if it is due to be settled; otherwise leave it and say so.")
NO_NUMBER = ("The headings like {them} are numbered by a list, which Google's tools cannot put a new heading into here:"
             " {names} {have} no number.")

NAME_THE_TAB = "Request {at} ({kind}): name the tab in {path} (tabs are in read_doc); without it {what}."
FIRST_TAB = "Google takes the first tab"
EVERY_TAB = "every tab is changed"
TAB_IS_KEPT = "The tab can be brought back from the document's version history, in Docs."

STYLES = ("body", *(f"heading {number}" for number in range(1, 7)), "bullet", "numbered")
# The styles that are lists, and Google's name for what each looks like.
_PRESETS = {"bullet": "BULLET_DISC_CIRCLE_SQUARE", "numbered": "NUMBERED_DECIMAL_ALPHA_ROMAN"}
_OTHER_NUMBERS = "NUMBERED_DECIMAL_NESTED"                          # the same at the first level

_PLACE = ("location", "endOfSegmentLocation")
_CELL = ("tableCellLocation.tableStartLocation",)
_CELLS = ("tableRange.tableCellLocation.tableStartLocation",)
_TABLE = ("tableStartLocation",)
_ITSELF = ("",)
# Per kind of raw request the object or objects that hold its `tabId` ("" is the request itself), or, for
# `tabsCriteria`, its `tabIds`.
TAB_AT: dict[str, tuple[str, ...]] = {
    **dict.fromkeys(("replaceAllText", "replaceNamedRangeContent", "deleteNamedRange"), ("tabsCriteria",)),
    **dict.fromkeys(("insertText", "insertTable", "insertPageBreak", "insertSectionBreak", "insertPerson",
                     "insertRichLink", "insertDate", "createFootnote"), _PLACE),
    **dict.fromkeys(("updateTextStyle", "updateParagraphStyle", "updateSectionStyle", "createParagraphBullets",
                     "deleteParagraphBullets", "createNamedRange", "deleteContentRange"), ("range",)),
    **dict.fromkeys(("insertTableRow", "insertTableColumn", "deleteTableRow", "deleteTableColumn"), _CELL),
    **dict.fromkeys(("mergeTableCells", "unmergeTableCells"), _CELLS),
    "updateTableCellStyle": _CELLS + _TABLE,
    **dict.fromkeys(("updateTableColumnProperties", "updateTableRowStyle", "pinTableHeaderRows"), _TABLE),
    **dict.fromkeys(("createHeader", "createFooter"), ("sectionBreakLocation",)),
    "updateDocumentTabProperties": ("tabProperties",),
    **dict.fromkeys(("deletePositionedObject", "updateDocumentStyle", "updateNamedStyle", "deleteHeader",
                     "deleteFooter", "deleteTab"), _ITSELF)}
# These have a place for a tab only together with a section; without one they act on the first tab alone.
_TAB_WITH_SECTION = ("createHeader", "createFooter")
# The new text in a raw request.
_TEXT_AT = {"insertText": "text", "replaceAllText": "replaceText", "replaceNamedRangeContent": "text"}

# What counts as the same when looking: curly and straight quotes, fixed and ordinary spaces. One character for one.
_ALIKE = str.maketrans({"’": "'", "‘": "'", "“": '"', "”": '"', "„": '"', "\u00a0": " ", "\u202f": " "})
_WORD = re.compile(r"\w")
# Straight quote -> the curly ones it can stand for, and the opening and closing one it becomes.
_CURLY = {"'": "’‘", '"': "“”„"}
_AS_CURLY = {"'": "‘’", '"': "“”"}
_JOINER = "\u200d"
_INDENT = ("indentStart", "indentFirstLine")
_LINK_LOOK = ("link", "underline", "foregroundColor")       # a link, and what Google gives one to be seen by


class DocRefused(ValueError):
    """The change is not made; the text says why."""


@dataclass(frozen=True)
class Plan:
    requests: list[dict]
    result: dict              # what the tool adds to its result when the write is done


@dataclass(frozen=True)
class Match:
    """A passage: the units `first` up to, not including, `last` of a paragraph."""
    paragraph: Paragraph
    first: int
    last: int
    cut: str = ""       # a mark that the text looked for begins or ends inside: a place in the listing, not a passage
    ours: bool = False  # it does so in the listing's own words or an ID, not in text of the document


@dataclass(frozen=True)
class _Edit:
    """One change within one paragraph: the units `first` up to `last` make way for `text`."""
    paragraph: Paragraph
    passage: int        # the first unit of the passage it belongs to
    first: int
    last: int
    text: str
    look: dict          # the textStyle of `text`
    inside: int | None  # the unit before which `text` goes in to have their link, when it has the link of words here
    line_end: bool      # the paragraph's line end goes too
    mixed: bool         # the words replaced had more than one look


@dataclass(frozen=True)
class _Group:
    """New paragraphs that one insertion makes, and their carrier: the paragraph it goes into, whose style and list
    Google gives them."""
    carrier: Paragraph
    side: str           # "after" the carrier's text, "before" it, or "into" a carrier that is empty
    new: list           # (style, text) of each
    spare: bool = False  # "after" or "into": an empty paragraph follows them and takes the carrier's line end
    apart: int = 0      # how many of them, from the end away from the carrier, a direct addition would keep in the
                        # list of the paragraph on the other side of the gap, which a suggestion cannot be hung on

    @property
    def start(self) -> int:
        """Where the first of them starts once they are in."""
        return self.carrier.end if self.side == "after" else self.carrier.start


# --- the text ---

def check_text(text: str, what: str) -> None:
    """Refuses a character that Google leaves out of new text without a word: after that the old passage is gone and
    every later position is off. `what` names the text in the refusal."""
    for character in text:
        code = ord(character)
        if (code < 0x20 and character not in "\t\n\x0b" or 0x7F <= code <= 0x9F
                or unicodedata.category(character) == "Co"):
            raise DocRefused(LEFT_OUT.format(what=what, code=code))


def clusters(texts) -> list[int]:
    """The boundaries between whole characters as people see them: indexes into `texts`, its start and end included.
    `texts` is a text, or the texts of units, where a mark (longer than one character) stands by itself. A cluster is
    a character with the combining marks, skin tones, joined parts and tag characters after it, or a pair of flag
    letters."""
    bounds = [0]
    while bounds[-1] < len(texts):
        at = bounds[-1] + 1
        if len(texts[at - 1]) == 1:
            if _is_flag_letter(texts[at - 1]) and at < len(texts) and _is_flag_letter(texts[at]):
                at += 1
            while at < len(texts) and _goes_with_the_one_before(texts, at):
                at += 1
        bounds.append(at)
    return bounds


def _is_flag_letter(text: str) -> bool:
    return "\U0001F1E6" <= text <= "\U0001F1FF"


def _goes_with_the_one_before(texts, at: int) -> bool:
    text = texts[at]
    if len(text) > 1:
        return False
    return (text == _JOINER or texts[at - 1] == _JOINER and not text.isspace()
            or unicodedata.category(text).startswith("M")       # variation selectors among them
            or "\U0001F3FB" <= text <= "\U0001F3FF"             # skin tones
            or "\U000E0020" <= text <= "\U000E007F")            # tags, as in the flag of England


def _words(texts) -> list[tuple[int, int]]:
    """`texts` cut into words and single other characters, each a (start, end): a run of clusters that start with a
    word character, or one other cluster."""
    cut, in_word = [], False
    for start, end in pairwise(clusters(texts)):
        word = bool(_WORD.match(texts[start]))
        if word and in_word:
            cut[-1] = (cut[-1][0], end)
        else:
            cut.append((start, end))
        in_word = word
    return cut


def _shown(unit: Unit) -> str:
    """A unit as the listing shows it."""
    return SHOWN_BREAK if unit.text == LINE_BREAK else unit.text


def _quoted(text: str) -> str:
    return f'"{_short(text)}"'


def _short(text: str) -> str:
    return text if len(text) <= QUOTED else text[:QUOTED - 1] + "…"


def _and_more(named: list, count: int) -> list:
    """These, and how many there are besides, of `count` in all."""
    return [*named, f"and {count - len(named)} more"] if count > len(named) else named


# --- finding a passage ---

def find(doc: Doc, text: str, *, tab: str = "", every: bool = False, advice: str = MORE_WORDS) -> list[Match]:
    """Where `text` stands in the document (or in the tab) as the listing shows it, within one paragraph and between
    whole characters. It has to be there once, unless `every`; then its places may not overlap. A place inside a mark
    counts where it is the document's own text, such as a date's, but is none to change: with `every` it is given too,
    as `cut`. The listing's own words and IDs do not count. `advice`: what the refusal of a text with several places
    says to do."""
    if tab:
        _check_tab(doc, tab)
    wanted, matches = text.translate(_ALIKE), []
    for paragraph in doc.paragraphs:
        if not tab or paragraph.tab == tab:
            matches += _matches(paragraph, wanted)
    if not matches:
        raise DocRefused(NOT_FOUND.format(text=_quoted(text)))
    cut, matches = matches[0].cut, [match for match in matches if not match.ours]
    if not every and len(matches) > 1:
        places = _and_more([_place(doc, match) for match in matches[:PLACES]], len(matches))
        raise DocRefused(SEVERAL.format(text=_quoted(text), count=len(matches),
                                        places="\n".join(f"- {place}" for place in places), advice=advice))
    passages = [match for match in matches if not match.cut]
    if not passages:
        mark = matches[0].cut if matches else cut
        way = (CUTS_A_BREAK if mark == SHOWN_BREAK else CUTS_AN_IMAGE if mark.startswith("⟦image ") else CUTS_ANOTHER)
        raise DocRefused(CUTS_A_MARK.format(text=_quoted(text), mark=mark, way=way))
    if any(one.paragraph is other.paragraph and other.first < one.last for one, other in pairwise(passages)):
        raise DocRefused(PLACES_OVERLAP.format(text=_quoted(text)))
    return matches


def _check_tab(doc: Doc, tab: str) -> None:
    try:
        title_of(doc, tab)
    except NoSuchTab as unknown:
        raise DocRefused(str(unknown)) from None


def _matches(paragraph: Paragraph, wanted: str) -> list[Match]:
    """Every place of `wanted`, at every start: the count decides whether a passage is named exactly."""
    shown = [_shown(unit) for unit in paragraph.units]
    listed = "".join(shown).translate(_ALIKE)
    start = listed.find(wanted)
    if start < 0:
        return []
    offsets = [0]
    for text in shown:
        offsets.append(offsets[-1] + len(text))
    bounds = {offsets[at]: at for at in clusters([unit.text for unit in paragraph.units])}
    inside = {place: at for at, text in enumerate(shown) for place in range(offsets[at] + 1, offsets[at + 1])}
    matches = []
    while start >= 0:
        end = start + len(wanted)
        if (start in bounds or start in inside) and (end in bounds or end in inside):
            cuts = [(shown[inside[place]], place - offsets[inside[place]]) for place in (start, end) if place in inside]
            ours = not all(own_text(mark)[0] <= at <= own_text(mark)[1] for mark, at in cuts)
            first = bounds[start] if start in bounds else inside[start]
            last = bounds[end] if end in bounds else inside[end] + 1
            matches.append(Match(paragraph, first, last, cuts[0][0] if cuts else "", ours))
        start = listed.find(wanted, start + 1)
    return matches


def _place(doc: Doc, match: Match) -> str:
    """A place in words: its tab when there are several, the part of the document, and what stands around it."""
    paragraph = match.paragraph
    named = [f'tab "{paragraph.tab_title}"'] if len(doc.tabs) > 1 else []
    if paragraph.segment:
        named.append(_segment_kinds(doc)[paragraph.segment])
    if paragraph.place:
        named.append("table cell in row {}, column {}".format(*paragraph.place[-2:]))
    before, passage, after = ("".join(_shown(unit) for unit in units) for units in (
        paragraph.units[:match.first], paragraph.units[match.first:match.last], paragraph.units[match.last:]))
    if len(before) > AROUND:
        before = "…" + before[-AROUND:]
    if len(after) > AROUND:
        after = after[:AROUND] + "…"
    around = f'"{before}{_short(passage)}{after}"'
    return f"{', '.join(named)}: {around}" if named else around


def _segment_kinds(doc: Doc) -> dict:
    """Segment ID -> "header", "footer" or "footnote", from the listing's own lines (`--- header kix.abc ---`)."""
    parts = [line.split() for line in doc.lines if line.startswith("--- ")]
    return {words[-2]: words[1] for words in parts}


# --- replacing ---

def plan_replacements(doc: Doc, replacements: list[dict], *, tab: str = "", suggest: bool = False) -> Plan:
    """The requests that replace passages named by their text (`old_text`, `new_text`, and `all` for every place):
    all of them, or a refusal that names the first that cannot be done. One whose places all read as asked already
    changes none, and is refused only when nothing else changes either. `suggest`: the requests are sent as a
    suggestion."""
    if not 1 <= len(replacements) <= MOST:
        raise DocRefused(HOW_MANY + NOTHING)
    taken, edits, notes, places_changed = {}, [], [], 0
    for number, replacement in enumerate(replacements, 1):
        try:
            per_place, left = _replace(doc, replacement, tab, taken, number, suggest)
        except DocRefused as refused:
            raise DocRefused(f"Replacement {number}: {refused}{NOTHING}") from None
        places_changed += sum(1 for place in per_place if place)
        edits += [edit for place in per_place for edit in place]
        if left:
            marks = list(dict.fromkeys(match.cut for match in left))
            notes.append((LEFT_ONE if len(left) == 1 else LEFT).format(
                text=_quoted(replacement["old_text"]), count=len(left),
                marks=", ".join(_and_more(marks[:PLACES], len(marks)))))
    if not edits:
        raise DocRefused(f"Replacement 1: {SAME}{NOTHING}")
    return Plan(_in_order(doc, edits, suggest), {"places_changed": places_changed, **_result(doc, edits, notes)})


def _replace(doc: Doc, replacement: dict, tab: str, taken: dict, number: int,
             suggest: bool) -> tuple[list[list[_Edit]], list[Match]]:
    """One replacement's edits, place by place, and the places that stay because they are inside a mark. `taken`: per
    paragraph the passages of the replacements before it, each after its replacement's number; this one's are added.
    `suggest`: the edits are to be sent as a suggestion."""
    old_text, new_text = replacement["old_text"], replacement["new_text"]
    if not old_text:
        raise DocRefused(NO_OLD_TEXT)
    if "\n" in old_text:
        raise DocRefused(ONE_PARAGRAPH)
    if old_text == new_text:
        raise DocRefused(SAME)
    found = find(doc, old_text, tab=tab, every=replacement.get("all", False), advice=MORE_WORDS_OR_ALL)
    matches = [match for match in found if not match.cut]
    for match in matches:
        for other, first, last in taken.get(_key(match.paragraph), []):
            if first < match.last and match.first < last:
                raise DocRefused(OVERLAP.format(text=_quoted(old_text), other=other))
    for match in matches:
        taken.setdefault(_key(match.paragraph), []).append((number, match.first, match.last))
    return ([_edits(match, old_text, new_text, _gap(doc, match.paragraph, after=False)[0],
                    _gap(doc, match.paragraph, after=True)[1], suggest) for match in matches],
            [match for match in found if match.cut])


def _key(paragraph: Paragraph) -> tuple:
    return paragraph.tab, paragraph.segment, paragraph.start


def _edits(match: Match, old_text: str, new_text: str, above: Paragraph | None, below: Paragraph | None,
           suggest: bool) -> list[_Edit]:
    """What changes in one place: the edits of each stretch between its marks. `above`: the paragraph whose line end
    stands right before the passage's paragraph; `below`: the one that starts right after its line end. `suggest`: the
    edits are to be sent as a suggestion."""
    units = match.paragraph.units
    if any(unit.text == "⟦" for unit in units[match.first:match.last]):
        raise DocRefused(OWN_SIGN)
    marks = [at for at in range(match.first, match.last) if units[at].mark]
    pieces = _cut_at_marks(new_text, [units[at].text for at in marks])
    written = _as_written(units[match.first:match.last], old_text)
    curled = _curled_quotes(units[match.first:match.last], written)
    starts, ends = [match.first, *(at + 1 for at in marks)], [*marks, match.last]
    edits = []
    for first, last, piece in zip(starts, ends, pieces):
        for edit in _stretch_edits(match, first, last, written[first - match.first:last - match.first], piece, curled):
            check_text(edit.text, "new_text")
            if _touches_a_suggestion(edit, above) or "\n" in edit.text and edit.paragraph.style_suggested:
                raise DocRefused(SUGGESTED.format(text=_quoted(old_text)))   # a cut hands a suggested style or list on
            if suggest and _beside_a_suggestion(edit, above, below):
                raise DocRefused(BESIDE_SUGGESTED.format(text=_quoted(old_text)))
            edits.append(edit)
    return edits


def _cut_at_marks(new_text: str, marks: list[str]) -> list[str]:
    """`new_text` cut at the passage's marks, one piece more than there are marks; a soft line break becomes the
    character. A mark that is missing, or a ⟦ that is left over, is a difference."""
    pieces, rest = [], new_text
    for mark in marks:
        at = rest.translate(_ALIKE).find(mark.translate(_ALIKE))
        if at < 0:
            break
        pieces.append(rest[:at])
        rest = rest[at + len(mark):]
    pieces = [piece.replace(SHOWN_BREAK, LINE_BREAK) for piece in [*pieces, rest]]
    if len(pieces) <= len(marks) or any("⟦" in piece for piece in pieces):
        raise DocRefused(MARKS_DIFFER.format(marks=", ".join(marks) or "none"))
    return pieces


def _as_written(units, old_text: str) -> list[str]:
    """For each unit of a passage what the agent wrote for it: a straight quote, say, where the document's is curly."""
    written, at = [], 0
    for unit in units:
        size = len(_shown(unit))
        written.append(old_text[at:at + size])
        at += size
    return written


def _curled_quotes(units, written: list[str]) -> set[str]:
    """The straight quotes that new text of a passage gets curly: when the agent wrote straight ones for curly ones
    of the document, those, and a kind the passage has none of. A kind it has straight, or that the agent wrote
    curly, is put in as given."""
    had = {straight: [(unit.text, wrote) for unit, wrote in zip(units, written) if unit.text in (straight, *curly)]
           for straight, curly in _CURLY.items()}
    stood = {straight for straight, quotes in had.items() if any(
        text != straight and wrote == straight for text, wrote in quotes)}
    return stood | {straight for straight, quotes in had.items() if not quotes} if stood else set()


def _curl(text: str, quotes: set[str], before: str) -> str:
    """`text` with these straight quotes made curly: the opening one at the start of a paragraph and after white
    space, an opening bracket or an opening quote of the other kind, else the closing one. `before` is what
    stands before it in its paragraph."""
    curled = []
    for character in text:
        if character in quotes:
            character = _AS_CURLY[character][0 if _opens(character, before) else 1]
        curled.append(character)
        before = character
    return "".join(curled)


def _opens(quote: str, before: str) -> bool:
    """Whether a straight quote after this text opens."""
    return not before or before[-1].isspace() or (
        unicodedata.category(before[-1]) in ("Ps", "Pi") and before[-1] not in _CURLY[quote])


def _stretch_edits(match: Match, first: int, last: int, written: list[str], new: str, quotes: set[str]) -> list[_Edit]:
    """The changes that make the units `first` up to `last`, a stretch without marks, read `new`: one for each part
    that differs, between two words or signs that stay, but for the letters that a word with a link or a look on a part
    of it shares with the new one at its ends. A stretch begins and ends between whole characters, so its
    clusters are the paragraph's. A word stays when `new` has it as the document or as the agent wrote it."""
    units = match.paragraph.units
    before = units[first - 1].text if first else ""
    old, curled = [unit.text for unit in units[first:last]], _curl(new, quotes, before)
    old_words, new_words = _words(old), _words(new)
    keys, new_keys = _keys(old_words, old, old, before, quotes), _keys(new_words, new, curled, before, quotes)

    def same(at, other):
        word, (start, end) = new[slice(*new_words[other])], old_words[at]
        return word == "".join(old[start:end]) or (
            word == "".join(written[start:end]) and keys[at] == new_keys[other])

    looks = [[_look(unit) for unit in units[first + start:first + end]] for start, end in old_words]
    pairs = [pair for pair in _matched(keys, new_keys, looks) if same(*pair)]
    edits = []
    for (at, other), (end, new_end) in pairwise([(-1, -1), *pairs, (len(old_words), len(new_words))]):
        at, other = at + 1, other + 1
        while at < end and other < new_end and same(at, other):             # the spaces beside what stays
            at, other = at + 1, other + 1
        while at < end and other < new_end and same(end - 1, new_end - 1):
            end, new_end = end - 1, new_end - 1
        if at == end and other == new_end:
            continue
        start = stop = first + (old_words[at - 1][1] if at else 0)
        put = put_end = new_words[other - 1][1] if other else 0
        if at < end:
            stop = first + old_words[end - 1][1]
        if other < new_end:
            put_end = new_words[new_end - 1][1]
        if at < end and other < new_end:            # what stays of a word that changes its look inside
            if any(look != looks[at][0] for look in looks[at]):
                size = _shared(units[start:stop], curled[put:put_end])
                start, put = start + size, put + size
            if any(look != looks[end - 1][0] for look in looks[end - 1]):
                size = _shared(units[start:stop], curled[put:put_end], at_end=True)
                stop, put_end = stop - size, put_end - size
        edits.append(_edit(match, first, last, start, stop, curled[put:put_end]))
    return edits


def _keys(words: list[tuple[int, int]], texts, around, before: str, quotes: set[str]) -> list[str]:
    """Each word or sign as it is compared: in plain characters, and one of these `quotes`, which new text gets curly,
    with whether it opens, by what stands before it (in `around`, the first one after `before`)."""
    keys = []
    for start, end in words:
        key = "".join(texts[start:end]).translate(_ALIKE)
        if key in quotes:
            key += "opens" if _opens(key, around[start - 1] if start else before) else "closes"
        keys.append(key)
    return keys


def _matched(old: list[str], new: list[str], looks: list[list[dict]]) -> list[tuple[int, int]]:
    """The words and signs that stay, as pairs of indexes into old and new, in order: of all ways to keep them the one
    that keeps most; of those, most that have a link, or a look (`looks`: of each in old, its characters') that is not
    the usual one here; of those, most neighbours as neighbours, the ones of one look before others. Spaces are left
    out. Where more than MOST_PAIRS pairs read the same, the words and signs there most often stay only beside others
    that do."""
    ours, theirs = ([at for at, key in enumerate(keys) if not key.isspace()] for keys in (old, new))
    usual = Counter(json.dumps(looks[at][0], sort_keys=True) for at in ours).most_common(1)
    usual = json.loads(usual[0][0]) if usual else {}
    places, often, pairs = {}, Counter(old[at] for at in ours), 0
    for other, at in enumerate(theirs):
        places.setdefault(new[at], []).append(other)
    for key in sorted(places, key=lambda key: often[key] * len(places[key])):
        pairs += often[key] * len(places[key])
        if pairs > MOST_PAIRS:
            del places[key]
    # What is worth more counts in a higher power of `base`, more than all that is worth less can add up to. A chain is
    # (worth, its last link in `chain`); `best[n]` is the best one that ends in a span of places in new before n
    # (a Fenwick tree), `above` those that end at the word before this one, by place.
    base = len(ours) + 1
    best, chain, last, above = [(0, -1)] * (len(theirs) + 1), [], (0, -1), {}
    for number, at in enumerate(ours):
        own = any("link" in look or look != usual for look in looks[at])
        beside = 1 + base * (number > 0 and looks[ours[number - 1]][-1] == looks[at][0])
        here = {}
        for other in places.get(old[at], ()):
            worth, before = above.get(other - 1, (0, -1))
            worth += beside if before >= 0 else 0
            span = other
            while span:
                if best[span][0] > worth:
                    worth, before = best[span]
                span &= span - 1
            here[other] = (worth + base ** 3 + base ** 2 * own, len(chain))
            chain.append((at, theirs[other], before))
        for other, end in here.items():
            last = max(last, end, key=itemgetter(0))
            span = other + 1
            while span < len(best):
                best[span] = max(best[span], end, key=itemgetter(0))
                span += span & -span
        above = here
    kept, link = [], last[1]
    while link >= 0:
        at, other, link = chain[link]
        kept.append((at, other))
    return kept[::-1]


def _shared(ours, theirs: str, *, at_end: bool = False) -> int:
    """How many units at the start, or at the end, the new text has too, in whole characters."""
    one, other = ([texts[start:end] for start, end in pairwise(clusters(texts))]
                  for texts in ("".join(unit.text for unit in ours), theirs))
    both = zip(reversed(one), reversed(other)) if at_end else zip(one, other)
    return sum(len(text) for text, _ in takewhile(lambda pair: pair[0] == pair[1], both))


def _edit(match: Match, first: int, last: int, start: int, end: int, text: str) -> _Edit:
    """The units `start` up to `end` of the stretch `first` up to `last` make way for `text`. An addition beside a
    link does not become part of it."""
    paragraph, units = match.paragraph, match.paragraph.units
    if end > start:
        model = next((unit for unit in units[start:end] if _WORD.match(unit.text)), units[start])
    elif start > first:
        model = units[start - 1]
    elif start < last:
        model = units[start]
    else:
        model = _nearest_text(match, start)
    look = _look(model) if model else {}
    if start == end and "link" in look and not _link_around(units, start):
        after_it = start < last and "link" not in units[start].style
        look = _look(units[start]) if after_it else {key: look[key] for key in look if key not in _LINK_LOOK}
    looks = [_look(unit) for unit in units[start:end] if not unit.text.isspace()]
    inside = next((start + at for at in clusters([unit.text for unit in units[start:end]])
                   if text and "link" in look and _link_around(units, start + at) == look["link"]), None)
    return _Edit(paragraph=paragraph, passage=match.first, first=start, last=end, text=text, look=look, inside=inside,
                 line_end=not text and (start, end) == (0, len(units))
                 and not paragraph.end_must_stay and not paragraph.image_beside,
                 mixed=bool(text) and any(each != looks[0] for each in looks))


def _look(unit: Unit) -> dict:
    return {key: unit.style[key] for key in TS if key in unit.style}


def _link_around(units, at: int) -> dict | None:
    """The link that the units on both sides of the place before unit `at` have."""
    links = [unit.style.get("link") for unit in units[max(at - 1, 0):at + 1]]
    return links[0] if len(links) == 2 and links[0] == links[1] else None


def _nearest_text(match: Match, at: int) -> Unit | None:
    """The passage's text unit nearest to the place before unit `at` that is in no suggestion, the one before it when
    two are as near; None in a passage of marks alone."""
    units = match.paragraph.units
    text = [each for each in range(match.first, match.last) if not units[each].mark and not units[each].suggested]
    nearest = min(text, key=lambda each: at - each if each < at else each - at + 1, default=None)
    return None if nearest is None else units[nearest]


def _touches_a_suggestion(edit: _Edit, above: Paragraph | None) -> bool:
    """Whether an edit changes something in a pending suggestion, or only adds and does it within one. `above`: the
    paragraph whose line end stands right before this one's start."""
    paragraph, units = edit.paragraph, edit.paragraph.units
    if edit.first < edit.last:
        return (any(unit.suggested for unit in units[edit.first:edit.last])
                or edit.line_end and _end_holds_a_suggestion(paragraph))
    return _inside_a_suggestion(above, paragraph, edit.first)


def _end_holds_a_suggestion(paragraph: Paragraph) -> bool:
    """Whether taking the paragraph's line end away, or cutting new paragraphs from it, would settle a pending
    suggestion: the line end's own text is in one, or the paragraph's style or list, which the line end holds."""
    return paragraph.end_suggested or paragraph.style_suggested


def _beside_a_suggestion(edit: _Edit, above: Paragraph | None, below: Paragraph | None) -> bool:
    """Whether an edit sent as a suggestion would touch a pending one: pending-suggestion content stands right
    before what it adds and deletes, or right after it. Google gives a suggested insertion or deletion the ID of a
    pending one it touches, on either side and across a line end (measured 2026-12-25, issue #35), so the two could
    only be settled together; with one ordinary character between them each keeps its own. A suggested look does not
    join, but words suggested right after one take it on; the model does not tell the kinds apart, and no side of one
    is planned. `below`: the paragraph that starts right after this one's line end, which a whole paragraph is deleted
    with."""
    paragraph = edit.paragraph
    before, _ = _suggested_beside(above, paragraph, edit.first)
    if edit.line_end:
        after = bool(below) and _suggested_beside(paragraph, below, 0)[1]
    else:
        _, after = _suggested_beside(above, paragraph, edit.last)
    return before or after


def _suggested_beside(above: Paragraph | None, paragraph: Paragraph, at: int) -> tuple[bool, bool]:
    """Whether pending-suggestion content stands right before, and right after, the place before unit `at` of a
    paragraph: a unit or a line end, the line end of `above` at the paragraph's start (None where nothing stands
    there)."""
    units = paragraph.units
    before = units[at - 1].suggested if at else bool(above and above.end_suggested)
    after = units[at].suggested if at < len(units) else paragraph.end_suggested
    return before, after


def _inside_a_suggestion(above: Paragraph | None, paragraph: Paragraph, at: int) -> bool:
    """Whether the place before unit `at` of a paragraph has pending-suggestion content right on both sides. Such a
    place is inside a suggestion, whatever the IDs: Google keeps one suggestion across neighbouring runs and
    paragraphs, and text put in there becomes part of it."""
    return all(_suggested_beside(above, paragraph, at))


def _joins_a_suggestion(above: Paragraph | None, paragraph: Paragraph, at: int, suggest: bool) -> bool:
    """Whether text put at the place before unit `at` of a paragraph becomes part of a pending suggestion: put there
    directly, inside one; as a suggestion, also right beside one (see `_beside_a_suggestion`)."""
    sides = _suggested_beside(above, paragraph, at)
    return any(sides) if suggest else all(sides)


# --- the requests ---

def _in_order(doc: Doc, edits: list[_Edit], suggest: bool) -> list[dict]:
    """The requests of all edits, per tab and segment from the last position to the first, so that none moves
    another's. Where two act at one position, the later passage comes first: what the other one adds there then lands
    before it."""
    segments = {}
    for paragraph in doc.paragraphs:
        segments.setdefault((paragraph.tab, paragraph.segment), len(segments))
    last_first = sorted(edits, key=lambda edit: (_position(edit.paragraph, edit.first), edit.passage, edit.first),
                        reverse=True)
    last_first.sort(key=lambda edit: segments[edit.paragraph.tab, edit.paragraph.segment])
    return [request for edit in last_first for request in _requests(edit, suggest)]


def _position(paragraph: Paragraph, at: int) -> int:
    """Google's position of the place before unit `at`; after the last unit that is the line end's."""
    return paragraph.units[at].start if at < len(paragraph.units) else paragraph.end - 1


def _segment(paragraph: Paragraph) -> dict:
    """What names a paragraph's tab and segment in a location or a range."""
    return {"tabId": paragraph.tab, **({"segmentId": paragraph.segment} if paragraph.segment else {})}


def range_of(match: Match) -> dict:
    """Google's range of a passage: startIndex, endIndex, tabId and, outside the body, segmentId."""
    paragraph = match.paragraph
    return {"startIndex": _position(paragraph, match.first), "endIndex": _position(paragraph, match.last),
            **_segment(paragraph)}


def _length(text: str) -> int:
    """The positions a text takes."""
    return sum(2 if ord(character) > 0xFFFF else 1 for character in text)


def _requests(edit: _Edit, suggest: bool) -> list[dict]:
    """The new text before the old, then the old text away, then the look of the new set outright. Text that is to have
    a link goes inside the linked words and has it from there. Only a web address is set too, which holds when another
    edit takes the words beside it away; Google sets no link to a bookmark. One linked character has no inside, so
    there any link is set. In a suggestion nothing is taken away before it is accepted, and a link set inside linked
    words is a suggestion of its own, so there none is set."""
    paragraph = edit.paragraph
    where = _segment(paragraph)
    start = _position(paragraph, edit.first)
    end = paragraph.end if edit.line_end else _position(paragraph, edit.last)
    at = start if edit.inside is None else _position(paragraph, edit.inside)
    size = _length(edit.text)
    requests = []
    if edit.text:
        requests.append({"insertText": {"location": {"index": at, **where}, "text": edit.text}})
    for first, last in ((at + size, end + size), (start, at)):
        if first < last:
            requests.append({"deleteContentRange": {"range": {"startIndex": first, "endIndex": last, **where}}})
    if edit.text:
        is_set = edit.inside is None or "url" in edit.look["link"] and not suggest
        fields = [field for field in TS if field != "link" or is_set]
        requests.append({"updateTextStyle": {
            "range": {"startIndex": start, "endIndex": start + size, **where},
            "textStyle": {key: edit.look[key] for key in fields if key in edit.look}, "fields": ",".join(fields)}})
    return requests


# --- what the result says ---

def _result(doc: Doc, edits: list[_Edit], notes: list[str]) -> dict:
    """Each changed paragraph as it reads after all edits, in document order, and as a note these, where words of
    several looks were replaced, and each link the paragraph has more of than before: with this text to this target."""
    by_paragraph = {}
    for edit in edits:
        by_paragraph.setdefault(_key(edit.paragraph), []).append(edit)
    changed, mixed, linked = [], [], []
    for paragraph in doc.paragraphs:
        own = by_paragraph.get(_key(paragraph))
        if own:
            reads = _reads(paragraph, own)
            changed.append({**({"tab": paragraph.tab_title} if len(doc.tabs) > 1 else {}), "text": reads})
            if any(edit.mixed for edit in own):
                mixed.append(_quoted(reads))
            linked += [NOW_LINKS.format(text=_quoted(text), target=_leads_to(doc, json.loads(target)))
                       for text, target in _links(_after(paragraph, own)) - _links(_after(paragraph, []))]
    result = {"changed": _up_to_limit(changed)}
    if mixed:
        notes = [*notes, f"{MIXED} In: {'; '.join(_and_more(mixed[:PLACES], len(mixed)))}."]
    linked = list(dict.fromkeys(linked))
    if linked:
        notes = [*notes, "; ".join(_and_more(linked[:PLACES], len(linked)))]
    return {**result, "note": " ".join(notes)} if notes else result


def _after(paragraph: Paragraph, edits: list[_Edit]) -> list[tuple[str, dict | None]]:
    """The paragraph's characters and marks after these edits, as the listing shows them, each with its link."""
    parts = [(_shown(unit), unit.style.get("link")) for unit in paragraph.units]
    for edit in sorted(edits, key=lambda edit: (edit.passage, edit.first), reverse=True):
        parts[edit.first:edit.last] = [(SHOWN_BREAK if character == LINE_BREAK else character, edit.look.get("link"))
                                       for character in edit.text]
    return parts


def _links(parts: list[tuple[str, dict | None]]) -> Counter:
    """How many there are among these of each link: the text of neighbours that lead to one target, within a line, and
    the target, as JSON."""
    runs = groupby(parts, key=lambda part: None if part[0] == "\n" else part[1])
    return Counter(("".join(text for text, _ in run), json.dumps(link, sort_keys=True)) for link, run in runs if link)


def _leads_to(doc: Doc, link: dict) -> str:
    """A link's address; for one within the document the heading or tab it leads to, or the ID when that is all there
    is, as for a bookmark."""
    if "heading" in link:
        place = link["heading"]
        texts = [_quoted(each.text) for each in doc.paragraphs
                 if (each.tab, each.style.get("headingId")) == (place.get("tabId"), place.get("id"))]
        return f"the heading {texts[0] if texts else place.get('id')}"
    if "bookmark" in link:
        return f"the bookmark {link['bookmark'].get('id')}"
    if "tabId" in link:
        titles = dict(doc.tabs)
        return f"the tab {_quoted(titles[link['tabId']]) if link['tabId'] in titles else link['tabId']}"
    return link.get("url", "a place in the document")


def _reads(paragraph: Paragraph, edits: list[_Edit]) -> str:
    if any(edit.line_end for edit in edits):
        return REMOVED
    if any((edit.first, edit.last, edit.text) == (0, len(paragraph.units), "") for edit in edits):
        return EMPTIED if paragraph.image_beside else EMPTIED_LAST
    return "".join(text for text, _ in _after(paragraph, edits))


def _up_to_limit(changed: list[dict]) -> list:
    """The changed paragraphs up to LIMIT characters of text (the first one however long), and how many are left."""
    size = 0
    for at, each in enumerate(changed):
        size += len(each["text"])
        if at and size > LIMIT:
            return _and_more(changed[:at], len(changed))
    return changed


# --- adding paragraphs and images ---

def plan_paragraphs(doc: Doc, paragraphs: list[dict], *, after_text: str = "", before_text: str = "",
                    at_end: bool = False, tab: str = "", suggest: bool = False) -> Plan:
    """The requests that add paragraphs (`text`, and `style` from STYLES) after or before the one a passage is in, or
    at the end of the body. The result names the headings left without the number those like them have. `suggest`: the
    requests are sent as a suggestion."""
    if not 1 <= len(paragraphs) <= MOST_PARAGRAPHS:
        raise DocRefused(HOW_MANY_PARAGRAPHS)
    new = [(each["style"], each["text"]) for each in paragraphs]
    for number, (style, text) in enumerate(new, 1):
        _check_paragraph(style, text, f"Paragraph {number}")
    new = [(style, text.replace(SHOWN_BREAK, LINE_BREAK)) for style, text in new]
    groups, where = _groups(doc, new, after_text, before_text, at_end, tab, MORE_WORDS, suggest)
    if groups[0].side == "into" and not new[0][1]:          # an empty one cannot fill it: it goes after it
        groups = [replace(groups[0], side="after")]
    additions = [_addition(doc, group) for group in groups]
    result = {"added": len(new), "where": where}
    unnumbered = [_quoted(text.replace(LINE_BREAK, SHOWN_BREAK)) for _, texts in reversed(additions) for text in texts]
    notes = [_apart_note(group) for group in groups if group.apart]
    notes += [SPARE.format(text=_quoted(group.new[-1][1].replace(LINE_BREAK, SHOWN_BREAK)))
              for group in groups if group.spare]
    if unnumbered:
        them, have = ("them", "have") if len(unnumbered) > 1 else ("it", "has")
        names = ", ".join(_and_more(unnumbered[:PLACES], len(unnumbered)))
        notes.append(NO_NUMBER.format(them=them, names=names, have=have))
    if notes:
        result["note"] = " ".join(notes)
    return Plan([request for requests, _ in additions for request in requests], result)


def plan_image(doc: Doc, url: str, *, after_text: str = "", before_text: str = "", at_end: bool = False,
               at_index: int | None = None, segment: str = "", tab: str = "", width: float = 0,
               height: float = 0) -> Plan:
    """The requests that add an image in a paragraph of its own, placed as body text is, or, with `at_index`, in the
    empty paragraph that starts there. `segment`: the ID of the header or footer whose position `at_index` is, "" for
    the body. `width` and `height` in points, 0 for one not given."""
    _check_address(url)
    if [bool(after_text), bool(before_text), bool(at_end), at_index is not None].count(True) != 1:
        raise DocRefused(SAY_WHERE_FOR_IMAGE)
    if segment and at_index is None:
        raise DocRefused(SEGMENT_ALONE)
    new = [("body", "")]
    if at_index is None:
        (group,), where = _groups(doc, new, after_text, before_text, at_end, tab,
                                  MORE_WORDS_FOR_IMAGE.format(which=BEFORE_IT if before_text else AFTER_IT))
    else:
        paragraph = _starting_at(doc, at_index, segment, tab)
        if paragraph.units:
            (group,), where = _beside(doc, paragraph, new, after=True)
        else:
            if paragraph.end_suggested:     # the image goes into it: its style or list stays as it is
                _check_end(paragraph)
            group, where = _Group(paragraph, "into", []), f"in the empty paragraph at {at_index}"
            where += f" of {_segment_kinds(doc)[segment]} {segment}" if segment else ""
    size = {side: {"magnitude": points, "unit": "PT"} for side, points in (("width", width), ("height", height))
            if points}
    image = {"uri": url, "location": {"index": group.start, **_segment(group.carrier)},
             **({"objectSize": size} if size else {})}
    requests, _ = _addition(doc, group)
    return Plan([*requests, {"insertInlineImage": image}], {"added": 1, "where": where})


def _starting_at(doc: Doc, index: int, segment: str, tab: str) -> Paragraph:
    """The paragraph of the tab's body, or of this header or footer of it, that starts at a position. Each of them
    counts its positions for itself."""
    tab, kinds = _one_tab(doc, tab), _segment_kinds(doc)
    paragraphs = [each for each in doc.paragraphs if each.tab == tab]
    named = {each.segment: f"{kinds[each.segment]} {each.segment}" for each in paragraphs if each.segment}
    parts = {one: name for one, name in named.items() if kinds[one] != "footnote"}
    if segment in named and segment not in parts:
        raise DocRefused(NO_IMAGE_IN_FOOTNOTE)
    if segment and segment not in parts:
        raise DocRefused(NO_SUCH_SEGMENT.format(segment=segment, parts=", ".join(parts.values()) or "none"))
    starting = {each.segment: each for each in paragraphs if each.start == index}
    if segment not in starting:
        elsewhere = ", ".join(parts[one] for one in starting if one in parts)
        raise DocRefused(STARTS_ELSEWHERE.format(index=index, parts=elsewhere) if elsewhere and not segment else
                         NOT_A_START.format(index=index, part=parts.get(segment, "the body")))
    return starting[segment]


def plan_image_swap(doc: Doc, url: str, image_id: str) -> Plan:
    """The request that puts another image in the place of one; it keeps its size."""
    _check_address(url)
    if image_id not in doc.images:
        raise DocRefused(NO_SUCH_IMAGE.format(image=image_id, images=", ".join(doc.images) or "none"))
    return Plan([{"replaceImage": {"imageObjectId": image_id, "uri": url, "imageReplaceMethod": "CENTER_CROP",
                                   "tabId": doc.images[image_id]}}], {"replaced": image_id})


def _check_paragraph(style: str, text: str, what: str) -> None:
    if style not in STYLES:
        raise DocRefused(f"{what}: {NO_SUCH_STYLE.format(style=style, styles=', '.join(STYLES))}")
    check_text(text, what)
    if "\n" in text:
        raise DocRefused(f"{what}: {ONE_ENTRY_EACH}")
    if style in _PRESETS and text.startswith("\t"):
        raise DocRefused(f"{what}: {LEADING_TAB}")


def _check_address(url: str) -> None:
    try:
        parts = urlsplit(url)
        good = parts.scheme == "https" and parts.hostname and "@" not in parts.netloc
    except ValueError:
        good = False
    if not good or any(character.isspace() for character in url):
        raise DocRefused(OPEN_ADDRESS)


def _apart_note(group: _Group) -> str:
    """What a suggested addition says of the list items it could not hang where a direct one would (`_hung`). It says
    what the plan did and what Google was measured to do with it, not which list they end in: that depends on the
    preset asked for and on the list of whatever stands before them (issue #43, measured 2026-12-29)."""
    after = group.side == "after"
    texts = [text for _, text in (group.new[-group.apart:] if after else group.new[:group.apart])]
    named = [_quoted(text.replace(LINE_BREAK, SHOWN_BREAK)) for text in texts]
    one = len(named) == 1
    return APART.format(names=", ".join(_and_more(named[:PLACES], len(named))), side="after" if after else "before",
                        they="it" if one else "they", them="it" if one else "them", are="is" if one else "are",
                        they_get="it gets" if one else "they get")


def _groups(doc: Doc, new: list, after_text: str, before_text: str, at_end: bool, tab: str, advice: str,
            suggest: bool = False) -> tuple[list[_Group], str]:
    """The new paragraphs in groups, each with its carrier, the later one in the document first, so that none moves
    the other's positions; and in words where they go. An empty last paragraph takes the first of those added at the
    end, unless the paragraph right before it numbers one of them: then they go between the two. `suggest`: they are
    to be sent as a suggestion, which is put nowhere it would touch a pending one."""
    if [bool(after_text), bool(before_text), bool(at_end)].count(True) != 1:
        raise DocRefused(SAY_WHERE)
    if at_end:
        left, right, where = _end_of_body(doc, tab), None, "at the end of "
        where += f'tab "{left.tab_title}"' if len(doc.tabs) > 1 else "the document"
        before, styles = _gap(doc, left, after=False)[0], [style for style, _ in new]
        if not left.units and before and any(_numbers(doc, before, style) for style in styles) and not any(
                _numbers(doc, left, style) for style in styles):
            left, right = before, left
    else:
        (match,) = find(doc, after_text or before_text, tab=tab, advice=advice)
        return _beside(doc, match.paragraph, new, after=bool(after_text), suggest=suggest)
    if right or left.units:
        return _hung(doc, new, left, right, suggest), where
    _check_end(left)
    if _joins_a_suggestion(before, left, 0, suggest):
        raise DocRefused(ADDED_BESIDE_SUGGESTED)
    return [_Group(left, "into", new, spare=suggest and _leaves_for_a_list_of_its_own(left, new))], where


def _beside(doc: Doc, anchor: Paragraph, new: list, *, after: bool,
            suggest: bool = False) -> tuple[list[_Group], str]:
    """The new paragraphs in the gap after, or before, this one, and where that is."""
    words = _quoted("".join(_shown(unit) for unit in anchor.units))
    return _hung(doc, new, *_gap(doc, anchor, after=after), suggest), f"{'after' if after else 'before'} {words}"


def _check_end(paragraph: Paragraph) -> None:
    """Refuses a paragraph that new ones cannot be cut from."""
    if _end_holds_a_suggestion(paragraph):
        words = _quoted("".join(_shown(unit) for unit in paragraph.units))
        raise DocRefused(END_SUGGESTED.format(text=words))


def _one_tab(doc: Doc, tab: str) -> str:
    """The tab given, or the only one."""
    if tab:
        _check_tab(doc, tab)
    elif len(doc.tabs) > 1:
        raise DocRefused(WHICH_TAB.format(tabs=", ".join(f'"{title}" ({tab_id})' for tab_id, title in doc.tabs)))
    return tab or doc.tabs[0][0]


def _end_of_body(doc: Doc, tab: str) -> Paragraph:
    """The last paragraph of the tab's body."""
    tab = _one_tab(doc, tab)
    return [each for each in doc.paragraphs if _is_body(each) and each.tab == tab][-1]


def _gap(doc: Doc, anchor: Paragraph, *, after: bool) -> tuple[Paragraph | None, Paragraph | None]:
    """The paragraphs on either side of the gap after, or before, this one; None where there is no neighbour: at a
    start or an end, and where a table, a section break or a table of contents stands between, which has a position of
    its own."""
    beside = [each for each in doc.paragraphs if _stretch(each) == _stretch(anchor)]
    if after:
        return anchor, next((each for each in beside if each.start == anchor.end), None)
    return next((each for each in beside if each.end == anchor.start), None), anchor


def _stretch(paragraph: Paragraph) -> tuple:
    """What neighbours have in common: the tab, the segment and the cell."""
    return paragraph.tab, paragraph.segment, paragraph.place


def _is_body(paragraph: Paragraph) -> bool:
    return not paragraph.segment and not paragraph.place


def _hung(doc: Doc, new: list, left: Paragraph | None, right: Paragraph | None,
          suggest: bool = False) -> list[_Group]:
    """The new paragraphs on their carriers: the first of them on the one before the gap, the rest on the one after
    it. The cut is where most headings get a number, each from a carrier that numbers its kind; then
    where most items join a list beside them; then where all have one carrier; then the one before the gap. One whose
    line end holds a suggestion (its own text, or the paragraph's style or list) carries none, nor does one whose
    place for them joins a pending suggestion: put there directly, the one after a gap inside a suggestion; as a
    suggestion (`suggest`), either one where pending-suggestion content stands right beside that place. So a gap
    gives the same requests from whichever side it is named.

    As a suggestion, the last paragraph cut from the one before the gap ends on that one's old line end. When it
    would leave that one's list for a list of its own there, Google can make two suggestions of the two steps, and the
    one accepted first wins (measured 2026-12-26, issue #38: the same requests came back as one suggestion or as
    two). The group then gets a spare paragraph, which takes the old line end. The cut is not moved for it (it is
    the one of a direct plan, unless a pending suggestion beside the place leaves that one out, as above): hanging
    them on the one after the gap instead changed, in three review rounds, something else each time (which heading
    has a number, which list numbers it, an image beside the text).

    Where a pending suggestion beside the place leaves a carrier out, new items that a direct plan keeps in that
    carrier's list are hung on the other one, and Google is asked a list for them. The group counts them (`apart`)
    and the result says so (issue #43)."""
    styles = [style for style, _ in new]
    on_left, on_right = ({style for style in set(styles) if neighbour and _numbers(doc, neighbour, style)}
                         for neighbour in (left, right))

    def fit(at):
        before, after = styles[:at], styles[at:]
        numbered = [style for style in before if style in on_left] + [style for style in after if style in on_right]
        return len(numbered), _joining(left, before) + _joining(right, after[::-1]), at in (0, len(new)), at

    def cut(as_a_suggestion):
        on_the_left = left and not _end_holds_a_suggestion(left) and not _joins_a_suggestion(
            _gap(doc, left, after=False)[0], left, len(left.units), as_a_suggestion)
        on_the_right = right and not _end_holds_a_suggestion(right) and not _joins_a_suggestion(
            left, right, 0, as_a_suggestion)
        cuts = [at for at in range(len(new) + 1) if (at == 0 or on_the_left) and (at == len(new) or on_the_right)]
        return max(cuts, key=fit) if cuts else None

    def staying(at):
        """Which of the new items stay in their carrier's list with this cut."""
        return {*range(_joining(left, styles[:at])), *range(len(new) - _joining(right, styles[at:][::-1]), len(new))}

    at = cut(suggest)
    if at is None:
        _check_end(left or right)
        raise DocRefused(ADDED_BESIDE_SUGGESTED)
    spare = suggest and _leaves_for_a_list_of_its_own(left, new[:at])
    apart = len(staying(cut(False)) - staying(at))             # none when the plan is direct: the cuts are one
    return [group for group in (_Group(right, "before", new[at:], apart=apart),
                                _Group(left, "after", new[:at], spare=spare, apart=apart)) if group.new]


def _leaves_for_a_list_of_its_own(carrier: Paragraph | None, new: list) -> bool:
    """Whether the last of the paragraphs put after this carrier's text, or into it when it is empty, is taken out of
    its list and put in a new one: it is a bullet or a number, the carrier is in a list, and the paragraphs are not
    one run of the carrier's own kind, which stays in its list (as `_addition` decides it)."""
    styles = [style for style, _ in new]
    return bool(styles and carrier and carrier.list_id and styles[-1] in _PRESETS
                and any(style != carrier.kind for style in styles))


def _numbers(doc: Doc, neighbour: Paragraph, style: str) -> bool:
    """Whether a new heading of this style cut from the neighbour has a number like those of its kind: it is one of
    them in a list of numbers, or an item of the list, at the level, that numbers one."""
    return neighbour.numbered and style.startswith("heading ") and (style == neighbour.kind or any(
        (each.kind, each.tab, each.list_id, each.level) == (style, neighbour.tab, neighbour.list_id, neighbour.level)
        for each in doc.paragraphs))


def _is_numbered_heading(paragraph: Paragraph) -> bool:
    return paragraph.numbered and paragraph.kind.startswith("heading ")


def _joining(neighbour: Paragraph, styles: list[str]) -> int:
    """How many of these, from the first on, are items of the neighbour's kind when it is an item of a list."""
    return len(list(takewhile(lambda style: style in _PRESETS and style == neighbour.kind, styles)))


def _addition(doc: Doc, group: _Group) -> tuple[list[dict], list[str]]:
    """The requests of one group: the text, then per run of paragraphs of one style what they get, then the new
    lists, the last one first. A run of the carrier's own kind right beside it, when that is in a list, stays in that
    list, at its level, and gets only its text's look; headings that the list numbers do so further on too, and get
    their style, but for the indent, when the carrier is of another kind. New numbers
    right after a numbered heading are made of the preset its list is not of: Google puts bullets in the list of the
    paragraph before them when the preset is the same. Also the texts of the headings that get no number while others of
    their style in the tab have one."""
    carrier, segment = group.carrier, _segment(group.carrier)
    text = "\n".join(text for _, text in group.new)
    spare = "\n" if group.spare else ""
    text = {"after": "\n" + text + spare, "before": text + "\n", "into": text + spare}[group.side]
    at = carrier.end - 1 if group.side == "after" else carrier.start
    requests = [{"insertText": {"location": {"index": at, **segment}, "text": text}}] if text else []
    runs = [(style, [text for _, text in run]) for style, run in groupby(group.new, key=lambda each: each[0])]
    lists, unnumbered, start = [], [], group.start
    numbered = {each.kind for each in doc.paragraphs if each.tab == carrier.tab and _is_numbered_heading(each)}
    above = carrier if group.side == "after" else _gap(doc, carrier, after=False)[0]
    for number, (style, texts) in enumerate(runs):
        end = start + _length("\n".join(texts)) + 1
        whole = {"startIndex": start, "endIndex": end, **segment}
        model = _nearest_of_its_kind(doc, group, style)
        paragraph_style, look = _looks(model, style)
        beside = number == (len(runs) - 1 if group.side == "before" else 0)
        has_number = _numbers(doc, carrier, style)
        stays = has_number or carrier.list_id and style == carrier.kind and beside
        if stays:
            paragraph_style = {key: value for side, of_list in ((paragraph_style, False), (carrier.style, True))
                               for key, value in side.items() if (key in _INDENT) == of_list}
        elif carrier.list_id:
            requests.append({"deleteParagraphBullets": {"range": whole}})
        if not stays or style != carrier.kind:
            requests.append({"updateParagraphStyle": {"range": whole, "paragraphStyle": paragraph_style,
                                                      "fields": ",".join(PS)}})
        if not stays and style in _PRESETS:
            clause_above = above and _is_numbered_heading(above) and not above.list_nested
            preset = _OTHER_NUMBERS if style == "numbered" and clause_above else _PRESETS[style]
            lists.append({"createParagraphBullets": {"range": whole, "bulletPreset": preset}})
        if style in numbered and not has_number:
            unnumbered += texts
        if any(texts):
            requests.append({"updateTextStyle": {"range": {**whole, "endIndex": end - 1}, "textStyle": look,
                                                 "fields": ",".join(TS)}})
        start, above = end, replace(carrier, kind=style) if stays else None
    if group.spare:                             # the empty paragraph on the carrier's line end: plain, in no list
        whole = {"startIndex": start, "endIndex": start + 1, **segment}
        requests += [{"deleteParagraphBullets": {"range": whole}},
                     {"updateParagraphStyle": {"range": whole, "paragraphStyle": {"namedStyleType": "NORMAL_TEXT"},
                                               "fields": ",".join(PS)}}]
    return requests + lists[::-1], unnumbered


def _nearest_of_its_kind(doc: Doc, group: _Group, style: str) -> Paragraph | None:
    """The paragraph that a new one of this style is modelled on: the nearest of the kind that has text, in its cell or
    segment, else in the tab's body. Counted in paragraphs from the place of the addition; of two as near the carrier,
    else the one before."""
    carrier = group.carrier
    here = next(at for at, each in enumerate(doc.paragraphs) if each is carrier)
    place = here + (0.5 if group.side == "after" else -0.5)
    fitting = [at for at, each in enumerate(doc.paragraphs) if each.kind == style and each.tab == carrier.tab
               and any(not unit.mark for unit in each.units)]
    beside = [at for at in fitting if _stretch(doc.paragraphs[at]) == _stretch(carrier)]
    body = [at for at in fitting if _is_body(doc.paragraphs[at])]
    nearest = min(beside or body, key=lambda at: (abs(at - place), at != here, at), default=None)
    return None if nearest is None else doc.paragraphs[nearest]


def _looks(model: Paragraph | None, style: str) -> tuple[dict, dict]:
    """The paragraphStyle and the textStyle of a new paragraph of this style: its model's, and of the model's text the
    look most characters have, without a link and what makes one seen. A heading does not get the indent that a list
    gives its model. Without a model, the named style alone."""
    named = {"namedStyleType": "HEADING_" + style[-1] if style.startswith("heading ") else "NORMAL_TEXT"}
    if model is None:
        return named, {}
    looks = Counter(json.dumps(_look(unit), sort_keys=True) for unit in model.units if not unit.mark)
    look = json.loads(looks.most_common(1)[0][0])
    if "link" in look:
        look = {key: value for key, value in look.items() if key not in _LINK_LOOK}
    of_the_list = _INDENT if model.list_id and style not in _PRESETS else ()
    return {**named, **{key: model.style[key] for key in PS if key in model.style and key not in of_the_list}}, look


# --- Google's raw update_doc ---

def check_edits(requests: list) -> list[tuple[str, dict]]:
    """Each raw request as (kind, its object), when the batch keeps the rule for all raw requests (`raw_edits`), its
    new text has no character Google leaves out, and every request names its tab."""
    pairs = raw_edits.check("docs", requests)
    for at, (kind, edit) in enumerate(pairs, 1):
        text = edit.get(_TEXT_AT[kind]) if kind in _TEXT_AT else None
        if isinstance(text, str):
            check_text(text, f"Request {at} ({kind})")
        _check_names_its_tab(at, kind, edit)
    return pairs


def _check_names_its_tab(at: int, kind: str, edit: dict) -> None:
    """Each object there is that can hold the request's tab has to hold it, and there has to be one."""
    paths = TAB_AT.get(kind, ())
    there = [path for path in paths if not path or edit.get(path.split(".")[0]) is not None]
    if not there and kind not in _TAB_WITH_SECTION:
        there = paths[:1]
    for path in there:
        several = path == "tabsCriteria"
        name = "tabIds" if several else "tabId"
        named = _inside(edit, *(path.split(".") if path else ()), name)
        ids = named if several and isinstance(named, list) else [named]
        if not ids or not all(isinstance(each, str) and each for each in ids):
            raise DocRefused(NAME_THE_TAB.format(at=at, kind=kind, path=f"{path}.{name}" if path else name,
                                                 what=EVERY_TAB if several else FIRST_TAB))


def _inside(value, *path):
    """What stands at this path of keys and places, None when something on the way is not there."""
    for key in path:
        try:
            value = value[key]
        except (KeyError, IndexError, TypeError):
            return None
    return value


def judge(count: int) -> Judge:
    """What decides whether an answer is the receipt for `count` requests: no errors, a reply to each, and the new
    revision. Otherwise its errors' words, "" when it has none."""
    def words(answer: dict) -> str | None:
        errors, replies = (_inside(answer, "replies", 0, key) for key in ("errors", "api_replies"))
        revision = _inside(answer, "writeControl", "requiredRevisionId")
        if (errors == [] and isinstance(replies, list) and len(replies) == count
                and isinstance(revision, str) and revision):
            return None
        return " ".join(str(error) for error in errors) if isinstance(errors, list) else ""

    return words


def edits_result(pairs: list[tuple[str, dict]], answer: dict, suggested: bool = False) -> dict:
    """What update_doc gives back of a receipt: Google's reply to each request, and what they do not say. The new
    revision is left out, because positions have moved: the next batch starts from a new read."""
    replies = answer["replies"][0]["api_replies"]
    notes = []
    for at, ((kind, _), reply) in enumerate(zip(pairs, replies), 1):
        if kind == "replaceAllText":
            count = _inside(reply, kind, "occurrencesChanged")
            action = "suggested" if suggested else "changed"
            places = f"{count} place{'' if count == 1 else 's'} {action}" if count else "nothing matched"
            notes.append(f"Request {at} ({kind}): {places}.")
    if any(kind == "deleteTab" for kind, _ in pairs):
        notes.append(TAB_IS_KEPT)
    return {"replies": replies, **({"notes": notes} if notes else {})}


def matched_nothing(pairs: list[tuple[str, dict]], answer: dict) -> bool:
    """Whether every request was a replaceAllText that changed no place: then a suggested batch made no suggestion."""
    replies = answer["replies"][0]["api_replies"]
    return all(kind == "replaceAllText" and not _inside(reply, kind, "occurrencesChanged")
               for (kind, _), reply in zip(pairs, replies))
