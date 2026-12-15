"""The rules that keep Google Sheets from losing data with a success receipt, and the shapes of its results
(Sheets design 2 to 4)."""
import json
import re
from pathlib import Path

import pytest

import raw_edits
import server
import sheets
from raw_edits import RawEditRefused
from sheets import LIMIT, SheetRefused

FIXTURES = Path(__file__).parent / "fixtures"
NOTHING = " Nothing was sent."
VALUES = ("Google Sheets would change this text as if it were typed (a leading zero is dropped, a leading + makes a"
          " formula): {places}. To keep the text put an apostrophe in front of it, or send a number, or for a formula"
          " start with =. Nothing was sent.")
FORMULAS = ("A formula starts with =, and these do not: {places}. Google would store them as plain values and report"
            " success. Use update_values for values; an empty text clears a cell and null leaves it as it is. Nothing"
            " was sent.")
ONE_ROW = ("The first row of this range is too long to show here. Ask for fewer columns, or for that row alone:"
           " {one_row}. A cell too long to come even by itself comes only with the whole sheet: download_file as CSV or"
           " XLSX.")
HISTORY = "What was deleted can be brought back from the spreadsheet's version history, in Sheets."


def load(name):
    return json.loads((FIXTURES / f"{name}.json").read_text())


def served(result: dict) -> str:
    """The text a read's result leaves as: behind the third-party line, characters as they are."""
    return json.dumps(server._marked(result), ensure_ascii=False)


def refused(check, values) -> str:
    with pytest.raises(SheetRefused) as raised:
        check(values)
    assert isinstance(raised.value, ValueError)
    return str(raised.value)


# ── check_values ────────────────────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("text", ["00123", "0612345678", " 0612", "0612 ", "00", "+31612345678", "+31 6 1234", " +31",
                                  "+", "+1"])
def test_text_sheets_would_change_is_refused_by_its_place(text):
    assert refused(sheets.check_values, [[text]]) == VALUES.format(places=f"Row 1, column 1 ({json.dumps(text)})")


@pytest.mark.parametrize("value", ["1/2", "2026-04-03", "=SUM(1;2)", "0", "0,5", "0.50", "001-23", "'0612",
                                   "'+31612345678", "0612a", "a+1", "12", "", " ", "１２", "0１２", 0, -5, 10.5, True,
                                   None])
def test_everything_else_passes(value):
    assert sheets.check_values([[value], ["x", value]]) is None


def test_places_count_rows_and_columns_from_1_within_the_values_given():
    values = [["a", "b"], ["x", "y", "00123"], [], ["", None, "+31"]]
    assert refused(sheets.check_values, values) == VALUES.format(
        places='Row 2, column 3 ("00123"); Row 4, column 3 ("+31")')


def test_eleven_bad_cells_name_ten_and_how_many_more():
    values = [[f"0{n}" for n in range(10, 16)], ["x"] + [f"0{n}" for n in range(16, 21)]]
    said = refused(sheets.check_values, values)
    places = [f'Row 1, column {c} ("0{n}")' for c, n in enumerate(range(10, 16), start=1)]
    places += [f'Row 2, column {c} ("0{n}")' for c, n in enumerate(range(16, 20), start=2)]
    assert said == VALUES.format(places="; ".join(places) + " and 1 more")
    assert "020" not in said


def test_ten_bad_cells_are_all_named():
    said = refused(sheets.check_values, [[f"0{n}" for n in range(10, 20)]])
    assert said.count("Row 1, column") == 10 and " more" not in said


# ── check_formulas ──────────────────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("value", ["plain", "SUM(1;2)", " =SUM(1;2)", "'=SUM(1;2)", "+1+1", " ", "5", "TRUE"])
def test_text_that_is_no_formula_is_refused_by_its_place(value):
    assert refused(sheets.check_formulas, [[value]]) == FORMULAS.format(places=f"Row 1, column 1 ({json.dumps(value)})")


def test_a_formula_an_empty_text_null_a_number_and_true_or_false_pass():
    """Only text without = would be stored as a constant where a formula was meant (design 2)."""
    assert sheets.check_formulas([["=SUM(1;2)", "", None], [], ["=A1", 5, 0, 1.5, -2, True, False]]) is None


