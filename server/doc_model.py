"""A Google Doc as paragraphs of units with Google's own positions, and its listing for the agent: pure functions.

Google's `read_doc` answer is far too large for a model, so the plugin reads it whole and lists it: one line per
paragraph with its positions, kind and text; tables, section breaks and a table of contents as lines of their own, so
that nothing that occupies a position goes unlisted (design section 3). Every edit is later computed from the same
units, so a unit's position is Google's exactly: UTF-16 code units per segment (the body, or one header, footer or
footnote), end excluded, an absent `startIndex` 0. A unit is one whole character, or one mark: something that is not
text, shown as `⟦...⟧`; so is U+E907 inside a text run, which Google puts there for such a thing."""
import json
from dataclasses import dataclass

LIMIT = 24_000      # characters of a listing's text in one part (design section 3)

TS = ("bold", "italic", "underline", "strikethrough", "smallCaps", "backgroundColor", "foregroundColor", "fontSize",
      "weightedFontFamily", "baselineOffset", "link")
PS = ("namedStyleType", "alignment", "lineSpacing", "spaceAbove", "spaceBelow", "indentStart", "indentEnd",
      "indentFirstLine")
# What a named style's line gives: its font, size, weight, colour and spacing.
STYLE_KEYS = ("weightedFontFamily", "fontSize", "bold", "foregroundColor", "lineSpacing", "spaceAbove", "spaceBelow")

LINE_BREAK = "\x0b"
OBJECT_SIGN, OBJECT = "\ue907", "⟦object⟧"
INSERTED = "⟦suggested insertion⟧"
DELETED = "⟦suggested deletion⟧"
END_OF_SUGGESTION = "⟦end of suggestion⟧"
MORE = ("The document goes on: call read_doc again with from_line and revision as here, and the same tabId and"
        " styles.")
NO_SUCH_TAB = 'The document has no tab "{tab}". Its tabs: {tabs}.'

# Marks in words, by Google's element name; any other element is shown by its name.
_WORDS = {"pageBreak": "page break", "columnBreak": "column break", "horizontalRule": "horizontal line",
          "equation": "equation", "autoText": "page number"}
# Ordered glyph types (the public documents.get schema: ALPHA and ROMAN are the lowercase ones).
_NUMBERED = ("DECIMAL", "ZERO_DECIMAL", "UPPER_", "LOWER_")
_NUMBERED_LOWERCASE = ("ALPHA", "ROMAN")


class NoSuchTab(ValueError):
    """A tab was named that the document does not have; the text names the tabs there are."""


@dataclass(frozen=True)
class Unit:
    """One character, or one mark."""
    text: str           # the character, or the mark such as "⟦person: Jo⟧"
    start: int
    end: int            # start == end for the two marks around a suggestion
    style: dict         # its textStyle as Google gave it
    mark: bool
    suggested: bool


@dataclass(frozen=True)
class Paragraph:
    tab: str
    tab_title: str
    segment: str        # "" for the body, else the header's, footer's or footnote's ID
    place: tuple        # () in the segment itself, else the table's start, row, column, and so on inwards
    units: tuple        # without the line end
    start: int
    end: int            # after the line end
    end_suggested: bool  # the line end's own text is in a pending suggestion
    style_suggested: bool  # the paragraph has a pending suggested paragraph style or list, which its line end holds
    kind: str           # "body" "title" "subtitle" "heading 1".."heading 6" "bullet" "numbered" "checklist"
    level: int          # list level from 0
    list_id: str        # "" outside a list
    numbered: bool      # its list gives numbers or letters at its level; a heading's kind does not say, its line does
    list_nested: bool   # its list numbers the second level 1.1., not a.
    style: dict         # its paragraphStyle
    end_must_stay: bool  # Google refuses to delete this line end: last of its segment or cell, or before a table,
                         # section break or table of contents
    image_beside: bool   # an image placed beside the text belongs to it, and could go with it

    @property
    def text(self) -> str:
        return "".join(unit.text for unit in self.units)


@dataclass(frozen=True)
class Doc:
    id: str
    title: str
    revision: str
    tabs: tuple                 # (tabId, title), child tabs after their parent
    paragraphs: tuple           # document order: per tab its body, headers, footers, footnotes
    images: dict                # image ID -> tabId, inline and positioned
    lines: tuple
    styled_lines: tuple


