"""A Google Doc as paragraphs of units with Google's positions, and its listing: on recorded and made answers."""
import json
import re
from pathlib import Path

import pytest

import doc_model as dm
from docs_made import (bullets, cell, checks, contents, date, element, footnote, image, made, nested, numbered,
                       numbers, paragraph, person, rich_link, section_break, tab, table, text)

FIXTURES = Path(__file__).parent / "fixtures"
RECORDED = ("docs_read_rich", "docs_read_footer_table", "docs_read_two_tabs", "docs_read_word", "docs_read_lists")
SAY = "The document goes on: call read_doc again with from_line and revision as here, and the same tabId and styles."


def load(name):
    return json.loads((FIXTURES / f"{name}.json").read_text())


def one_tab(*body, **kwargs):
    return dm.read(made(tab("t.0", "Tab 1", *body, **kwargs)))


def found(doc, words):
    """The one paragraph whose text is `words`."""
    (hit,) = [each for each in doc.paragraphs if each.text == words]
    return hit


# --- positions, against what Google recorded ---

# How each recorded element that is not text reads, written out by hand from Google's answers.
RECORDED_MARKS = {
    "richLink": lambda e: f"⟦link: {e['richLinkProperties']['title']}⟧",
    "dateElement": lambda e: f"⟦date: {e['dateElementProperties']['displayText']}⟧",
    "inlineObjectElement": lambda e: f"⟦image {e['inlineObjectId']}⟧",
    "footnoteReference": lambda e: f"⟦footnote {e['footnoteNumber']}⟧",
    "person": lambda e: f"⟦person: {e['personProperties'].get('name') or e['personProperties']['email']}⟧",
}


def recorded_paragraphs(content):
    """Every paragraph of a recorded segment, tables' cells included, in order."""
    for item in content:
        if "paragraph" in item:
            yield item
        for row in item.get("table", {}).get("tableRows", []):
            for each in row["tableCells"]:
                yield from recorded_paragraphs(each["content"])


def recorded_segments(answer):
    for each in answer["content"]["tabs"]:
        document = each["documentTab"]
        yield document["body"]["content"]
        for kind in ("headers", "footers", "footnotes"):
            for segment in document.get(kind, {}).values():
                yield segment["content"]


@pytest.mark.parametrize("name", RECORDED)
def test_every_recorded_paragraph_is_its_elements_at_their_positions(name):
    answer = load(name)
    expected = []
    for segment in recorded_segments(answer):
        for item in recorded_paragraphs(segment):
            words = ""
            for part in item["paragraph"]["elements"]:
                if "textRun" in part:
                    words += part["textRun"]["content"]
                else:
                    (kind,) = [key for key in part if key not in ("startIndex", "endIndex")]
                    words += RECORDED_MARKS[kind](part[kind])
            assert words.endswith("\n")
            expected.append((words[:-1], item.get("startIndex", 0), item["endIndex"]))
    doc = dm.read(answer)
    assert [(each.text, each.start, each.end) for each in doc.paragraphs] == expected
    assert len(expected) > 5


@pytest.mark.parametrize("name", RECORDED)
def test_every_recorded_element_starts_where_its_unit_starts(name):
    answer = load(name)
    doc = dm.read(answer)
    starts = {(each.segment, unit.start) for each in doc.paragraphs for unit in each.units}
    for document in (each["documentTab"] for each in answer["content"]["tabs"]):
        for sid, segment in [("", document["body"])] + [
                (key, value) for kind in ("footers", "footnotes") for key, value in document.get(kind, {}).items()]:
            for item in recorded_paragraphs(segment["content"]):
                for part in item["paragraph"]["elements"]:
                    if part.get("textRun", {}).get("content") != "\n":
                        assert (sid, part.get("startIndex", 0)) in starts