def test_formulas_name_their_places_as_values_do():
    assert refused(sheets.check_formulas, [["=A1"], ["=A2", "plain"]]) == FORMULAS.format(
        places='Row 2, column 2 ("plain")')
    said = refused(sheets.check_formulas, [[str(n) for n in range(11)]])
    assert said.endswith('; Row 1, column 10 ("9") and 1 more. Google would store them as plain values and report'
                         " success. Use update_values for values; an empty text clears a cell and null leaves it as it"
                         " is. Nothing was sent.")


# ── shown_values ────────────────────────────────────────────────────────────────────────────────

def test_an_answer_within_the_limit_is_shown_as_it_came():
    answer = load("sheets_get_values")
    assert sheets.shown_values(answer) == answer


def test_rows_of_different_lengths_and_empty_cells_come_as_they_are():
    answer = {"range": "'T1'!A1:C4", "values": [["a"], [], ["", "b", ""], ["x", "y", "z"]]}
    assert sheets.shown_values(answer) == answer


def test_an_empty_range_gives_no_rows():
    answer = load("sheets_get_values_empty")
    assert sheets.shown_values(answer) == {"range": "'T1'!H1:H3", "values": []}


def rows_of(count: int, start: int = 1) -> list[list]:
    """Rows with characters JSON would escape, so that what is counted is characters as they are served."""
    return [[f"{n}", f"Café № {n}", "€ 12,50", ""] for n in range(start, start + count)]


def test_a_long_range_shows_the_rows_that_fit_whole_within_the_limit():
    rows = rows_of(2000)
    got = sheets.shown_values({"range": "'T1'!A1:D2000", "values": rows})
    shown = got["rows_shown"]
    assert 0 < shown < 2000 and got["rows_in_range"] == 2000
    assert got["values"] == rows[:shown]
    assert got["more"] == f"The range goes on: read 'T1'!A{1 + shown}:D2000 for the rest."
    assert len(served(got)) <= LIMIT
    with_one_more = {**got, "values": rows[:shown + 1], "rows_shown": shown + 1,
                     "more": f"The range goes on: read 'T1'!A{2 + shown}:D2000 for the rest."}
    assert len(json.dumps(with_one_more, ensure_ascii=False)) + sheets.ROOM > LIMIT


def as_served(result: dict) -> str:
    """The text a read's result leaves as, by the server's own way out."""
    return server._ok(server._marked(result))


LONE_SURROGATE_ROWS = [["\ud800"]] + [["é" * 100] for _ in range(200)]


def test_a_range_with_a_lone_surrogate_is_cut_as_it_is_served_escaped():
    """A cell UTF-8 cannot carry makes the whole result escaped, é six characters each: 20,000 é's do not fit."""
    got = sheets.shown_values({"range": "'T1'!A1:A201", "values": LONE_SURROGATE_ROWS})
    assert 0 < got["rows_shown"] < 201 and got["values"] == LONE_SURROGATE_ROWS[:got["rows_shown"]]
    assert len(as_served(got)) <= LIMIT
    one_more = {**got, "values": LONE_SURROGATE_ROWS[:got["rows_shown"] + 1]}
    assert len(as_served(one_more)) > LIMIT


def test_a_workbook_with_a_lone_surrogate_is_measured_escaped():
    content = {"properties": {"title": "\ud800"}, "sheets": [{"properties": {"title": "é" * 100}}] * 150}
    size = len(as_served(content))
    assert size > LIMIT > len(json.dumps(server._marked(content), ensure_ascii=False))
    assert sheets.shown_workbook({"content": content})["too_long"] == size


def test_room_is_left_for_exactly_the_third_party_line():
    result = {"range": "x"}
    assert len(served(result)) - len(json.dumps(result, ensure_ascii=False)) == sheets.ROOM


def read_on(rows: list[list], prefix: str, first: int, last_column: str = "D") -> list[list]:
    """Every row a reader gets by reading from where each answer says the range goes on, until it does not."""
    end, got, place = first + len(rows) - 1, [], f"{prefix}!A{first}:{last_column}{first + len(rows) - 1}"
    for _ in range(len(rows)):
        start = int(re.fullmatch(rf"{re.escape(prefix)}!A(\d+):{last_column}{end}", place)[1])
        answer = sheets.shown_values({"range": place, "values": rows[start - first:]})
        got += answer["values"]
        if "more" not in answer:
            return got
        place = re.fullmatch(r"The range goes on: read (.+) for the rest\.", answer["more"])[1]
    raise AssertionError("the range never ended")