def read(answer: dict) -> Doc:
    """Google's `read_doc` answer as a Doc."""
    document = answer["content"]
    reader = _Reader()
    for each in document.get("tabs", []):
        reader.tab(each)
    return Doc(id=document.get("documentId", ""), title=document.get("title", ""),
               revision=document.get("revisionId", ""), tabs=tuple(reader.tabs), paragraphs=tuple(reader.paragraphs),
               images=reader.images, lines=tuple(reader.lines), styled_lines=tuple(reader.styled_lines))


def title_of(doc: Doc, tab: str) -> str:
    """The title of the tab with this ID, or NoSuchTab."""
    titles = dict(doc.tabs)
    if tab not in titles:
        named = ", ".join(f'"{title}" ({tab_id})' for tab_id, title in doc.tabs)
        raise NoSuchTab(NO_SUCH_TAB.format(tab=tab, tabs=named))
    return titles[tab]


def listing(doc: Doc, *, tab: str = "", styles: bool = False, from_line: int = 0) -> dict:
    """The document's lines from `from_line` (counted in that tab's lines, when one is named) as one text. It stops
    before the line that would take the text past LIMIT characters, and then says where to go on; the first line of
    a part always goes in, however long."""
    lines = doc.styled_lines if styles else doc.lines
    if tab:
        first = lines.index(_tab_line(tab, title_of(doc, tab)))
        last = next((at for at in range(first + 1, len(lines)) if lines[at].startswith("=== tab ")), len(lines))
        lines = lines[first:last]
    shown, size, at = [], 0, from_line
    while at < len(lines):
        grown = size + len(lines[at]) + (1 if shown else 0)
        if shown and grown > LIMIT:
            break
        shown.append(lines[at])
        size, at = grown, at + 1
    result = {"title": doc.title, "text": "\n".join(shown), "revision": doc.revision}
    if at < len(lines):
        result["more"] = {"from_line": at, "revision": doc.revision, "say": MORE}
    return result


def _tab_line(tab_id: str, title: str) -> str:
    return f'=== tab "{title}" ({tab_id}) ==='


def _kind_of_style(named: str) -> str:
    """A named style in words: NORMAL_TEXT is "body", HEADING_2 "heading 2"."""
    if named.startswith("HEADING_"):
        return "heading " + named[len("HEADING_"):]
    return {"TITLE": "title", "SUBTITLE": "subtitle"}.get(named, "body")


def _list_kind(level: dict) -> str:
    """A list item's kind by its nesting level: a symbol is a bullet, an ordered glyph a number, else a checkbox."""
    if level.get("glyphSymbol"):
        return "bullet"
    glyph = level.get("glyphType", "")
    if glyph.startswith(_NUMBERED) or glyph in _NUMBERED_LOWERCASE:
        return "numbered"
    return "checklist"


def _plural(count: int, word: str) -> str:
    return f"{count} {word}" if count == 1 else f"{count} {word}s"


def _json(value) -> str:
    return json.dumps(value, ensure_ascii=False)


def _shown(units) -> str:
    """Units as the listing shows them: a soft line break in words."""
    return "".join("⟦line break⟧" if unit.text == LINE_BREAK and not unit.mark else unit.text for unit in units)


def _mark(kind: str, inner: dict) -> str:
    if kind == "person":
        properties = inner.get("personProperties", {})
        return f"⟦person: {properties.get('name') or properties.get('email', '')}⟧"
    if kind == "richLink":
        return f"⟦link: {inner.get('richLinkProperties', {}).get('title', '')}⟧"
    if kind == "dateElement":
        return f"⟦date: {inner.get('dateElementProperties', {}).get('displayText', '')}⟧"
    if kind == "inlineObjectElement":
        return f"⟦image {inner.get('inlineObjectId', '')}⟧"
    if kind == "footnoteReference":
        return f"⟦footnote {inner.get('footnoteNumber', '')}⟧"
    return f"⟦{_WORDS.get(kind, kind)}⟧"


def own_text(mark: str) -> tuple[int, int]:
    """Where in a mark the document's own text stands: a person, a link's title, a date. The rest of a mark is this
    listing's words, or an ID; one with nothing else gives (0, 0)."""
    opening = next((words for words in ("⟦person: ", "⟦link: ", "⟦date: ") if mark.startswith(words)), "")
    return (len(opening), len(mark) - 1) if opening else (0, 0)


def _kind(element: dict) -> str:
    """A paragraph element's kind: its one key besides the positions, such as "textRun" or "person"."""
    return next((key for key in element if key not in ("startIndex", "endIndex")), "")