@pytest.mark.parametrize("name", RECORDED)
def test_the_units_run_on_without_a_gap_to_the_line_end(name):
    doc = dm.read(load(name))
    for each in doc.paragraphs:
        at = each.start
        for unit in each.units:
            assert unit.start == at
            assert unit.end - unit.start == (len(unit.text.encode("utf-16-le")) // 2 if not unit.mark else 1)
            at = unit.end
        assert at == each.end - 1


def test_the_rich_document_as_read():
    doc = dm.read(load("docs_read_rich"))
    assert (doc.id, doc.title, doc.revision, doc.tabs) == ("1doc", "stage3-plan", "rev-2", (("t.0", "Tab 1"),))
    assert doc.images == {"kix.ef7lz2kmc0au": "t.0"}
    heading = doc.paragraphs[0]
    assert (heading.kind, heading.tab, heading.tab_title, heading.segment, heading.place) == (
        "heading 1", "t.0", "Tab 1", "", ())
    assert [(unit.text, unit.start, unit.end, unit.mark) for unit in heading.units[:3]] == [
        ("⟦link: stage3-plan⟧", 1, 2, True), ("⟦date: Dec 15, 2026⟧", 2, 3, True), ("T", 3, 4, False)]
    bold = found(doc, "A very bold word here.")
    assert [unit.style for unit in bold.units[1:3]] == [{}, {"bold": True}]
    assert bold.style == {"direction": "LEFT_TO_RIGHT", "namedStyleType": "NORMAL_TEXT"}
    one = found(doc, "one")
    assert (one.kind, one.level, one.list_id) == ("bullet", 0, "kix.rrhrp16satw9")
    assert (found(doc, "Body after.").list_id, found(doc, "Body after.").level) == ("", 0)
    c = found(doc, "c")
    assert (c.place, c.start, c.end, c.end_must_stay) == ((80, 1, 0), 90, 92, True)
    footer, note = doc.paragraphs[-2:]
    assert (footer.segment, footer.text, footer.start, footer.end) == ("kix.nc1jp4r8aedl", "Page foot {{x}}", 0, 16)
    assert footer.units[0].style == {"italic": True}
    assert (note.segment, note.text, note.start, note.end) == ("kix.j9aegib0mzq0", " ", 0, 2)
    assert not any(unit.suggested for each in doc.paragraphs for unit in each.units)
    assert not any(each.end_suggested for each in doc.paragraphs)


def test_the_rich_document_listed():
    assert dm.read(load("docs_read_rich")).lines == (
        '=== tab "Tab 1" (t.0) ===',
        "--- body ---",
        "0-1 [section break]",
        "1-9 [heading 1] ⟦link: stage3-plan⟧⟦date: Dec 15, 2026⟧Title",
        "9-32 [body] A very bold word here.",
        "32-33 [body] ",
        "33-37 [bullet] one",
        "37-41 [bullet] two",
        "41-53 [body] Body after.",
        "53-54 [body] ",
        "54-65 [body] Before it.",
        "65-77 [body] After list.",
        "77-79 [body] ⟦image kix.ef7lz2kmc0au⟧",
        "79-80 [body] ",
        "80-96 [table, 2 rows, 2 columns]",
        "83-85 [row 0, column 0; body] a",
        "86-88 [row 0, column 1; body] b",
        "90-92 [row 1, column 0; body] c",
        "93-95 [row 1, column 1; body] d",
        "96-97 [body] ",
        "97-109 [body] Last⟦footnote 1⟧ para.",
        "--- footer kix.nc1jp4r8aedl ---",
        "0-16 [body] Page foot {{x}}",
        "--- footnote 1 kix.j9aegib0mzq0 ---",
        "0-2 [body]  ",
    )


def test_the_two_tab_document_listed():
    doc = dm.read(load("docs_read_two_tabs"))
    assert doc.tabs == (("t.0", "Tab 1"), ("t.bik8xr9bwk1b", "Tab two"))
    assert doc.lines == (
        '=== tab "Tab 1" (t.0) ===',
        "--- body ---",
        "0-1 [section break]",
        "1-25 [heading 1] ⟦person: nobody@example.com⟧Snake Probe resolution",
        "25-57 [body] First paragraph with some text.",
        "57-58 [body] ",
        "58-91 [body] Second paragraph, to be revised.",
        "91-128 [body] The cap is Qsix months for everyone.",
        "128-139 [body] Last line.",
        "139-151 [table, 2 rows, 2 columns]",
        "142-143 [row 0, column 0; body] ",
        "144-145 [row 0, column 1; body] ",
        "147-148 [row 1, column 0; body] ",
        "149-150 [row 1, column 1; body] ",
        "151-152 [body] ",
        "--- footer kix.xx1eptdv3uzj ---",
        "0-1 [body] ",
        '=== tab "Tab two" (t.bik8xr9bwk1b) ===',
        "--- body ---",
        "0-1 [section break]",
        "1-2 [body] ",
    )
    assert [(each.tab, each.tab_title) for each in doc.paragraphs][-1] == ("t.bik8xr9bwk1b", "Tab two")
    assert found(doc, "Last line.").end_must_stay is True          # directly before the table


def test_no_line_of_the_word_file_is_lost():
    assert dm.read(load("docs_read_word")).lines == (
        '=== tab "Tab 1" (t.0) ===',
        "--- body ---",
        "0-1 [section break]",
        "1-43 [heading 1] nobody@example.com⟦image i.0⟧Snake Probe resolution",
        "43-75 [body] First paragraph with some text.",
        "75-76 [body] ",
        "76-109 [body] Second paragraph, to be revised.",
        "109-146 [body] The cap is Qsix months for everyone.",
        "146-158 [body] Final line.",
        "158-159 [body] ",
        "159-172 [body] Before break",
        "172-173 [section break]",
        "173-174 [body] ",
    )


def test_the_lists_and_merged_cells_listed():
    doc = dm.read(load("docs_read_lists"))
    assert doc.lines[3:] == (
        "1-7 [heading 1] Title",
        "7-12 [numbered] zero",
        "12-18 [numbered] alpha",
        "18-19 [numbered] ",
        "19-25 [numbered, level 2] bravo",
        "25-26 [body] ",
        "26-34 [body] charlie",
        "34-37 [bullet] x1",
        "37-40 [bullet] x2",
        "40-41 [body] ",
        "41-47 [body] delta",
        "47-48 [body] ",
        "48-53 [checklist] echo",
        "53-54 [body] ",
        "54-78 [table, 3 rows, 2 columns]",
        "57-59 [row 0, column 0; body] a",
        "60-62 [row 0, column 1; body] b",
        "64-66 [row 1, column 0, spans 2 rows and 1 column; body] c",
        "66-68 [row 1, column 0, spans 2 rows and 1 column; body] e",
        "69-71 [row 1, column 1; body] d",
        "73-74 [row 2, column 0; body] ",
        "75-77 [row 2, column 1; body] f",
        "78-79 [body] ",
        "79-90 [body] Last para.",
    )
    items = [(each.text, each.kind, each.level, each.list_id) for each in doc.paragraphs if each.list_id]
    assert items == [
        ("zero", "numbered", 0, "kix.1t2p06vqzw79"), ("alpha", "numbered", 0, "kix.1t2p06vqzw79"),
        ("", "numbered", 0, "kix.1t2p06vqzw79"), ("bravo", "numbered", 1, "kix.1t2p06vqzw79"),
        ("x1", "bullet", 0, "kix.xlb89rw7v4ih"), ("x2", "bullet", 0, "kix.xlb89rw7v4ih"),
        ("echo", "checklist", 0, "kix.kkjpx9ckzmk4")]
    assert [(each.text, each.place, each.end_must_stay) for each in doc.paragraphs if each.place[1:] == (1, 0)] == [
        ("c", (54, 1, 0), False), ("e", (54, 1, 0), True)]


def every_position(content):
    """(start, end) of every structural element, row, cell and paragraph element of a segment, in order."""
    for item in content:
        yield item.get("startIndex", 0), item["endIndex"]
        for part in item.get("paragraph", {}).get("elements", []):
            yield part.get("startIndex", 0), part["endIndex"]
        for row in item.get("table", {}).get("tableRows", []):
            yield row.get("startIndex", 0), row["endIndex"]
            for each in row["tableCells"]:
                yield each.get("startIndex", 0), each["endIndex"]
                yield from every_position(each["content"])


def test_the_builder_counts_positions_as_google_did():
    recorded = load("docs_read_footer_table")
    rebuilt = made(tab(
        "t.0", "Tab 1",
        paragraph("Title", style="HEADING_1"), paragraph("A ", text("very bold", bold=True), " word here."), "",
        paragraph("one", list_id="kix.rrhrp16satw9"), paragraph("two", list_id="kix.rrhrp16satw9"), "Body after.",
        "", "Before it.", "After list.", paragraph(image("kix.ef7lz2kmc0au")), "",
        table([paragraph(text("a", bold=True)), paragraph(text("b", bold=True))], ["c", "d"]), "",
        paragraph("Last", footnote("kix.j9aegib0mzq0", 1), " para."),
        footers={"kix.nc1jp4r8aedl": [paragraph(text("Page", italic=True), " foot {{x}}")]},
        footnotes={"kix.j9aegib0mzq0": [paragraph(text(" ", fontSize={"magnitude": 10, "unit": "PT"}))]},
        lists={"kix.rrhrp16satw9": bullets("-")}))
    for answer in (recorded, rebuilt):
        assert len([1 for _ in recorded_segments(answer)]) == 3
    for got, expected in zip(recorded_segments(rebuilt), recorded_segments(recorded)):
        assert list(every_position(got)) == list(every_position(expected))
    assert dm.read(rebuilt).lines == dm.read(recorded).lines


def test_a_made_answer_is_numbered_again_after_a_change():
    answer = made(tab("t.0", "Tab 1", paragraph("ab", element("equation", length=3)), table(["c"]), "d"))
    answer["content"]["tabs"][0]["documentTab"]["body"]["content"][1]["paragraph"]["elements"][0]["textRun"][
        "content"] = "👍ab"
    assert dm.read(numbered(answer)).lines[2:] == (
        "0-1 [section break]", "1-9 [body] 👍ab⟦equation⟧", "9-15 [table, 1 row, 1 column]",
        "12-14 [row 0, column 0; body] c", "15-17 [body] d")


def recorded_elements(content):
    """(start, end) of every structural element of a segment, those inside tables included."""
    for item in content:
        yield item.get("startIndex", 0), item["endIndex"]
        for row in item.get("table", {}).get("tableRows", []):
            for each in row["tableCells"]:
                yield from recorded_elements(each["content"])


def made_with_everything():
    """A made document with a nested table, merged cells, a table of contents, a second section, lists, a header,
    footers, footnotes and child tabs."""
    inner = table(["x", "y"], ["z", "w"])
    return made(
        tab("t.0", "Main",
            contents(paragraph("Intro", style="HEADING_1")),
            paragraph("Intro", style="HEADING_1"),
            paragraph("Point", list_id="l.b"),
            table([cell("outer", inner, ""), cell("b", rows=2)], ["c", ""]),
            paragraph("Before the break", footnote("fn.1", 1)),
            section_break(),
            paragraph("Last"),
            headers={"h.1": ["Head"]}, footers={"f.1": ["Foot", "Foot two"]},
            footnotes={"fn.1": [" Note"]}, lists={"l.b": bullets()},
            children=[tab("t.1", "Child", "In the child", children=[tab("t.2", "Grandchild", "Deep")])]),
        tab("t.3", "Second", "Other"))


@pytest.mark.parametrize("answer", [*(load(name) for name in RECORDED), made_with_everything()],
                         ids=[*RECORDED, "made"])
def test_nothing_that_occupies_a_position_is_without_a_line(answer):
    lines = dm.read(answer).lines
    listed = set()
    segment = None
    tiled = {}
    for line in lines:
        if line.startswith("==="):
            tab_line = line
        if line.startswith(("---", "===")):
            segment = (tab_line, line)
            continue
        if line.startswith("[image "):
            continue
        start, end, label = re.match(r"(\d+)-(\d+) \[([^\]]*)\]", line).groups()
        listed.add((segment, int(start), int(end)))
        if not label.startswith("row "):        # the segment's own lines tile it from 0
            assert tiled.get(segment, 0) == int(start)
            tiled[segment] = int(end)
    for content in recorded_segments(answer):
        for start, end in recorded_elements(content):
            assert any((start, end) == (s, e) for _, s, e in listed), (start, end)


# --- what is not text ---

def test_each_mark():
    doc = one_tab(
        paragraph("a", person("Jo"), person(email="ann@example.com"), rich_link("Plan"), date("Dec 15, 2026"),
                  image("kix.i1"), footnote("fn.1", 1), element("pageBreak"), element("columnBreak"),
                  element("horizontalRule"), element("equation"), element("autoText", type="PAGE_NUMBER"),
                  element("dropdown"), "\x0bz"),
        footnotes={"fn.1": [" n"]})
    first = doc.paragraphs[0]
    assert [(unit.text, unit.start, unit.end, unit.mark) for unit in first.units] == [
        ("a", 1, 2, False), ("⟦person: Jo⟧", 2, 3, True), ("⟦person: ann@example.com⟧", 3, 4, True),
        ("⟦link: Plan⟧", 4, 5, True), ("⟦date: Dec 15, 2026⟧", 5, 6, True), ("⟦image kix.i1⟧", 6, 7, True),
        ("⟦footnote 1⟧", 7, 8, True), ("⟦page break⟧", 8, 9, True), ("⟦column break⟧", 9, 10, True),
        ("⟦horizontal line⟧", 10, 11, True), ("⟦equation⟧", 11, 12, True), ("⟦page number⟧", 12, 13, True),
        ("⟦dropdown⟧", 13, 14, True), ("\x0b", 14, 15, False), ("z", 15, 16, False)]
    assert (first.start, first.end) == (1, 17)
    assert doc.lines[3] == ("1-17 [body] a⟦person: Jo⟧⟦person: ann@example.com⟧⟦link: Plan⟧⟦date: Dec 15, 2026⟧"
                            "⟦image kix.i1⟧⟦footnote 1⟧⟦page break⟧⟦column break⟧⟦horizontal line⟧⟦equation⟧"
                            "⟦page number⟧⟦dropdown⟧⟦line break⟧z")
    assert doc.lines[-2:] == ("--- footnote 1 fn.1 ---", "0-3 [body]  n")
    assert first.text.endswith("⟦dropdown⟧\x0bz")


def test_a_mark_keeps_the_positions_google_gives_it():
    doc = one_tab(paragraph("a", element("equation", length=3), "b"))
    assert [(unit.text, unit.start, unit.end) for unit in doc.paragraphs[0].units] == [
        ("a", 1, 2), ("⟦equation⟧", 2, 5), ("b", 5, 6)]


def test_the_character_google_puts_for_a_thing_that_is_not_text_is_a_mark():
    """U+E907 in a text run; another private-use character is a character of the text."""
    doc = one_tab(paragraph("a\ue907b\uf0a3", text("\ue907", bold=True)))
    units = doc.paragraphs[0].units
    assert [(unit.text, unit.start, unit.end, unit.mark, unit.style) for unit in units] == [
        ("a", 1, 2, False, {}), ("⟦object⟧", 2, 3, True, {}), ("b", 3, 4, False, {}), ("\uf0a3", 4, 5, False, {}),
        ("⟦object⟧", 5, 6, True, {"bold": True})]
    assert doc.lines[3] == "1-7 [body] a⟦object⟧b\uf0a3⟦object⟧"


def test_a_character_outside_the_basic_plane_is_one_unit_of_two_positions():
    doc = one_tab("👍🏽 word", "after")
    thumb = doc.paragraphs[0]
    assert [(unit.text, unit.start, unit.end) for unit in thumb.units[:4]] == [
        ("👍", 1, 3), ("🏽", 3, 5), (" ", 5, 6), ("w", 6, 7)]
    assert (thumb.start, thumb.end, thumb.text) == (1, 11, "👍🏽 word")
    assert (doc.paragraphs[1].start, doc.lines[4]) == (11, "11-17 [body] after")


def test_positioned_and_inline_images():
    doc = dm.read(made(tab("t.0", "One", paragraph("Beside", positioned=("p.1",)), paragraph(image("kix.i1"))),
                       tab("t.1", "Two", paragraph(image("kix.i2")))))
    assert doc.images == {"p.1": "t.0", "kix.i1": "t.0", "kix.i2": "t.1"}
    assert [(each.text, each.image_beside) for each in doc.paragraphs] == [
        ("Beside", True), ("⟦image kix.i1⟧", False), ("⟦image kix.i2⟧", False)]
    assert doc.lines[3:6] == ("1-8 [body] Beside", "[image p.1, placed beside the text]", "8-10 [body] ⟦image kix.i1⟧")


# --- suggestions ---

def test_suggested_text_stands_between_marks():
    doc = one_tab(paragraph("a ", text("new", inserted="s.1"), " b ", text("old", deleted="s.2"), " c",
                            text("d", style_change={"bold": True})))
    units = doc.paragraphs[0].units
    assert [(unit.text, unit.start, unit.end, unit.mark, unit.suggested) for unit in units] == [
        ("a", 1, 2, False, False), (" ", 2, 3, False, False),
        ("⟦suggested insertion⟧", 3, 3, True, True), ("n", 3, 4, False, True), ("e", 4, 5, False, True),
        ("w", 5, 6, False, True), ("⟦end of suggestion⟧", 6, 6, True, True),
        (" ", 6, 7, False, False), ("b", 7, 8, False, False), (" ", 8, 9, False, False),
        ("⟦suggested deletion⟧", 9, 9, True, True), ("o", 9, 10, False, True), ("l", 10, 11, False, True),
        ("d", 11, 12, False, True), ("⟦end of suggestion⟧", 12, 12, True, True),
        (" ", 12, 13, False, False), ("c", 13, 14, False, False), ("d", 14, 15, False, True)]
    assert doc.lines[3] == ("1-16 [body] a ⟦suggested insertion⟧new⟦end of suggestion⟧ b ⟦suggested deletion⟧old"
                            "⟦end of suggestion⟧ cd")
    assert doc.paragraphs[0].end_suggested is False


def test_a_suggested_line_end():
    doc = one_tab(paragraph("x", text("y\n", inserted="s.1")), paragraph("z", text("\n", deleted="s.2")))
    first, second = doc.paragraphs
    assert [(unit.text, unit.start, unit.end) for unit in first.units] == [
        ("x", 1, 2), ("⟦suggested insertion⟧", 2, 2), ("y", 2, 3), ("⟦end of suggestion⟧", 3, 3)]
    assert (first.end, first.end_suggested) == (4, True)
    assert [(unit.text, unit.start, unit.end) for unit in second.units] == [
        ("z", 4, 5), ("⟦suggested deletion⟧", 5, 5), ("⟦end of suggestion⟧", 5, 5)]
    assert (second.end, second.end_suggested) == (6, True)


def test_a_suggested_chip():
    doc = one_tab(paragraph("a", element("person", inserted="s.1", personProperties={"email": "jo@example.com"})))
    assert [(unit.text, unit.start, unit.end, unit.suggested) for unit in doc.paragraphs[0].units] == [
        ("a", 1, 2, False), ("⟦suggested insertion⟧", 2, 2, True), ("⟦person: jo@example.com⟧", 2, 3, True),
        ("⟦end of suggestion⟧", 3, 3, True)]


# --- kinds and lists ---

def test_a_paragraph_says_whether_its_list_numbers_the_nested_way():
    doc = one_tab(paragraph("Clause", style="HEADING_2", list_id="l.m"), paragraph("sub", list_id="l.m", level=1),
                  paragraph("first", list_id="l.n"), paragraph("dot", list_id="l.b"), paragraph("odd", list_id="l.o"),
                  "Text", lists={"l.m": nested(), "l.n": numbers(), "l.b": bullets(),
                                 "l.o": {"listProperties": {"nestingLevels": [{"glyphFormat": "%0."}]}}})
    assert [(each.text, each.list_nested) for each in doc.paragraphs] == [
        ("Clause", True), ("sub", True), ("first", False), ("dot", False), ("odd", False), ("Text", False)]


def test_kinds():
    doc = one_tab(
        paragraph("T", style="TITLE"), paragraph("S", style="SUBTITLE"),
        *(paragraph(f"H{n}", style=f"HEADING_{n}") for n in range(1, 7)),
        paragraph("dot", list_id="l.b"), paragraph("dot two", list_id="l.b", level=1),
        paragraph("first", list_id="l.n"), paragraph("a", list_id="l.n", level=1),
        paragraph("i", list_id="l.n", level=2), paragraph("task", list_id="l.c"),
        paragraph("heading item", style="HEADING_2", list_id="l.n", level=1),
        paragraph("clause", style="HEADING_1", list_id="l.n"), paragraph("dotted", style="HEADING_3", list_id="l.b"),
        paragraph("zero", list_id="l.z"), paragraph("upper", list_id="l.u"),
        lists={"l.b": bullets(), "l.n": numbers(), "l.c": checks(),
               "l.z": {"listProperties": {"nestingLevels": [{"glyphType": "ZERO_DECIMAL"}]}},
               "l.u": {"listProperties": {"nestingLevels": [{"glyphType": "UPPER_ROMAN"}]}}})
    assert [(each.text, each.kind, each.level, each.list_id) for each in doc.paragraphs] == [
        ("T", "title", 0, ""), ("S", "subtitle", 0, ""),
        *((f"H{n}", f"heading {n}", 0, "") for n in range(1, 7)),
        ("dot", "bullet", 0, "l.b"), ("dot two", "bullet", 1, "l.b"),
        ("first", "numbered", 0, "l.n"), ("a", "numbered", 1, "l.n"), ("i", "numbered", 2, "l.n"),
        ("task", "checklist", 0, "l.c"), ("heading item", "heading 2", 1, "l.n"),
        ("clause", "heading 1", 0, "l.n"), ("dotted", "heading 3", 0, "l.b"),
        ("zero", "numbered", 0, "l.z"), ("upper", "numbered", 0, "l.u")]
    assert [each.text for each in doc.paragraphs if each.numbered] == [
        "first", "a", "i", "heading item", "clause", "zero", "upper"]
    listed = [line.split("] ")[0].split(" [")[1] for line in doc.lines[3:]]
    assert listed == ["title", "subtitle", *(f"heading {n}" for n in range(1, 7)), "bullet", "bullet, level 2",
                      "numbered", "numbered, level 2", "numbered, level 3", "checklist",
                      "heading 2, numbered, level 2", "heading 1, numbered", "heading 3, bullet", "numbered", "numbered"]


# --- tables, tabs, sections ---

def test_a_nested_table():
    doc = one_tab(table([cell("outer", table(["x", "y"], ["z", "w"]), ""), "b"]), "after")
    assert doc.lines[3:] == (
        "1-31 [table, 1 row, 2 columns]",
        "4-10 [row 0, column 0; body] outer",
        "10-26 [row 0, column 0; table, 2 rows, 2 columns]",
        "13-15 [row 0, column 0; row 0, column 0; body] x",
        "16-18 [row 0, column 0; row 0, column 1; body] y",
        "20-22 [row 0, column 0; row 1, column 0; body] z",
        "23-25 [row 0, column 0; row 1, column 1; body] w",
        "26-27 [row 0, column 0; body] ",
        "28-30 [row 0, column 1; body] b",
        "31-37 [body] after",
    )
    assert [(each.text, each.place) for each in doc.paragraphs] == [
        ("outer", (1, 0, 0)), ("x", (1, 0, 0, 10, 0, 0)), ("y", (1, 0, 0, 10, 0, 1)), ("z", (1, 0, 0, 10, 1, 0)),
        ("w", (1, 0, 0, 10, 1, 1)), ("", (1, 0, 0)), ("b", (1, 0, 1)), ("after", ())]


def test_merged_cells():
    doc = one_tab(table([cell("wide", columns=2), cell("")], [cell("tall", rows=2), "d"], [cell(""), "f"]), "")
    assert [line for line in doc.lines if "spans" in line] == [
        "4-9 [row 0, column 0, spans 1 row and 2 columns; body] wide",
        "13-18 [row 1, column 0, spans 2 rows and 1 column; body] tall"]
    assert len([each for each in doc.paragraphs if each.place]) == 6       # the cells merged away are listed too


def test_child_tabs_follow_their_parent():
    doc = dm.read(made_with_everything())
    assert doc.tabs == (("t.0", "Main"), ("t.1", "Child"), ("t.2", "Grandchild"), ("t.3", "Second"))
    assert [line for line in doc.lines if line.startswith("===")] == [
        '=== tab "Main" (t.0) ===', '=== tab "Child" (t.1) ===', '=== tab "Grandchild" (t.2) ===',
        '=== tab "Second" (t.3) ===']
    assert [(each.text, each.tab, each.tab_title) for each in doc.paragraphs][-3:] == [
        ("In the child", "t.1", "Child"), ("Deep", "t.2", "Grandchild"), ("Other", "t.3", "Second")]


def test_document_order_and_the_table_of_contents():
    doc = dm.read(made_with_everything())
    main = [line for line in doc.lines[:doc.lines.index('=== tab "Child" (t.1) ===')]]
    assert main[:5] == ['=== tab "Main" (t.0) ===', "--- body ---", "0-1 [section break]",
                        "1-9 [table of contents]", "9-15 [heading 1] Intro"]
    assert [line for line in main if line.startswith("---")] == [
        "--- body ---", "--- header h.1 ---", "--- footer f.1 ---", "--- footnote 1 fn.1 ---"]
    assert "0-5 [body] Foot" in main and "5-14 [body] Foot two" in main
    assert [each.text for each in doc.paragraphs].count("Intro") == 1      # the contents' copy is not a paragraph
    assert [each.segment for each in doc.paragraphs if each.tab == "t.0"][-4:] == ["h.1", "f.1", "f.1", "fn.1"]


def test_footnotes_come_in_the_order_the_body_refers_to_them():
    doc = one_tab(paragraph("a", footnote("fn.z", 1)), table([paragraph("b", footnote("fn.a", 2))]), "c",
                  footnotes={"fn.a": [" second"], "fn.z": [" first"]})
    assert doc.lines[-4:] == ("--- footnote 1 fn.z ---", "0-7 [body]  first",
                              "--- footnote 2 fn.a ---", "0-8 [body]  second")
    assert [each.segment for each in doc.paragraphs][-2:] == ["fn.z", "fn.a"]


def test_the_line_ends_that_must_stay():
    doc = one_tab(
        "plain", "before the contents", contents(paragraph("x")), "before a table",
        table([cell("first in cell", "last in cell")]), "before a section break", section_break(), "last of body",
        footers={"f.1": ["foot one", "last of footer"]})
    stays = {each.text: each.end_must_stay for each in doc.paragraphs}
    assert stays == {"plain": False, "before the contents": True, "before a table": True, "first in cell": False,
                     "last in cell": True, "before a section break": True, "last of body": True,
                     "foot one": False, "last of footer": True}


# --- styles ---

def test_styles_add_the_named_styles_and_each_paragraphs_own_looks():
    doc = one_tab(paragraph("plain ", text("bold words that go on and on past thirty", bold=True, italic=False),
                            alignment="CENTER", direction="LEFT_TO_RIGHT"),
                  paragraph("Head", style="HEADING_1"), "nothing set")
    assert doc.styled_lines == (
        '=== tab "Tab 1" (t.0) ===',
        'style "body": {"fontSize": {"magnitude": 11, "unit": "PT"}, "spaceBelow": {"unit": "PT"}}',
        'style "heading 1": {"fontSize": {"magnitude": 20, "unit": "PT"}, "spaceBelow": {"unit": "PT"}}',
        "--- body ---",
        "0-1 [section break]",
        "1-48 [body] plain bold words that go on and on past thirty",
        '    looks: paragraph {"alignment": "CENTER"}; "bold words that go on and on p"'
        ' {"bold": true, "italic": false}',
        "48-53 [heading 1] Head",
        "53-65 [body] nothing set",
    )


def test_the_recorded_looks():
    lines = dm.read(load("docs_read_rich")).styled_lines
    assert lines[1].startswith('style "body": {"weightedFontFamily": {"fontFamily": "Arial", "weight": 400}, '
                               '"fontSize": {"magnitude": 11, "unit": "PT"}, "bold": false, ')
    assert lines[2].startswith('style "heading 1": ')
    assert lines[lines.index("9-32 [body] A very bold word here.") + 1] == '    looks: "very bold" {"bold": true}'
    assert lines[lines.index("0-16 [body] Page foot {{x}}") + 1] == '    looks: "Page" {"italic": true}'
    assert lines[lines.index("33-37 [bullet] one") + 1] == (
        '    looks: paragraph {"indentStart": {"magnitude": 36, "unit": "PT"}, '
        '"indentFirstLine": {"magnitude": 18, "unit": "PT"}}')


# --- the listing ---

def test_the_listing_is_the_lines_with_title_and_revision():
    doc = dm.read(load("docs_read_rich"))
    assert dm.listing(doc) == {"title": "stage3-plan", "text": "\n".join(doc.lines), "revision": "rev-2"}
    assert dm.listing(doc, styles=True)["text"] == "\n".join(doc.styled_lines)


def test_the_listing_of_one_tab():
    doc = dm.read(made_with_everything())
    child = dm.listing(doc, tab="t.1")["text"].split("\n")
    assert child == ['=== tab "Child" (t.1) ===', "--- body ---", "0-1 [section break]", "1-14 [body] In the child"]
    assert dm.listing(doc, tab="t.3", styles=True)["text"].split("\n")[0:2] == [
        '=== tab "Second" (t.3) ===', 'style "body": {"fontSize": {"magnitude": 11, "unit": "PT"}, '
                                      '"spaceBelow": {"unit": "PT"}}']
    with pytest.raises(dm.NoSuchTab) as refused:
        dm.listing(doc, tab="t.9")
    assert str(refused.value) == ('The document has no tab "t.9". Its tabs: "Main" (t.0), "Child" (t.1), '
                                  '"Grandchild" (t.2), "Second" (t.3).')
    assert isinstance(refused.value, ValueError)


def long_document():
    return dm.read(made(tab("t.0", "Long", *(f"Paragraph {n}: " + "words " * 16 for n in range(700))),
                        tab("t.1", "Short", "end"), revision="rev-7"))


def test_a_long_document_read_part_by_part_gives_every_line_once():
    doc = long_document()
    assert len("\n".join(doc.lines)) > 70_000
    got, at, parts = [], 0, 0
    while True:
        part = dm.listing(doc, from_line=at)
        parts += 1
        assert len(part["text"]) <= dm.LIMIT
        assert part["revision"] == "rev-7"
        got += part["text"].split("\n")
        if "more" not in part:
            break
        assert part["more"] == {"from_line": len(got), "revision": "rev-7", "say": SAY}
        # It stops only before a line that would pass the limit.
        assert len(part["text"]) + 1 + len(doc.lines[len(got)]) > dm.LIMIT
        at = part["more"]["from_line"]
    assert tuple(got) == doc.lines
    assert parts == 4


def test_a_part_of_one_tab_counts_its_lines_from_the_tab():
    doc = long_document()
    first = dm.listing(doc, tab="t.0", styles=True)
    lines = first["text"].split("\n")
    assert lines[0] == '=== tab "Long" (t.0) ===' and first["more"]["from_line"] == len(lines)
    rest = dm.listing(doc, tab="t.0", styles=True, from_line=len(lines))
    assert rest["text"].split("\n")[0] == doc.styled_lines[len(lines)]
    assert all('"Short"' not in dm.listing(doc, tab="t.0", from_line=at)["text"] for at in (0, 300, 690))


def test_the_first_line_of_a_part_always_goes_in():
    doc = one_tab("x" * 30_000, "after")
    first = dm.listing(doc)
    assert first["text"] == "\n".join(doc.lines[:3]) and first["more"]["from_line"] == 3
    second = dm.listing(doc, from_line=3)
    assert second["text"] == doc.lines[3] and len(second["text"]) > dm.LIMIT
    assert dm.listing(doc, from_line=4) == {"title": "Made", "text": doc.lines[4], "revision": "rev-1"}


@pytest.mark.parametrize("over", [0, 1])
def test_a_part_may_be_as_long_as_the_limit_and_no_longer(over):
    before = len("\n".join(one_tab("", "after").lines[:3])) + 1
    label = "1-23900 [body] "
    doc = one_tab("x" * (dm.LIMIT - before - len(label) + over), "after")
    assert len("\n".join(doc.lines[:4])) == dm.LIMIT + over
    part = dm.listing(doc)
    assert part["more"]["from_line"] == (3 if over else 4)
    assert part["text"] == "\n".join(doc.lines[:part["more"]["from_line"]])


def test_the_limit():
    assert dm.LIMIT == 24_000


@pytest.mark.parametrize("key", ["suggestedParagraphStyleChanges", "suggestedBulletChanges"])
def test_a_suggested_paragraph_style_or_list_is_said_apart_from_the_line_end(key):
    changed, unchanged = paragraph("Whole line."), paragraph("Next.")
    changed["paragraph"][key] = {"s.9": {}}
    unchanged["paragraph"][key] = {}
    doc = one_tab(changed, unchanged)
    assert [(p.end_suggested, p.style_suggested) for p in doc.paragraphs] == [(False, True), (False, False)]
    assert doc.lines == one_tab("Whole line.", "Next.").lines