@pytest.mark.parametrize("prefix", ["'T1'", "'Q1 ''26'", "'a!b ''c'''", "Untitled"])
def test_reading_on_and_on_gives_every_row_once(prefix):
    rows = rows_of(2000)
    assert read_on(rows, prefix, 1) == rows


def test_reading_on_from_a_range_that_starts_lower():
    rows = rows_of(1500, start=5)
    got = sheets.shown_values({"range": "'Q1 ''26'!A5:D1504", "values": rows})
    assert got["more"] == f"The range goes on: read 'Q1 ''26'!A{5 + got['rows_shown']}:D1504 for the rest."
    assert read_on(rows, "'Q1 ''26'", 5) == rows


def test_a_row_too_long_to_show_is_not_shown_and_the_text_leads_on():
    answer = {"range": "'T1'!A1:B2", "values": [["x" * LIMIT, "y"], ["z"]]}
    assert sheets.shown_values(answer) == {
        "range": "'T1'!A1:B2", "values": [],
        "more": ONE_ROW.format(one_row="'T1'!A1:B1") + " The range goes on: read 'T1'!A2:B2 for the rest."}


def test_a_last_row_too_long_to_show_names_the_ways_out_only():
    answer = {"range": "'T1'!A1:B1", "values": [["x" * LIMIT, "y"]]}
    assert sheets.shown_values(answer) == {"range": "'T1'!A1:B1", "values": [],
                                           "more": ONE_ROW.format(one_row="'T1'!A1:B1")}


def test_one_cell_too_long_in_one_column_is_no_dead_end():
    """H1 alone is over the limit: the text says where it comes whole, and following it reaches the figure in H2."""
    answer = {"range": "'L'!H1:H2", "values": [["x" * 24_000], ["42"]]}
    got = sheets.shown_values(answer)
    assert got["values"] == [] and "download_file as CSV or XLSX" in got["more"]
    next_range = re.fullmatch(r".* The range goes on: read (.+) for the rest\.", got["more"])[1]
    assert next_range == "'L'!H2:H2"
    assert sheets.shown_values({"range": next_range, "values": [["42"]]}) == {"range": "'L'!H2:H2", "values": [["42"]]}


def follow(answer: dict, cells: dict) -> dict:
    """Every range the text of a row too long names, read from `cells` (range -> rows), and what each gives."""
    named = re.findall(r"row alone: (.+?)\. A cell|read (.+) for the rest\.", answer["more"])
    return {place: sheets.shown_values({"range": place, "values": cells[place]})
            for pair in named for place in pair if place}


def test_a_cell_that_fits_by_itself_is_reached_by_following_the_text():
    """A1 fits alone (the limit to the character) but not beside the text that leads on: the text names that row
    alone, then the rest, before the export."""
    answer = {"range": "'L'!A1:A2", "values": [["x" * 23_800], ["42"]]}
    got = sheets.shown_values(answer)
    assert got["values"] == []
    assert got["more"].index("'L'!A1:A1") < got["more"].index("download_file")
    read = follow(got, {"'L'!A1:A1": [["x" * 23_800]], "'L'!A2:A2": [["42"]]})
    assert read == {"'L'!A1:A1": {"range": "'L'!A1:A1", "values": [["x" * 23_800]]},
                    "'L'!A2:A2": {"range": "'L'!A2:A2", "values": [["42"]]}}
    assert len(server._ok(server._marked(read["'L'!A1:A1"]))) == LIMIT


def test_a_long_row_after_short_ones_is_left_for_the_next_read():
    answer = {"range": "'T1'!A1:A3", "values": [["a"], ["b"], ["x" * LIMIT]]}
    assert sheets.shown_values(answer) == {
        "range": "'T1'!A1:A3", "values": [["a"], ["b"]], "rows_shown": 2, "rows_in_range": 3,
        "more": "The range goes on: read 'T1'!A3:A3 for the rest."}


# ── get_spreadsheet ─────────────────────────────────────────────────────────────────────────────

def test_the_fields_asked_for_by_default():
    assert sheets.workbook_fields(False) == ["properties.title", "properties.locale", "sheets.properties"]
    assert sheets.workbook_fields(True) == [
        "sheets.properties.sheetId", "sheets.properties.title", "sheets.data.startRow", "sheets.data.startColumn",
        "sheets.data.rowData.values.userEnteredValue", "sheets.data.rowData.values.formattedValue",
        "sheets.data.rowData.values.effectiveFormat.numberFormat"]