def _size(character: str) -> int:
    """A character's length in UTF-16 code units."""
    return 2 if ord(character) > 0xFFFF else 1


def _units(element: dict, is_last: bool) -> tuple[list, bool]:
    """The units of one paragraph element and, for the paragraph's last element, whether its line end is in a
    suggestion. A run in a suggested insertion or deletion stands between two marks of no width; its units, as
    those of a run with a suggested change of look, are `suggested`."""
    start = element.get("startIndex", 0)
    kind = _kind(element)
    inner = element.get(kind, {})
    style = inner.get("textStyle", {})
    opening = (INSERTED if inner.get("suggestedInsertionIds") else
               DELETED if inner.get("suggestedDeletionIds") else "")
    suggested = bool(opening or inner.get("suggestedTextStyleChanges"))
    units, end_suggested = [], False
    if kind == "textRun":
        content = inner.get("content", "")
        if is_last and content.endswith("\n"):
            content, end_suggested = content[:-1], suggested
        at = start
        for character in content:
            sign = character == OBJECT_SIGN
            units.append(Unit(OBJECT if sign else character, at, at + _size(character), style, sign, suggested))
            at += _size(character)
        end = at
    else:
        end = element.get("endIndex", start + 1)
        units.append(Unit(_mark(kind, inner), start, end, style, True, suggested))
    if opening:
        units = [Unit(opening, start, start, {}, True, True), *units, Unit(END_OF_SUGGESTION, end, end, {}, True, True)]
    return units, end_suggested


