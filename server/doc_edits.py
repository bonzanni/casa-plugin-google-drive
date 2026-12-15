"""Changes to a Google Doc, planned from its text: pure functions, from a `doc_model.Doc` to Google's requests.

The text is the address (design section 4). A passage is found in the text as `read_doc` lists it, and has to be there
once; only the words that differ are touched, so chips, comments and formatting around them survive; new words get
their look set outright, because Google gives inserted text the look of whatever stands before it. All positions come
from one read, so the requests go from the end of each segment to its start and none moves another's. Whatever does
not fit is refused in words, and then there is no plan at all."""
import re
import unicodedata
from dataclasses import dataclass, replace
from itertools import pairwise

from doc_model import (DELETED, END_OF_SUGGESTION, INSERTED, LIMIT, LINE_BREAK, TS, Doc, NoSuchTab, Paragraph, Unit,
                       title_of)

MOST = 50           # replacements in one call
QUOTED = 80         # characters of a text that a message or a note quotes
AROUND = 40         # characters shown on either side of a place
PLACES = 10         # places, or paragraphs, that a message or a note names
SHOWN_BREAK = "⟦line break⟧"
REMOVED = "(paragraph removed)"
EMPTIED = "(paragraph emptied; the image beside it stays)"

NOTHING = " Nothing was changed."
HOW_MANY = f"Give 1 to {MOST} replacements."
NO_OLD_TEXT = "old_text is empty."
ONE_PARAGRAPH = "old_text must be within one paragraph."
NOT_FOUND = ("{text} is not in the document as read_doc lists it. Text copied from read_file_content can carry Markdown"
             " signs.")
SEVERAL = "{text} occurs {count} times:\n{places}\n{advice}"
_NO_MORE = "; where there are no more words, use update_doc with the position read_doc gives."
MORE_WORDS = "Give more of the words around it" + _NO_MORE
MORE_WORDS_OR_ALL = "Give more of the words around it, or all: true to change every one" + _NO_MORE
PLACES_OVERLAP = "{text}: its places overlap; give more of the words around it."
OVERLAP = "{text} overlaps with replacement {other}."
OWN_SIGN = ("This passage has the sign ⟦ in its own text, which read_doc uses for things that are not text. Change it"
            " with update_doc.")
MARKS_DIFFER = ("The marks in ⟦ ⟧ stand for things that are not text. new_text must hold the same ones in the same"
                " order: {marks}.")
SUGGESTED = "{text}: it is in a suggestion somebody still has to accept or reject."
SAME = "old_text and new_text: they are the same."
LEFT_OUT = "{what}: Google leaves out this character without a word: U+{code:04X}. Use an ordinary one."
MIXED = "The words replaced did not all look the same; the new text has the look of the first one."

# What counts as the same when looking: curly and straight quotes, fixed and ordinary spaces. One character for one.
_ALIKE = str.maketrans({"’": "'", "‘": "'", "“": '"', "”": '"', "„": '"', "\u00a0": " ", "\u202f": " "})
_WORD = re.compile(r"\w")
# Straight quote -> the curly ones it can stand for, and the opening and closing one it becomes.
_CURLY = {"'": "’‘", '"': "“”„"}
_AS_CURLY = {"'": "‘’", '"': "“”"}
_JOINER = "\u200d"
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