@pytest.mark.parametrize("name", ["sheets_get_spreadsheet_tabs", "sheets_get_spreadsheet_grid"])
def test_a_workbook_within_the_limit_is_shown_as_it_came(name):
    answer = load(name)
    got = sheets.shown_workbook(answer)
    assert got == answer["content"] and len(served(got)) <= LIMIT


def test_a_workbook_over_the_limit_gives_its_size_as_served_and_how_to_narrow():
    content = {"properties": {"title": "é" * 30_000}}
    size = len(served(content))
    assert size == len(json.dumps(content, ensure_ascii=False)) + sheets.ROOM
    assert sheets.shown_workbook({"content": content}) == {
        "too_long": size,
        "how_to_narrow": f"Nothing is shown because the answer has {size} characters and at most 24000 fit. Ask for"
                         f" smaller ranges, or name fewer fields."}


def test_a_workbook_is_measured_as_it_is_served():
    def of_size(size: int) -> dict:
        content = {"properties": {"title": ""}}
        content["properties"]["title"] = "é" * (size - len(json.dumps(content, ensure_ascii=False)))
        return content
    fits = of_size(LIMIT - sheets.ROOM)
    assert sheets.shown_workbook({"content": fits}) == fits and len(served(fits)) == LIMIT
    # One character over: the size it gives is that of the text it would have served, so it never reads as fitting.
    over = sheets.shown_workbook({"content": of_size(LIMIT - sheets.ROOM + 1)})
    assert over["too_long"] == LIMIT + 1
    assert f"has {LIMIT + 1} characters and at most {LIMIT} fit" in over["how_to_narrow"]


# ── check_edits ─────────────────────────────────────────────────────────────────────────────────

def test_formats_and_notes_pass():
    requests = [{"repeatCell": {"range": {"sheetId": 0}, "cell": {}, "fields": "userEnteredFormat.textFormat.bold"}},
                {"updateCells": {"start": {"sheetId": 0}, "rows": [], "fields": "note"}},
                {"appendCells": {"sheetId": 0, "rows": [], "fields": "note,userEnteredFormat"}},
                {"addSheet": {"properties": {"title": "Q2"}}}]
    assert sheets.check_edits(requests) == raw_edits.check("sheets", requests)


@pytest.mark.parametrize("kind", ["updateCells", "repeatCell"])
@pytest.mark.parametrize("fields", ["userEnteredValue", "user_entered_value", " userEnteredValue.stringValue",
                                    "note,userEnteredValue", "UserEnteredValue", "userEnteredFormat, userEnteredValue"])
def test_a_value_through_the_raw_tool_is_refused(kind, fields):
    with pytest.raises(SheetRefused) as raised:
        sheets.check_edits([{"addSheet": {}}, {kind: {"fields": fields}}])
    assert str(raised.value) == (
        f"Request 2 ({kind}): values and formulas go through update_values, append_values and update_formulas;"
        f" {kind} is for formats and notes here. It would empty every cell it covers and gives no value for."
        f" Nothing was sent.")


def test_a_value_appended_through_the_raw_tool_is_refused_without_the_emptying():
    with pytest.raises(SheetRefused) as raised:
        sheets.check_edits([{"appendCells": {"sheetId": 0, "rows": [], "fields": "note,user_entered_value"}}])
    assert str(raised.value) == (
        "Request 1 (appendCells): values and formulas go through update_values, append_values and update_formulas;"
        " appendCells is for formats and notes here. Nothing was sent.")


def test_the_check_on_values_is_for_the_three_kinds_only():
    requests = [{"updateSheetProperties": {"properties": {}, "fields": "userEnteredValue"}}]
    assert sheets.check_edits(requests) == raw_edits.check("sheets", requests)


@pytest.mark.parametrize("requests", [[{"repeatCell": {"fields": "*"}}], [{"insertComment": {}}], []])
def test_the_raw_rule_holds_first(requests):
    with pytest.raises(RawEditRefused) as raised:
        sheets.check_edits(requests)
    with pytest.raises(RawEditRefused) as by_the_rule:
        raw_edits.check("sheets", requests)
    assert str(raised.value) == str(by_the_rule.value)


# ── judge and receipt ───────────────────────────────────────────────────────────────────────────