class _Reader:
    """Walks a document's tabs once, collecting paragraphs, images and both forms of the lines."""

    def __init__(self):
        self.tabs, self.paragraphs, self.lines, self.styled_lines = [], [], [], []
        self.images = {}

    def line(self, text: str, *, styled_only: bool = False):
        if not styled_only:
            self.lines.append(text)
        self.styled_lines.append(text)

    def tab(self, tab: dict):
        properties = tab.get("tabProperties", {})
        self.tab_id, self.tab_title = properties.get("tabId", ""), properties.get("title", "")
        self.tabs.append((self.tab_id, self.tab_title))
        document = tab.get("documentTab", {})
        self.lists = document.get("lists", {})
        for kind in ("inlineObjects", "positionedObjects"):
            for object_id in document.get(kind, {}):
                self.images[object_id] = self.tab_id
        self.line(_tab_line(self.tab_id, self.tab_title))
        in_use = self._styles_in_use(document)
        for named in document.get("namedStyles", {}).get("styles", []):
            if named.get("namedStyleType") in in_use:
                both = {**named.get("textStyle", {}), **named.get("paragraphStyle", {})}
                given = {key: both[key] for key in STYLE_KEYS if key in both}
                self.line(f'style "{_kind_of_style(named["namedStyleType"])}": {_json(given)}', styled_only=True)
        self.segment = ""
        self.line("--- body ---")
        self.content(document.get("body", {}).get("content", []), ())
        for kind in ("headers", "footers"):
            for segment_id, segment in document.get(kind, {}).items():
                self.segment = segment_id
                self.line(f"--- {kind[:-1]} {segment_id} ---")
                self.content(segment.get("content", []), ())
        numbers = self._footnote_numbers(document.get("body", {}).get("content", []))
        footnotes = document.get("footnotes", {})
        in_order = [key for key in numbers if key in footnotes] + [key for key in footnotes if key not in numbers]
        for segment_id in in_order:
            self.segment = segment_id
            self.line(f"--- footnote {numbers.get(segment_id, '?')} {segment_id} ---")
            self.content(footnotes[segment_id].get("content", []), ())
        for child in tab.get("childTabs", []):
            self.tab(child)

    @staticmethod
    def _styles_in_use(document: dict) -> set:
        used = set()

        def walk(value):
            if isinstance(value, dict):
                if "paragraphStyle" in value and "elements" in value:
                    used.add(value["paragraphStyle"].get("namedStyleType", "NORMAL_TEXT"))
                for item in value.values():
                    walk(item)
            elif isinstance(value, list):
                for item in value:
                    walk(item)

        walk({key: document.get(key) for key in ("body", "headers", "footers", "footnotes")})
        return used

    @staticmethod
    def _footnote_numbers(content: list) -> dict:
        """Footnote ID -> its number, in the order the body refers to them."""
        numbers = {}

        def walk(value):
            if isinstance(value, dict):
                if "footnoteReference" in value:
                    reference = value["footnoteReference"]
                    numbers.setdefault(reference.get("footnoteId", ""), reference.get("footnoteNumber", "?"))
                for item in value.values():
                    walk(item)
            elif isinstance(value, list):
                for item in value:
                    walk(item)

        walk(content)
        return numbers

    def content(self, content: list, place: tuple, cells: tuple = ()):
        """The structural elements of one segment or cell. `cells`: the labels of the cells it is in, outer first."""
        prefix = "".join(f"{label}; " for label in cells)
        for at, item in enumerate(content):
            start, end = item.get("startIndex", 0), item.get("endIndex", 0)
            if "paragraph" in item:
                following = content[at + 1] if at + 1 < len(content) else None
                must_stay = following is None or any(
                    key in following for key in ("table", "sectionBreak", "tableOfContents"))
                self.paragraph(item["paragraph"], start, end, place, prefix, must_stay)
            elif "table" in item:
                table = item["table"]
                self.line(f"{start}-{end} [{prefix}table, {_plural(table.get('rows', 0), 'row')},"
                          f" {_plural(table.get('columns', 0), 'column')}]")
                for row_at, row in enumerate(table.get("tableRows", [])):
                    for column_at, cell in enumerate(row.get("tableCells", [])):
                        label = f"row {row_at}, column {column_at}"
                        style = cell.get("tableCellStyle", {})
                        rows, columns = style.get("rowSpan", 1), style.get("columnSpan", 1)
                        if rows > 1 or columns > 1:
                            label += f", spans {_plural(rows, 'row')} and {_plural(columns, 'column')}"
                        self.content(cell.get("content", []), place + (start, row_at, column_at), cells + (label,))
            elif "sectionBreak" in item:
                self.line(f"{start}-{end} [{prefix}section break]")
            elif "tableOfContents" in item:
                self.line(f"{start}-{end} [{prefix}table of contents]")

    def paragraph(self, paragraph: dict, start: int, end: int, place: tuple, prefix: str, must_stay: bool):
        style = paragraph.get("paragraphStyle", {})
        kind = _kind_of_style(style.get("namedStyleType", "NORMAL_TEXT"))
        bullet = paragraph.get("bullet")
        level = bullet.get("nestingLevel", 0) if bullet else 0
        list_id = bullet.get("listId", "") if bullet else ""
        levels = self.lists.get(list_id, {}).get("listProperties", {}).get("nestingLevels", [])
        list_kind = _list_kind(levels[level] if level < len(levels) else {}) if bullet else ""
        if bullet and kind == "body":
            kind = list_kind
        elements = paragraph.get("elements", [])
        units, runs, end_suggested = [], [], False
        for at, element in enumerate(elements):
            made, end_suggested = _units(element, at == len(elements) - 1)
            units += made
            runs.append(made)
        style_suggested = bool(paragraph.get("suggestedParagraphStyleChanges")
                               or paragraph.get("suggestedBulletChanges"))
        self.paragraphs.append(Paragraph(
            tab=self.tab_id, tab_title=self.tab_title, segment=self.segment, place=place, units=tuple(units),
            start=start, end=end, end_suggested=end_suggested, style_suggested=style_suggested, kind=kind, level=level,
            list_id=list_id, numbered=list_kind == "numbered",
            list_nested=len(levels) > 1 and levels[1].get("glyphFormat") == "%0.%1.", style=style,
            end_must_stay=must_stay, image_beside=bool(paragraph.get("positionedObjectIds"))))
        in_list = f", {list_kind}" if list_kind not in ("", kind) else ""       # a heading that is a list item too
        label = kind + in_list + (f", level {level + 1}" if bullet and level else "")
        self.line(f"{start}-{end} [{prefix}{label}] {_shown(units)}")
        looks = []
        own = {key: style[key] for key in PS[1:] if key in style}
        if own:
            looks.append(f"paragraph {_json(own)}")
        for element, made in zip(elements, runs):
            text_style = element.get(_kind(element), {}).get("textStyle", {})
            given = {key: text_style[key] for key in TS if key in text_style}
            shown = _shown(unit for unit in made if unit.text not in (INSERTED, DELETED, END_OF_SUGGESTION))
            if given and shown:
                looks.append(f"{_json(shown[:30])} {_json(given)}")
        if looks:
            self.line("    looks: " + "; ".join(looks), styled_only=True)
        for object_id in paragraph.get("positionedObjectIds", []):
            self.line(f"[image {object_id}, placed beside the text]")