@dataclass(frozen=True)
class _Edit:
    """One change within one paragraph: the units `first` up to `last` make way for `text`."""
    paragraph: Paragraph
    passage: int        # the first unit of the passage it belongs to
    first: int
    last: int
    text: str
    look: dict          # the textStyle of `text`
    line_end: bool      # the paragraph's line end goes too
    mixed: bool         # the words replaced had more than one look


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
    whole characters. It has to be there once, unless `every`; then its places may not overlap. `advice`: what the
    refusal of a text with several places says to do."""
    if tab:
        _check_tab(doc, tab)
    wanted, matches = text.translate(_ALIKE), []
    for paragraph in doc.paragraphs:
        if not tab or paragraph.tab == tab:
            matches += _matches(paragraph, wanted)
    if not matches:
        raise DocRefused(NOT_FOUND.format(text=_quoted(text)))
    if not every and len(matches) > 1:
        places = _and_more([_place(doc, match) for match in matches[:PLACES]], len(matches))
        raise DocRefused(SEVERAL.format(text=_quoted(text), count=len(matches),
                                        places="\n".join(f"- {place}" for place in places), advice=advice))
    if any(one.paragraph is other.paragraph and other.first < one.last for one, other in pairwise(matches)):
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
    matches = []
    while start >= 0:
        end = start + len(wanted)
        if start in bounds and end in bounds:
            matches.append(Match(paragraph, bounds[start], bounds[end]))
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

def plan_replacements(doc: Doc, replacements: list[dict], *, tab: str = "") -> Plan:
    """The requests that replace passages named by their text (`old_text`, `new_text`, and `all` for every place):
    all of them, or a refusal that names the first that cannot be done. One whose places all read as asked already
    changes none, and is refused only when nothing else changes either."""
    if not 1 <= len(replacements) <= MOST:
        raise DocRefused(HOW_MANY + NOTHING)
    taken, edits, places_changed = {}, [], 0
    for number, replacement in enumerate(replacements, 1):
        try:
            per_place = _replace(doc, replacement, tab, taken, number)
        except DocRefused as refused:
            raise DocRefused(f"Replacement {number}: {refused}{NOTHING}") from None
        places_changed += sum(1 for place in per_place if place)
        edits += [edit for place in per_place for edit in place]
    if not edits:
        raise DocRefused(f"Replacement 1: {SAME}{NOTHING}")
    return Plan(_in_order(doc, edits), {"places_changed": places_changed, **_result(doc, edits)})


def _replace(doc: Doc, replacement: dict, tab: str, taken: dict, number: int) -> list[list[_Edit]]:
    """One replacement's edits, place by place. `taken`: per paragraph the passages of the replacements before it,
    each after its replacement's number; this one's are added."""
    old_text, new_text = replacement["old_text"], replacement["new_text"]
    if not old_text:
        raise DocRefused(NO_OLD_TEXT)
    if "\n" in old_text:
        raise DocRefused(ONE_PARAGRAPH)
    if old_text == new_text:
        raise DocRefused(SAME)
    matches = find(doc, old_text, tab=tab, every=replacement.get("all", False), advice=MORE_WORDS_OR_ALL)
    for match in matches:
        for other, first, last in taken.get(_key(match.paragraph), []):
            if first < match.last and match.first < last:
                raise DocRefused(OVERLAP.format(text=_quoted(old_text), other=other))
    for match in matches:
        taken.setdefault(_key(match.paragraph), []).append((number, match.first, match.last))
    return [_edits(match, old_text, new_text) for match in matches]


def _key(paragraph: Paragraph) -> tuple:
    return paragraph.tab, paragraph.segment, paragraph.start


def _edits(match: Match, old_text: str, new_text: str) -> list[_Edit]:
    """What changes in one place: at most one edit in each stretch between its marks."""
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
        edit = _edit(match, first, last, written[first - match.first:last - match.first], piece)
        if edit:
            edit = replace(edit, text=_curl(edit.text, curled, units[edit.first - 1].text if edit.first else ""))
            check_text(edit.text, "new_text")
            if _touches_a_suggestion(edit):
                raise DocRefused(SUGGESTED.format(text=_quoted(old_text)))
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
    space or an opening bracket, else the closing one. `before` is what stands before it in its paragraph."""
    curled = []
    for character in text:
        if character in quotes:
            opens = not before or before[-1].isspace() or unicodedata.category(before[-1]) == "Ps"
            curled.append(_AS_CURLY[character][0 if opens else 1])
        else:
            curled.append(character)
        before = character
    return "".join(curled)


def _edit(match: Match, first: int, last: int, written: list[str], new: str) -> _Edit | None:
    """The change that makes the units `first` up to `last`, a stretch without marks, read `new`. The words that old
    and new share at either end stay; None when that is all of them. A stretch begins and ends between whole
    characters, so its clusters are the paragraph's. An addition beside a link does not become part of it."""
    paragraph = match.paragraph
    units = paragraph.units
    old = [unit.text for unit in units[first:last]]
    old_words, new_words = _words(old), _words(new)

    def stays(old_word, new_word):
        (start, end), (new_start, new_end) = old_word, new_word
        return end - start == new_end - new_start and all(
            new[new_start + at] in (old[start + at], written[start + at]) for at in range(end - start))

    shortest, head, tail = min(len(old_words), len(new_words)), 0, 0
    while head < shortest and stays(old_words[head], new_words[head]):
        head += 1
    while tail < shortest - head and stays(old_words[-1 - tail], new_words[-1 - tail]):
        tail += 1
    gone, come = old_words[head:len(old_words) - tail], new_words[head:len(new_words) - tail]
    if not gone and not come:
        return None
    start = first + (old_words[head - 1][1] if head else 0)
    end = first + gone[-1][1] if gone else start
    if gone:
        model = next((units[first + at] for at, _ in gone if _WORD.match(old[at])), units[start])
    elif start > first:
        model = units[start - 1]
    elif start < last:
        model = units[start]
    else:
        model = _nearest_text(match, start)
    look = _look(model) if model else {}
    if not gone and "link" in look and not _inside_a_link(units, start):
        after_it = start < last and "link" not in units[start].style
        look = _look(units[start]) if after_it else {key: look[key] for key in look if key not in _LINK_LOOK}
    looks = [_look(unit) for unit in units[start:end] if not unit.text.isspace()]
    return _Edit(paragraph=paragraph, passage=match.first, first=start, last=end,
                 text=new[come[0][0]:come[-1][1]] if come else "", look=look,
                 line_end=not new and (first, last) == (0, len(units))
                 and not paragraph.end_must_stay and not paragraph.image_beside,
                 mixed=bool(come) and any(each != looks[0] for each in looks))


def _look(unit: Unit) -> dict:
    return {key: unit.style[key] for key in TS if key in unit.style}