RECORDED = [("update_values", "sheets_update_values"), ("update_formulas", "sheets_update_formulas"),
            ("append_values", "sheets_append_values"), ("append_values", "sheets_append_values_empty_place"),
            ("batch_clear_values", "sheets_batch_clear_values"),
            ("copy_sheet_to_another_spreadsheet", "sheets_copy_sheet"),
            ("insert_dimension", "sheets_insert_dimension"), ("update_spreadsheet", "sheets_find_replace"),
            ("update_spreadsheet", "sheets_find_replace_none"), ("update_spreadsheet", "sheets_insert_comment")]
# The fields each write's receipt holds, as paths in `content`.
FIELDS = {"update_values": [("updatedRange",), ("updatedCells",)],
          "update_formulas": [("updatedRange",), ("updatedCells",)],
          "append_values": [("updates",), ("updates", "updatedRange"), ("updates", "updatedCells")],
          "batch_clear_values": [("clearedRanges",)],
          "copy_sheet_to_another_spreadsheet": [("sheetId",), ("title",)],
          "insert_dimension": [("replies",)],
          "update_spreadsheet": [("replies",)]}


def without(answer: dict, path: tuple) -> dict:
    *outer, last = path
    place = answer["content"]
    for key in outer:
        place = place[key]
    del place[last]
    return answer


@pytest.mark.parametrize("write, name", RECORDED)
def test_each_recorded_answer_is_its_writes_receipt(write, name):
    assert sheets.judge(write)(load(name)) is None


@pytest.mark.parametrize("write, name", RECORDED)
def test_without_success_there_is_no_receipt(write, name):
    assert sheets.judge(write)(without(load(name), ("status",))) == ""
    answer = load(name)
    answer["content"]["status"] = "failure"
    assert sheets.judge(write)(answer) == ""


@pytest.mark.parametrize("write, name", RECORDED)
def test_without_one_of_its_fields_there_is_no_receipt(write, name):
    for path in FIELDS[write]:
        assert sheets.judge(write)(without(load(name), path)) == "", path


@pytest.mark.parametrize("write", FIELDS)
@pytest.mark.parametrize("answer", [{}, {"content": {}}, {"content": {"status": "success"}}, {"status": "success"},
                                    None, [], {"content": "success"}])
def test_an_empty_or_odd_answer_is_no_receipt(write, answer):
    assert sheets.judge(write)(answer) == ""


@pytest.mark.parametrize("write", FIELDS)
def test_another_writes_receipt_is_not_this_ones(write):
    for other, name in RECORDED:
        if not set(FIELDS[write]) <= set(FIELDS[other]):
            assert sheets.judge(write)(load(name)) == "", (write, name)


@pytest.mark.parametrize("path, value", [(("updatedCells",), "20"), (("updatedCells",), True),
                                         (("updatedCells",), None), (("updatedRange",), 1),
                                         (("updatedRange",), None)])
def test_fields_of_another_type_are_no_receipt(path, value):
    answer = load("sheets_update_values")
    answer["content"][path[0]] = value
    assert sheets.judge("update_values")(answer) == ""
    answer = load("sheets_append_values")
    answer["content"]["updates"][path[0]] = value
    assert sheets.judge("append_values")(answer) == ""


def test_a_count_in_floating_point_is_a_number():
    answer = load("sheets_update_values")
    answer["content"]["updatedCells"] = 20.0
    assert sheets.judge("update_values")(answer) is None


@pytest.mark.parametrize("field, value", [("sheetId", "1444982014"), ("sheetId", 1.5), ("sheetId", True),
                                          ("title", 1), ("title", None)])
def test_a_copy_needs_an_integer_id_and_a_title(field, value):
    answer = load("sheets_copy_sheet")
    answer["content"][field] = value
    assert sheets.judge("copy_sheet_to_another_spreadsheet")(answer) == ""


@pytest.mark.parametrize("value", ["'T1'!A1:A3", {}, None])
def test_cleared_ranges_are_a_list(value):
    answer = load("sheets_batch_clear_values")
    answer["content"]["clearedRanges"] = value
    assert sheets.judge("batch_clear_values")(answer) == ""


@pytest.mark.parametrize("write", ["insert_dimension", "update_spreadsheet"])
def test_a_batch_has_one_reply_per_request(write):
    one = load("sheets_insert_dimension")
    assert sheets.judge(write, count=1)(one) is None and sheets.judge(write)(one) is None
    assert sheets.judge(write, count=2)(one) == ""
    two = load("sheets_insert_dimension")
    two["content"]["replies"] = [{}, {"addSheet": {}}]
    assert sheets.judge(write, count=2)(two) is None and sheets.judge(write, count=1)(two) == ""
    two["content"]["replies"] = {"0": {}, "1": {}}
    assert sheets.judge(write, count=2)(two) == ""


def test_a_receipt_is_the_answers_content_without_its_status():
    assert sheets.receipt(load("sheets_update_values")) == {
        "spreadsheetId": "1sheet", "updatedCells": 20, "updatedColumns": 1, "updatedRange": "'T1'!A1:A20",
        "updatedRows": 20}


# ── edits_result ────────────────────────────────────────────────────────────────────────────────

def test_a_find_and_replace_says_how_many_places_changed():
    answer = load("sheets_find_replace")
    pairs = [("findReplace", {"find": "0612", "replacement": "0613", "sheetId": 2001})]
    assert sheets.edits_result(pairs, answer) == {"replies": answer["content"]["replies"],
                                                  "notes": ["Request 1 (findReplace): 4 places changed."]}


def test_a_find_and_replace_that_matched_nothing_says_so():
    answer = load("sheets_find_replace_none")
    got = sheets.edits_result([("findReplace", {"find": "zzz"})], answer)
    assert got == {"replies": [{"findReplace": {}}], "notes": ["Request 1 (findReplace): nothing matched."]}


def test_the_count_is_of_occurrences_and_one_is_one_place():
    replies = [{}, {"findReplace": {"occurrencesChanged": 1, "valuesChanged": 3}},
               {"findReplace": {"occurrencesChanged": 7, "valuesChanged": 2}}]
    answer = {"content": {"replies": replies, "status": "success"}}
    pairs = [("addSheet", {}), ("findReplace", {}), ("findReplace", {})]
    assert sheets.edits_result(pairs, answer)["notes"] == ["Request 2 (findReplace): 1 place changed.",
                                                           "Request 3 (findReplace): 7 places changed."]


def test_a_batch_without_replacing_or_deleting_has_no_notes():
    answer = load("sheets_insert_dimension")
    assert sheets.edits_result([("addSheet", {})], answer) == {"replies": [{}]}


def test_the_deletions_are_googles_six_that_ask_first():
    assert sheets.DELETIONS == ("deleteSheet", "deleteDimension", "deleteRange", "deleteDuplicates", "deleteNamedRange",
                                "deleteProtectedRange")


@pytest.mark.parametrize("kind", sheets.DELETIONS)
def test_a_deletion_says_where_it_can_be_brought_back_from(kind):
    answer = {"content": {"replies": [{}, {}], "status": "success"}}
    assert sheets.edits_result([("addSheet", {}), (kind, {})], answer) == {"replies": [{}, {}], "notes": [HISTORY]}


def test_several_deletions_and_a_replacement_give_one_note_on_history():
    replies = [{}, {"findReplace": {"occurrencesChanged": 2}}, {}]
    answer = {"content": {"replies": replies, "status": "success"}}
    pairs = [("deleteSheet", {}), ("findReplace", {}), ("deleteDimension", {})]
    assert sheets.edits_result(pairs, answer)["notes"] == ["Request 2 (findReplace): 2 places changed.", HISTORY]


# ── cell ────────────────────────────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("a1, place", [("B3", (2, 1)), ("$B$3", (2, 1)), ("$B3", (2, 1)), ("B$3", (2, 1)),
                                       ("A1", (0, 0)), ("Z1", (0, 25)), ("AA10", (9, 26)), ("AZ2", (1, 51)),
                                       ("BA2", (1, 52)), ("ZZZ1000000", (999_999, 18_277)), ("b3", (2, 1)),
                                       ("$aa$10", (9, 26)), ("zZ1", (0, 701))])
def test_a_cell_is_its_row_and_column_from_zero(a1, place):
    assert sheets.cell(a1) == place


@pytest.mark.parametrize("a1", ["B", "3", "B3:C4", "B0", "B03", "", "3B", "T1!B3", " B3", "B3 ", "$$B3", "B-3",
                                "Ｂ3", "B３", "B1３", "ｂ3", "\u212a3"])
def test_anything_but_one_cell_is_refused(a1):
    with pytest.raises(SheetRefused) as raised:
        sheets.cell(a1)
    assert str(raised.value) == (f"Name one cell, its column's letters then its row from 1, such as B3;"
                                 f" {json.dumps(a1, ensure_ascii=False)} is not one.")