def _inside_a_link(units, at: int) -> bool:
    """Whether the units on either side of the place before unit `at` carry one and the same link."""
    links = [unit.style.get("link") for unit in units[max(at - 1, 0):at + 1]]
    return len(links) == 2 and links[0] is not None and links[0] == links[1]


def _nearest_text(match: Match, at: int) -> Unit | None:
    """The passage's text unit nearest to the place before unit `at` that is in no suggestion, the one before it when
    two are as near; None in a passage of marks alone."""
    units = match.paragraph.units
    text = [each for each in range(match.first, match.last) if not units[each].mark and not units[each].suggested]
    nearest = min(text, key=lambda each: at - each if each < at else each - at + 1, default=None)
    return None if nearest is None else units[nearest]


def _touches_a_suggestion(edit: _Edit) -> bool:
    """Whether an edit changes something in a pending suggestion, or only adds and does it within one."""
    paragraph, units = edit.paragraph, edit.paragraph.units
    if edit.first < edit.last:
        return (any(unit.suggested for unit in units[edit.first:edit.last])
                or edit.line_end and paragraph.end_suggested)
    if not edit.first or not units[edit.first - 1].suggested:
        return False
    before = units[edit.first - 1]
    if edit.first == len(units):
        return paragraph.end_suggested
    after = units[edit.first]
    return (after.suggested and not (before.mark and before.text == END_OF_SUGGESTION)
            and not (after.mark and after.text in (INSERTED, DELETED)))


# --- the requests ---

def _in_order(doc: Doc, edits: list[_Edit]) -> list[dict]:
    """The requests of all edits, per tab and segment from the last position to the first, so that none moves
    another's. Where two act at one position, the later passage comes first: what the other one adds there then lands
    before it."""
    segments = {}
    for paragraph in doc.paragraphs:
        segments.setdefault((paragraph.tab, paragraph.segment), len(segments))
    last_first = sorted(edits, key=lambda edit: (_position(edit.paragraph, edit.first), edit.passage, edit.first),
                        reverse=True)
    last_first.sort(key=lambda edit: segments[edit.paragraph.tab, edit.paragraph.segment])
    return [request for edit in last_first for request in _requests(edit)]


def _position(paragraph: Paragraph, at: int) -> int:
    """Google's position of the place before unit `at`; after the last unit that is the line end's."""
    return paragraph.units[at].start if at < len(paragraph.units) else paragraph.end - 1


def _requests(edit: _Edit) -> list[dict]:
    """The new text before the old, then the old text away, then the look of the new set outright."""
    paragraph = edit.paragraph
    where = {"tabId": paragraph.tab, **({"segmentId": paragraph.segment} if paragraph.segment else {})}
    start = _position(paragraph, edit.first)
    end = paragraph.end if edit.line_end else _position(paragraph, edit.last)
    size = sum(2 if ord(character) > 0xFFFF else 1 for character in edit.text)
    requests = []
    if edit.text:
        requests.append({"insertText": {"location": {"index": start, **where}, "text": edit.text}})
    if end > start:
        requests.append({"deleteContentRange": {
            "range": {"startIndex": start + size, "endIndex": end + size, **where}}})
    if edit.text:
        requests.append({"updateTextStyle": {"range": {"startIndex": start, "endIndex": start + size, **where},
                                             "textStyle": edit.look, "fields": ",".join(TS)}})
    return requests


# --- what the result says ---

def _result(doc: Doc, edits: list[_Edit]) -> dict:
    """Each changed paragraph as it reads after all edits, in document order, and where words of several looks were
    replaced."""
    by_paragraph = {}
    for edit in edits:
        by_paragraph.setdefault(_key(edit.paragraph), []).append(edit)
    changed, mixed = [], []
    for paragraph in doc.paragraphs:
        own = by_paragraph.get(_key(paragraph))
        if own:
            reads = _reads(paragraph, own)
            changed.append({**({"tab": paragraph.tab_title} if len(doc.tabs) > 1 else {}), "text": reads})
            if any(edit.mixed for edit in own):
                mixed.append(_quoted(reads))
    result = {"changed": _up_to_limit(changed)}
    if mixed:
        result["note"] = f"{MIXED} In: {'; '.join(_and_more(mixed[:PLACES], len(mixed)))}"
    return result


def _reads(paragraph: Paragraph, edits: list[_Edit]) -> str:
    if any(edit.line_end for edit in edits):
        return REMOVED
    if paragraph.image_beside and any((edit.first, edit.last, edit.text) == (0, len(paragraph.units), "")
                                      for edit in edits):
        return EMPTIED
    shown = [_shown(unit) for unit in paragraph.units]
    for edit in sorted(edits, key=lambda edit: (edit.passage, edit.first), reverse=True):
        shown[edit.first:edit.last] = [edit.text.replace(LINE_BREAK, SHOWN_BREAK)]
    return "".join(shown)


def _up_to_limit(changed: list[dict]) -> list:
    """The changed paragraphs up to LIMIT characters of text (the first one however long), and how many are left."""
    size = 0
    for at, each in enumerate(changed):
        size += len(each["text"])
        if at and size > LIMIT:
            return _and_more(changed[:at], len(changed))
    return changed
