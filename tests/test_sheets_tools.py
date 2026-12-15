"""Google Sheets' nine tools, under Google's names (Sheets design 2 to 4): two reads and seven writes, none behind a tap.

Google's Sheets server is `fakes["sheets"]`; Drive is `Drive` (tests/test_server_writes.py), which answers the details
and the permissions read after a write by file ID, behind the real sign-in (`served`). What is checked is where a call
leaves the plugin: the calls each of Google's servers received, with their arguments and their answer to Google's
prompt, and the text the agent gets. The recorded answers are Google's own (tests/fixtures/sheets_*.json); the
arguments are the tests' own, since the recorded ones hold values the plugin refuses.
"""
import copy
import inspect
import json

import anyio
import pytest
from mcp import Client
from casa_google_signin import ConfirmationRequired, GoogleToolError, GoogleUnavailable

import google_args
import raw_edits
import server
import sheets
import sheets_tools
from helpers import run
from outcomes import CHECK, NotConfirmed, NotDone
from sheets import LIMIT
from test_server_writes import (EVERYONE, NO_ANSWER, PERSON, SHARED_OUTSIDE, SHEET, Drive, details_call, people_call,
                                plain, recorded)

SHEET_ID, DEST = "1sheet", "1dest"
GET_VALUES = recorded("sheets_get_values.json")
NO_VALUES = recorded("sheets_get_values_empty.json")         # an empty range: no `values` key
TABS = recorded("sheets_get_spreadsheet_tabs.json")
GRID = recorded("sheets_get_spreadsheet_grid.json")
FOUND = recorded("sheets_find_replace.json")                 # one findReplace that changed 4 places
NOT_FOUND = recorded("sheets_find_replace_none.json")
INSERTED = recorded("sheets_insert_dimension.json")          # replies: [{}]

# Each write: the tool's arguments, what Google's tool of the same name is sent, its recorded receipt, what it says
# it was doing, and the spreadsheet whose people it names.
WRITES = {
    "update_values": (dict(spreadsheetId=SHEET_ID, range="'Q1 ''26'!A1:C2",
                           values=[["Date", "Amount", "Ref"], ["2026-04-03", 10.5, "'0612"], [None, "", True]]),
                      None, recorded("sheets_update_values.json"), "Writing the values", SHEET_ID),
    "append_values": (dict(spreadsheetId=SHEET_ID, range="Untitled!A1", values=[["2026-03-07", "Gamma", 30]]),
                      None, recorded("sheets_append_values.json"), "Adding the rows", SHEET_ID),
    "update_formulas": (dict(spreadsheetId=SHEET_ID, range="'T1'!C1:C3",
                             formulas=[["=SUM(A1;A2)"], [""], [None]]),
                        None, recorded("sheets_update_formulas.json"), "Writing the formulas", SHEET_ID),
    "insert_dimension": (dict(spreadsheetId=SHEET_ID, sheetId=0, dimension="ROWS", startIndex=0, endIndex=2),
                         dict(spreadsheetId=SHEET_ID, sheetId=0, dimension="ROWS", startIndex=0, endIndex=2,
                              inheritFromBefore=False),
                         INSERTED, "Inserting the rows or columns", SHEET_ID),
    "batch_clear_values": (dict(spreadsheetId=SHEET_ID, ranges=["'T1'!A1:A3", "B:B"]),
                           None, recorded("sheets_batch_clear_values.json"), "Clearing the cells", SHEET_ID),
    "copy_sheet_to_another_spreadsheet": (dict(spreadsheetId=SHEET_ID, sheetId=0, destinationSpreadsheetId=DEST),
                                          None, recorded("sheets_copy_sheet.json"), "Copying the tab", DEST),
    "update_spreadsheet": (dict(spreadsheetId=SHEET_ID,
                                requests=[{"findReplace": {"find": "0612", "replacement": "0613", "sheetId": 0}}]),
                           None, FOUND, "Editing the spreadsheet", SHEET_ID),
}
# Where each write says to look when it is not confirmed.
CELLS = "read the cells: get_values"
WORKBOOK = "read the workbook: get_spreadsheet, or the cells: get_values"
DESTINATION = "read the destination's tabs: get_spreadsheet with the destination's ID as spreadsheetId"
LOOKS = {"update_values": CELLS, "append_values": CELLS, "update_formulas": CELLS, "insert_dimension": CELLS,
         "batch_clear_values": CELLS, "copy_sheet_to_another_spreadsheet": DESTINATION, "update_spreadsheet": WORKBOOK}
READS = ("get_values", "get_spreadsheet")
# What Google says when it asks the user first.
ASKS = ["ALLOW_ONCE", "DENY_ONCE"]


def sent_for(tool: str) -> dict:
    arguments, google, *_ = WRITES[tool]
    return google or arguments


@pytest.fixture
def fake():
    """Google's Drive, holding the spreadsheet and the destination of a copy: nobody outside can open either."""
    drive = Drive()
    for held in (plain(SHEET, id=SHEET_ID, title="stage2-sheet"), plain(SHEET, id=DEST, title="Archive")):
        drive.files[held["id"]] = held
        drive.people[held["id"]] = PERSON
    return drive


def called(tool: str, arguments: dict):
    """The tool's result as Claude Code gets it, through the server and the SDK's handling of arguments."""
    async def call():
        async with Client(server.mcp, mode="legacy") as client:
            return await client.call_tool(tool, arguments)
    return anyio.run(call)


def sdk(tool: str, arguments: dict) -> str:
    """The tool's text, which is no error."""
    result = called(tool, arguments)
    assert not result.is_error, result.content
    return result.content[0].text


def sdk_error(tool: str, arguments: dict) -> str:
    """The text of the error the tool gives, after the SDK's own opening."""
    result = called(tool, arguments)
    opening = f"Error executing tool {tool}: "
    assert result.is_error and result.content[0].text.startswith(opening)
    return result.content[0].text.removeprefix(opening)


def no_calls(fakes) -> bool:
    return all(f.calls == [] for f in fakes.values())


def shown(answer_content: dict) -> dict:
    """A done write's result: the third-party line, the status, Google's receipt without its own status."""
    return {"content_origin": server.THIRD_PARTY, "status": "done",
            **{key: value for key, value in answer_content.items() if key != "status"}}


# ── The writes, as Google gets them ────────────────────────────────────────────────────────────

@pytest.mark.parametrize("tool", list(WRITES))
def test_each_write_goes_to_sheets_once_answering_google_once(served, fakes, tool):
    arguments, _, answer, _, target = WRITES[tool]
    fakes["sheets"].answers[tool] = copy.deepcopy(answer)
    got = json.loads(sdk(tool, arguments))
    assert fakes["sheets"].calls == [(tool, sent_for(tool), "once")]
    assert fakes["docs"].calls == []
    # Drive is asked only who can open the spreadsheet written to, never answering Google.
    assert fakes["drive"].calls == [details_call(target)]
    assert got["status"] == "done"
    if tool == "update_spreadsheet":
        assert got == {"content_origin": server.THIRD_PARTY, "status": "done", "replies": answer["content"]["replies"],
                       "notes": ["Request 1 (findReplace): 4 places changed."]}
    else:
        assert got == shown(answer["content"])


def test_a_batch_is_done_with_a_reply_per_request_and_its_notes_name_the_requests(served, fakes):
    requests = [{"addSheet": {"properties": {"title": "T2"}}},
                {"findReplace": {"find": "a", "replacement": "b", "allSheets": True}},
                {"findReplace": {"find": "zzz", "replacement": "y", "allSheets": True}}]
    replies = [{"addSheet": {"properties": {"sheetId": 7, "title": "T2"}}}, FOUND["content"]["replies"][0],
               NOT_FOUND["content"]["replies"][0]]
    fakes["sheets"].answers["update_spreadsheet"] = {"content": {"replies": replies, "status": "success",
                                                                 "spreadsheetId": SHEET_ID}}
    got = json.loads(sdk("update_spreadsheet", dict(spreadsheetId=SHEET_ID, requests=requests)))
    assert got == {"content_origin": server.THIRD_PARTY, "status": "done", "replies": replies,
                   "notes": ["Request 2 (findReplace): 4 places changed.", "Request 3 (findReplace): nothing matched."]}
    assert fakes["sheets"].calls == [("update_spreadsheet", {"spreadsheetId": SHEET_ID, "requests": requests}, "once")]


def test_a_batch_with_a_reply_missing_is_not_confirmed(served, fakes):
    requests = [{"addSheet": {"properties": {"title": "T2"}}}, {"deleteSheet": {"sheetId": 5}}]
    fakes["sheets"].answers["update_spreadsheet"] = {"content": {"replies": [{}], "status": "success"}}
    with pytest.raises(NotConfirmed) as raised:
        run(sheets_tools.update_spreadsheet, spreadsheetId=SHEET_ID, requests=requests)
    assert str(raised.value) == f"Not confirmed: Editing the spreadsheet.{NO_ANSWER} {CHECK.format(look=WORKBOOK)}"
    assert len(fakes["sheets"].calls) == 1 and fakes["drive"].calls == []


def test_deleting_a_tab_answers_googles_prompt_once_and_says_where_it_comes_back_from(served, fakes):
    """Google asks before a deletion (LC 064, 065); the plugin answers once, and the result points to the history."""
    requests = [{"deleteSheet": {"sheetId": 1003}}]
    fakes["sheets"].answers["update_spreadsheet"] = copy.deepcopy(INSERTED)
    got = json.loads(sdk("update_spreadsheet", dict(spreadsheetId=SHEET_ID, requests=requests)))
    assert fakes["sheets"].calls == [("update_spreadsheet", {"spreadsheetId": SHEET_ID, "requests": requests}, "once")]
    assert got["notes"] == ["What was deleted can be brought back from the spreadsheet's version history, in Sheets."]
    assert got["status"] == "done" and got["replies"] == [{}]


def test_a_copy_names_the_people_of_the_destination(served, fakes):
    """Two spreadsheets, only the destination shared outside: its people are named, Drive is asked about it alone."""
    fakes["drive"].files[DEST] = dict(SHARED_OUTSIDE, id=DEST, mimeType=SHEET["mimeType"])
    arguments, _, answer, _, _ = WRITES["copy_sheet_to_another_spreadsheet"]
    fakes["sheets"].answers["copy_sheet_to_another_spreadsheet"] = copy.deepcopy(answer)
    got = json.loads(sdk("copy_sheet_to_another_spreadsheet", arguments))
    assert got["outside"] == server.OUTSIDE_SHARED.format(who=EVERYONE)
    assert fakes["drive"].calls == [details_call(DEST), people_call(DEST)]


@pytest.mark.parametrize("tool", list(WRITES))
def test_a_spreadsheet_shared_outside_names_its_people(served, fakes, tool):
    arguments, _, answer, _, target = WRITES[tool]
    fakes["drive"].files[target] = dict(SHARED_OUTSIDE, id=target, mimeType=SHEET["mimeType"])
    fakes["sheets"].answers[tool] = copy.deepcopy(answer)
    got = json.loads(sdk(tool, arguments))
    assert got["outside"] == server.OUTSIDE_SHARED.format(who=EVERYONE)
    assert fakes["drive"].calls == [details_call(target), people_call(target)]


# ── What the plugin does not send ───────────────────────────────────────────────────────────────

REFUSALS = {
    "a leading zero": ("update_values", dict(spreadsheetId=SHEET_ID, range="A1", values=[["x", "0612345678"]]),
                       sheets.VALUES_CHANGE.format(places='Row 1, column 2 ("0612345678")')),
    "a leading + in an append": ("append_values", dict(spreadsheetId=SHEET_ID, range="A1",
                                                       values=[["Jo"], ["+31 6 1234"]]),
                                 sheets.VALUES_CHANGE.format(places='Row 2, column 1 ("+31 6 1234")')),
    "a formula without =": ("update_formulas", dict(spreadsheetId=SHEET_ID, range="C1:C2",
                                                    formulas=[["=SUM(1;2)"], ["SUM(1;2)"]]),
                            sheets.NOT_FORMULAS.format(places='Row 2, column 1 ("SUM(1;2)")')),
    "a value through the raw tool": (
        "update_spreadsheet",
        dict(spreadsheetId=SHEET_ID, requests=[{"addSheet": {}}, {"repeatCell": {"fields": "userEnteredValue"}}]),
        sheets.VALUES_ELSEWHERE.format(at=2, kind="repeatCell") + sheets.EMPTIES + sheets.NOTHING_SENT),
    "a comment through the raw tool": (
        "update_spreadsheet", dict(spreadsheetId=SHEET_ID, requests=[{"deleteComment": {"commentId": "c"}}]),
        "Request 1: this plugin does not send deleteComment. " + raw_edits.INSTEAD["sheets"]["deleteComment"]
        + raw_edits.NOTHING_SENT),
    "fields of *": ("update_spreadsheet",
                    dict(spreadsheetId=SHEET_ID, requests=[{"updateSheetProperties": {"fields": "*"}}]),
                    raw_edits.NAME_THE_FIELDS.format(at=1, kind="updateSheetProperties") + raw_edits.NOTHING_SENT),
    "no request": ("update_spreadsheet", dict(spreadsheetId=SHEET_ID, requests=[]),
                   raw_edits.NO_REQUESTS + raw_edits.NOTHING_SENT),
}


@pytest.mark.parametrize("case", list(REFUSALS))
def test_a_refused_write_sends_nothing_to_any_server(served, fakes, case):
    tool, arguments, sentence = REFUSALS[case]
    with pytest.raises(NotDone) as raised:
        run(getattr(sheets_tools, tool), **arguments)
    assert str(raised.value) == f"Not done: {sentence}"
    assert sdk_error(tool, arguments) == f"Not done: {sentence}"
    assert no_calls(fakes)


def test_grid_data_of_a_whole_workbook_is_refused_and_nothing_is_read(served, fakes):
    for arguments in (dict(spreadsheetId=SHEET_ID, includeGridData=True),
                      dict(spreadsheetId=SHEET_ID, includeGridData=True, ranges=[], fields=[])):
        assert sdk_error("get_spreadsheet", arguments) == sheets_tools.WHOLE_GRID == (
            "Give ranges with includeGridData: the cells of a whole workbook do not fit in one answer.")
    assert no_calls(fakes)


# ── A write Google did not confirm, or never took ──────────────────────────────────────────────

@pytest.mark.parametrize("tool", list(WRITES))
def test_googles_refusal_is_not_confirmed_in_googles_words(served, fakes, tool):
    arguments, _, _, what, _ = WRITES[tool]
    fakes["sheets"].answers[tool] = GoogleToolError("Unable to parse range: X!A1")
    with pytest.raises(NotConfirmed) as raised:
        run(getattr(sheets_tools, tool), **arguments)
    assert str(raised.value) == (f"Not confirmed: {what}. Google said: Unable to parse range: X!A1"
                                 f" {CHECK.format(look=LOOKS[tool])}")
    assert fakes["sheets"].calls == [(tool, sent_for(tool), "once")] and fakes["drive"].calls == []


# Answers that are no receipt of the write: (the answer, from the recorded one).
NO_RECEIPTS = {
    "nothing": lambda answer: {},
    "no status": lambda answer: {"content": {k: v for k, v in answer["content"].items() if k != "status"}},
    "a failure": lambda answer: {"content": {**answer["content"], "status": "failure"}},
    "only the status": lambda answer: {"content": {"status": "success"}},
    "text": lambda answer: {"text": "not data"},
}


@pytest.mark.parametrize("case", list(NO_RECEIPTS))
@pytest.mark.parametrize("tool", list(WRITES))
def test_an_answer_that_is_no_receipt_is_not_confirmed(served, fakes, tool, case):
    arguments, _, answer, what, _ = WRITES[tool]
    fakes["sheets"].answers[tool] = NO_RECEIPTS[case](copy.deepcopy(answer))
    with pytest.raises(NotConfirmed) as raised:
        run(getattr(sheets_tools, tool), **arguments)
    assert str(raised.value) == f"Not confirmed: {what}.{NO_ANSWER} {CHECK.format(look=LOOKS[tool])}"
    assert len(fakes["sheets"].calls) == 1 and fakes["drive"].calls == []


@pytest.mark.parametrize("tool", list(WRITES))
def test_a_write_google_never_took_is_not_done(served, fakes, tool):
    arguments, _, _, what, _ = WRITES[tool]
    fakes["sheets"].answers[tool] = GoogleUnavailable("Google did not answer.")
    with pytest.raises(NotDone) as raised:
        run(getattr(sheets_tools, tool), **arguments)
    assert str(raised.value) == f"Not done: {what}. Google did not answer."
    assert len(fakes["sheets"].calls) == 1 and fakes["drive"].calls == []


def test_an_append_that_is_not_confirmed_says_to_look_first_and_is_sent_once(served, fakes):
    """Review focus 5: the same append sent twice adds the rows twice."""
    arguments = WRITES["append_values"][0]
    fakes["sheets"].answers["append_values"] = GoogleToolError("Internal error encountered.")
    with pytest.raises(NotConfirmed) as raised:
        run(sheets_tools.append_values, **arguments)
    assert "look (read the cells: get_values) before trying again" in str(raised.value)
    assert len(fakes["sheets"].calls) == 1


# ── The reads ──────────────────────────────────────────────────────────────────────────────────

def test_get_values_shows_the_cells_marked(served, fakes):
    fakes["sheets"].answers["get_values"] = copy.deepcopy(GET_VALUES)
    got = json.loads(sdk("get_values", dict(spreadsheetId=SHEET_ID, range="Untitled!A1:C5")))
    assert got == {"content_origin": server.THIRD_PARTY, **GET_VALUES}
    assert got["values"][1] == ["2026-01-05", "Alpha", "10"]
    assert fakes["sheets"].calls == [("get_values", {"spreadsheetId": SHEET_ID, "range": "Untitled!A1:C5"}, "none")]
    assert fakes["drive"].calls == fakes["docs"].calls == []


def test_an_empty_range_has_no_rows(served, fakes):
    fakes["sheets"].answers["get_values"] = copy.deepcopy(NO_VALUES)
    got = json.loads(sdk("get_values", dict(spreadsheetId=SHEET_ID, range="'T1'!H1:H3")))
    assert got == {"content_origin": server.THIRD_PARTY, "range": "'T1'!H1:H3", "values": []}


def test_get_spreadsheet_asks_for_the_tabs_when_no_fields_are_named(served, fakes):
    fakes["sheets"].answers["get_spreadsheet"] = copy.deepcopy(TABS)
    got = json.loads(sdk("get_spreadsheet", dict(spreadsheetId=SHEET_ID)))
    assert got == {"content_origin": server.THIRD_PARTY, **TABS["content"]}
    assert got["properties"]["locale"] == "en_GB" and got["sheets"][0]["properties"]["sheetId"] == 1189808405
    assert fakes["sheets"].calls == [("get_spreadsheet", {
        "spreadsheetId": SHEET_ID, "includeGridData": False, "commentsIncluded": False,
        "fields": ["properties.title", "properties.locale", "sheets.properties"]}, "none")]
    assert fakes["drive"].calls == fakes["docs"].calls == []


def test_get_spreadsheet_with_grid_data_asks_for_what_each_cell_holds(served, fakes):
    fakes["sheets"].answers["get_spreadsheet"] = copy.deepcopy(GRID)
    got = json.loads(sdk("get_spreadsheet", dict(spreadsheetId=SHEET_ID, includeGridData=True, ranges=["T1!A1:K20"])))
    assert got == {"content_origin": server.THIRD_PARTY, **GRID["content"]}
    assert fakes["sheets"].calls == [("get_spreadsheet", {
        "spreadsheetId": SHEET_ID, "ranges": ["T1!A1:K20"], "includeGridData": True, "commentsIncluded": False,
        "fields": sheets.workbook_fields(True)}, "none")]


def test_get_spreadsheet_sends_the_fields_named(served, fakes):
    fakes["sheets"].answers["get_spreadsheet"] = copy.deepcopy(TABS)
    fields = ["sheets.properties.title"]
    sdk("get_spreadsheet", dict(spreadsheetId=SHEET_ID, includeGridData=True, fields=fields))
    assert fakes["sheets"].calls == [("get_spreadsheet", {
        "spreadsheetId": SHEET_ID, "includeGridData": True, "fields": fields, "commentsIncluded": False}, "none")]


# Asking for comments: (the fields given, the fields sent). Without "comments" among them Google gives none, and
# does not say so (measured).
WITH_COMMENTS = {
    "fields named": (["sheets.properties.title"], ["sheets.properties.title", "comments"]),
    "no fields named": (None, ["properties.title", "properties.locale", "sheets.properties", "comments"]),
    "comments named already": (["comments", "sheets.properties.title"], ["comments", "sheets.properties.title"]),
}


@pytest.mark.parametrize("case", list(WITH_COMMENTS))
def test_comments_asked_for_are_among_the_fields_sent(served, fakes, case):
    given, sent = WITH_COMMENTS[case]
    fakes["sheets"].answers["get_spreadsheet"] = copy.deepcopy(TABS)
    sdk("get_spreadsheet", _given_fields(dict(spreadsheetId=SHEET_ID, commentsIncluded=True), given))
    assert fakes["sheets"].calls == [("get_spreadsheet", {
        "spreadsheetId": SHEET_ID, "includeGridData": False, "fields": sent, "commentsIncluded": True}, "none")]


def _given_fields(arguments: dict, fields) -> dict:
    return {**arguments, **({"fields": fields} if fields is not None else {})}


def values_of_size(size: int) -> dict:
    """A get_values answer whose whole served text has `size` characters, non-ASCII ones among them."""
    def length(rows) -> int:
        return len(json.dumps(server._marked({"range": "'T1'!A1:B2000", "values": rows}), ensure_ascii=False))
    rows = []
    while length(rows + [[f"row {len(rows)}", "é" * 80]]) < size - 200:
        rows.append([f"row {len(rows)}", "é" * 80])
    rows.append(["é" * (size - length(rows + [[""]]))])
    assert length(rows) == size
    return {"range": "'T1'!A1:B2000", "values": rows}


def test_a_range_of_just_the_limit_is_served_whole(served, fakes):
    answer = values_of_size(LIMIT)
    fakes["sheets"].answers["get_values"] = copy.deepcopy(answer)
    text = sdk("get_values", dict(spreadsheetId=SHEET_ID, range="'T1'!A1:B2000"))
    assert len(text) == LIMIT and json.loads(text) == {"content_origin": server.THIRD_PARTY, **answer}


def test_a_range_just_over_the_limit_is_cut_to_whole_rows(served, fakes):
    answer = values_of_size(LIMIT + 1)
    fakes["sheets"].answers["get_values"] = copy.deepcopy(answer)
    text = sdk("get_values", dict(spreadsheetId=SHEET_ID, range="'T1'!A1:B2000"))
    got = json.loads(text)
    assert len(text) <= LIMIT
    count = got["rows_shown"]
    assert got["values"] == answer["values"][:count] and got["rows_in_range"] == len(answer["values"]) > count
    assert got["more"] == f"The range goes on: read 'T1'!A{count + 1}:B2000 for the rest."


def test_numbers_and_true_or_false_among_formulas_are_sent_as_they_are(served, fakes):
    arguments = dict(spreadsheetId=SHEET_ID, range="'T1'!C1:C5", formulas=[["=A1*2"], [5], [1.5], [True], [None]])
    fakes["sheets"].answers["update_formulas"] = copy.deepcopy(WRITES["update_formulas"][2])
    sdk("update_formulas", arguments)
    assert fakes["sheets"].calls == [("update_formulas", arguments, "once")]


def test_a_range_with_a_lone_surrogate_is_served_within_the_limit(served, fakes):
    """One cell Google's JSON can hold and UTF-8 cannot makes the whole result escaped: é is then six characters."""
    rows = [["\ud800"]] + [["é" * 100] for _ in range(200)]
    fakes["sheets"].answers["get_values"] = {"range": "'T1'!A1:A201", "values": rows}
    text = sdk("get_values", dict(spreadsheetId=SHEET_ID, range="'T1'!A1:A201"))
    got = json.loads(text)
    assert len(text) <= LIMIT and 0 < got["rows_shown"] < 201 and got["values"] == rows[:got["rows_shown"]]


def workbook_of_size(size: int) -> dict:
    content = {"properties": {"title": ""}}
    pad = size - len(json.dumps(server._marked(content), ensure_ascii=False))
    content["properties"]["title"] = "é" * pad
    return {"content": content}


def test_a_workbook_of_just_the_limit_is_served_whole(served, fakes):
    answer = workbook_of_size(LIMIT)
    fakes["sheets"].answers["get_spreadsheet"] = copy.deepcopy(answer)
    text = sdk("get_spreadsheet", dict(spreadsheetId=SHEET_ID))
    assert len(text) == LIMIT and json.loads(text) == {"content_origin": server.THIRD_PARTY, **answer["content"]}


def test_a_workbook_just_over_the_limit_gives_its_size_as_served(served, fakes):
    fakes["sheets"].answers["get_spreadsheet"] = workbook_of_size(LIMIT + 1)
    got = json.loads(sdk("get_spreadsheet", dict(spreadsheetId=SHEET_ID)))
    assert got == {"content_origin": server.THIRD_PARTY, "too_long": LIMIT + 1,
                   "how_to_narrow": f"Nothing is shown because the answer has {LIMIT + 1} characters and at most"
                                    f" {LIMIT} fit. Ask for smaller ranges, or name fewer fields."}


# ── Guard 6: a read never answers Google; allow_reading answers that one read once ─────────────

# Per case: the read, its arguments, Google's answer, and what Google is sent both times.
RELAYED = {
    "get_values": ("get_values", dict(spreadsheetId=SHEET_ID, range="A1:C5"), GET_VALUES,
                   {"spreadsheetId": SHEET_ID, "range": "A1:C5"}),
    "get_spreadsheet": ("get_spreadsheet", dict(spreadsheetId=SHEET_ID), TABS,
                        {"spreadsheetId": SHEET_ID, "includeGridData": False, "commentsIncluded": False,
                         "fields": sheets.workbook_fields(False)}),
    "get_spreadsheet with comments": ("get_spreadsheet", dict(spreadsheetId=SHEET_ID, commentsIncluded=True), TABS,
                                      {"spreadsheetId": SHEET_ID, "includeGridData": False, "commentsIncluded": True,
                                       "fields": [*sheets.workbook_fields(False), "comments"]}),
}


@pytest.mark.parametrize("case", list(RELAYED))
def test_a_read_google_asks_about_is_relayed_then_allowed_once(served, fakes, case):
    tool, arguments, answer, google = RELAYED[case]
    fakes["sheets"].answers[tool] = [ConfirmationRequired(tool, google, ASKS, "Google asks first."),
                                     copy.deepcopy(answer)]
    relayed = json.loads(sdk(tool, arguments))
    assert (relayed["status"], relayed["message"], relayed["tool"]) == (
        "needs_permission", server.NEEDS_PERMISSION, tool)
    assert fakes["sheets"].calls == [(tool, google, "none")]

    got = json.loads(sdk("allow_reading", dict(tool=relayed["tool"], arguments=relayed["arguments"])))
    assert fakes["sheets"].calls == [(tool, google, "none"), (tool, google, "once")]
    assert got == {"content_origin": server.THIRD_PARTY, **answer.get("content", answer)}
    assert fakes["drive"].calls == fakes["docs"].calls == []


def test_allow_reading_holds_the_grid_rule_too(served, fakes):
    with pytest.raises(ValueError, match="^Give ranges with includeGridData"):
        run(server.allow_reading, tool="get_spreadsheet",
            arguments={"spreadsheetId": SHEET_ID, "includeGridData": True})
    assert no_calls(fakes)


# ── Descriptions ───────────────────────────────────────────────────────────────────────────────

def descriptions() -> dict:
    return {tool.name: tool.description for tool in run(server.mcp.list_tools)}


@pytest.mark.parametrize("tool", [*READS, *WRITES])
def test_each_tool_is_described_in_its_own_words_first_then_googles(tool):
    described = descriptions()[tool]
    own = inspect.cleandoc(getattr(sheets_tools, tool).own_doc)
    assert own and described.startswith(own) and described == f"{own} {google_args.DESCRIPTIONS[tool]}"
    assert len(described) <= server.DESCRIPTION_LIMIT
    assert server.TOOLS[tool] is getattr(sheets_tools, tool)


@pytest.mark.parametrize("tool", list(WRITES))
def test_each_write_says_what_its_two_errors_mean(tool):
    own = inspect.cleandoc(getattr(sheets_tools, tool).own_doc)
    assert 'An error that begins "Not done:"' in own and 'One that begins "Not confirmed:" may have' in own


@pytest.mark.parametrize("tool", ["insert_dimension", "copy_sheet_to_another_spreadsheet"])
def test_a_write_says_in_its_description_where_its_error_says_to_look(tool):
    look = LOOKS[tool].split(": ", 1)[1]
    assert f"({look}) before trying again" in getattr(sheets_tools, tool).own_doc


def test_the_raw_tool_names_every_kind_it_takes():
    own = inspect.cleandoc(sheets_tools.update_spreadsheet.own_doc)
    assert own.endswith("Kinds: " + ", ".join(raw_edits.ALLOWED["sheets"]) + ".")
    assert len(raw_edits.ALLOWED["sheets"]) == 64
    for fact in ("mergeCells", "textToColumns", "cutPaste", "describe_edits", "sheetId", "version history", "*"):
        assert fact in own.split("Kinds: ")[0], fact


@pytest.mark.parametrize("tool", ["get_values", "get_spreadsheet", "update_values", "update_formulas", "append_values",
                                  "batch_clear_values"])
def test_the_range_tools_say_to_quote_a_tabs_name(tool):
    """A bare Q1 is the cell Q1 of the first tab; 'Q1' is the tab (measured)."""
    assert sheets_tools.QUOTE_THE_TAB == (" Put a tab's name in quotes: 'Q1'!A1:F9 for cells, 'Q1' for the whole tab"
                                          " (an apostrophe in the name doubled); a bare Q1 is that cell of the first"
                                          " tab.")
    assert sheets_tools.QUOTE_THE_TAB.strip() in inspect.cleandoc(getattr(sheets_tools, tool).own_doc)


def test_the_value_tools_state_how_sheets_reads_text():
    for tool in ("update_values", "append_values"):
        own = inspect.cleandoc(getattr(sheets_tools, tool).own_doc)
        assert "2026-04-03" in own and "apostrophe" in own and "leading zero" in own, tool
        # Only digits alone with a leading zero are refused; other text is read as typed.
        assert "Only text of digits alone with a leading zero (00123, 0612345678)" in own, tool
        assert '("0.50" becomes 0.5)' in own, tool
    assert "twice" in sheets_tools.append_values.own_doc
    assert "=SUM(1,2)" in sheets_tools.update_formulas.own_doc and "1.2" in sheets_tools.update_formulas.own_doc


# ── add_sheet_comment, behind a tap (Sheets design 4a) ─────────────────────────────────────────

COMMENTED = recorded("sheets_insert_comment.json")          # the new thread, commentId "doco.comment-1"
# The workbook's tabs as the tool reads them: one with sheetId 0, one whose title has a space and a quote, and two
# that differ from it only in a space or a letter's case.
TAB_IDS = {"content": {"sheets": [{"properties": {"sheetId": 0, "title": "Untitled"}},
                                  {"properties": {"sheetId": 1001, "title": "Q1 '26"}},
                                  {"properties": {"sheetId": 1003, "title": "Q1 '26 "}},
                                  {"properties": {"sheetId": 1004, "title": "q1 '26"}}]}}
TAB_READ = ("get_spreadsheet", {"spreadsheetId": SHEET_ID,
                                "fields": ["sheets.properties.sheetId", "sheets.properties.title"]}, "none")
COMMENT = dict(spreadsheetId=SHEET_ID, tab="Q1 '26", cell="B3", content="Is this total right?",
               current_title="stage2-sheet")
LOOK_AT_COMMENTS = "read the comments: read_file_content with includeComments"
COMMENT_NOT_CONFIRMED = f"Not confirmed: Writing the comment.{NO_ANSWER} {CHECK.format(look=LOOK_AT_COMMENTS)}"


def insert_call(sheet_id: int, row: int, column: int) -> tuple:
    """The write Google's Sheets server gets: one insertComment, its prompt answered once."""
    return ("update_spreadsheet", {"spreadsheetId": SHEET_ID, "requests": [{"insertComment": {
        "content": COMMENT["content"], "coordinate": {"sheetId": sheet_id, "rowIndex": row, "columnIndex": column}}}]},
            "once")


def set_comment_answers(fakes, receipt=COMMENTED):
    fakes["sheets"].answers["get_spreadsheet"] = copy.deepcopy(TAB_IDS)
    fakes["sheets"].answers["update_spreadsheet"] = copy.deepcopy(receipt)


@pytest.mark.parametrize("tab, sheet_id", [("Q1 '26", 1001), ("Untitled", 0)])
def test_a_comment_goes_to_the_cell_of_the_tab_named_once(served, fakes, tab, sheet_id):
    set_comment_answers(fakes)
    got = json.loads(sdk("add_sheet_comment", {**COMMENT, "tab": tab}))
    assert fakes["sheets"].calls == [TAB_READ, insert_call(sheet_id, 2, 1)]
    # The file as approved before, who can open it after; neither answers Google.
    assert fakes["drive"].calls == [details_call(SHEET_ID), details_call(SHEET_ID)]
    assert fakes["docs"].calls == []
    assert got == {"content_origin": server.THIRD_PARTY, "status": "done", "commentId": "doco.comment-1", "tab": tab,
                   "cell": "B3"}


def test_a_comment_names_the_people_outside(served, fakes):
    set_comment_answers(fakes)
    fakes["drive"].files[SHEET_ID] = [plain(SHEET, id=SHEET_ID, title="stage2-sheet"),
                                      dict(SHARED_OUTSIDE, id=SHEET_ID, mimeType=SHEET["mimeType"])]
    got = json.loads(sdk("add_sheet_comment", COMMENT))
    assert got["outside"] == server.OUTSIDE_SHARED.format(who=EVERYONE)


# A comment that is not sent: (the call's arguments changed, the Sheet as it is now, the refusal after "Not done: ",
# whether the tabs were read).
UNSENT = {
    "renamed since": ({}, {"title": "Budget 2027"},
                      server.TITLE_CHANGED.format(title="Budget 2027", nothing="nothing was written"), False),
    "in the bin": ({}, {"trashed": True}, server.IN_THE_BIN.format(nothing="nothing was written"), False),
    "an unknown tab": (dict(tab="Q2"), {}, 'There is no tab "Q2". The tabs are: "Untitled", "Q1 \'26", "Q1 \'26 ",'
                                           ' "q1 \'26".', True),
    "a tab with a space more": (dict(tab="Q1 '26  "), {}, 'There is no tab "Q1 \'26  ". The tabs are: "Untitled",'
                                                          ' "Q1 \'26", "Q1 \'26 ", "q1 \'26".', True),
    **{f"the cell {cell}": (dict(cell=cell), {}, sheets.NOT_A_CELL.format(a1=json.dumps(cell)), False)
       for cell in ("B", "3", "B3:C4", "B0")},
}


@pytest.mark.parametrize("case", list(UNSENT))
def test_a_comment_that_is_not_the_one_approved_is_not_written(served, fakes, case):
    changed, now, refusal, tabs_read = UNSENT[case]
    set_comment_answers(fakes)
    fakes["drive"].files[SHEET_ID].update(now)
    result = called("add_sheet_comment", {**COMMENT, **changed})
    # What left for Google first: no write, and the tabs read only once the file is the one approved.
    assert all(call[0] != "update_spreadsheet" for call in fakes["sheets"].calls)
    assert fakes["sheets"].calls == ([TAB_READ] if tabs_read else [])
    assert result.is_error and result.content[0].text == f"Error executing tool add_sheet_comment: Not done: {refusal}"


def test_a_bad_cell_asks_no_server(served, fakes):
    set_comment_answers(fakes)
    sdk_error("add_sheet_comment", {**COMMENT, "cell": "B3:C4"})
    assert no_calls(fakes)


def thread_id_as(receipt: dict, *value) -> dict:
    """The receipt with the new thread's commentId set to `value`, or gone when none is given."""
    thread = receipt["content"]["replies"][0]["insertComment"]["commentThread"]
    del thread["commentId"]
    thread.update({"commentId": value[0]} if value else {})
    return receipt


NOT_SAVED = {
    "no commentUpdateState": lambda receipt: {"content": {k: v for k, v in receipt["content"].items()
                                                          if k != "commentUpdateState"}},
    "another commentUpdateState": lambda receipt: {"content": {**receipt["content"], "commentUpdateState": "SAVING"}},
    "ALL_SAVED without the thread's commentId": thread_id_as,
    "ALL_SAVED with an empty commentId": lambda receipt: thread_id_as(receipt, ""),
    "ALL_SAVED with a commentId that is no text": lambda receipt: thread_id_as(receipt, 7),
    "ALL_SAVED without replies": lambda receipt: {"content": {**receipt["content"], "replies": []}},
    "text": lambda receipt: {"text": "not data"},
}


@pytest.mark.parametrize("case", list(NOT_SAVED))
def test_a_comment_without_its_saved_thread_is_not_confirmed_and_sent_once(served, fakes, case):
    set_comment_answers(fakes, NOT_SAVED[case](copy.deepcopy(COMMENTED)))
    with pytest.raises(NotConfirmed) as raised:
        run(sheets_tools.add_sheet_comment, **COMMENT)
    assert str(raised.value) == COMMENT_NOT_CONFIRMED
    assert fakes["sheets"].calls == [TAB_READ, insert_call(1001, 2, 1)]
    assert fakes["drive"].calls == [details_call(SHEET_ID)]


def test_the_raw_tool_still_refuses_a_comment(served, fakes):
    request = insert_call(1001, 2, 1)[1]["requests"]
    said = sdk_error("update_spreadsheet", dict(spreadsheetId=SHEET_ID, requests=request))
    assert said == ("Not done: Request 1: this plugin does not send insertComment. "
                    + raw_edits.INSTEAD["sheets"]["insertComment"] + raw_edits.NOTHING_SENT)
    assert no_calls(fakes)


def test_the_comment_tool_takes_the_cell_and_the_title_and_says_it_is_behind_a_tap(served):
    tool = next(t for t in run(server.mcp.list_tools) if t.name == "add_sheet_comment")
    names = {"spreadsheetId", "tab", "cell", "content", "current_title"}
    assert set(tool.input_schema["properties"]) == set(tool.input_schema["required"]) == names
    assert "Protected: requires the user's tap-approval." in tool.description
    # Two spreadsheets may share a title, and the card shows only the title: the link tells them apart.
    assert ("Give the user the spreadsheet's link and the whole comment in your message before asking"
            in tool.description)
    assert 'An error that begins "Not done:"' in tool.description
    assert 'One that begins "Not confirmed:" may have' in tool.description
    assert len(tool.description) <= server.DESCRIPTION_LIMIT
    assert server.CARD_SUMMARIES["add_sheet_comment"] == 'Comment on {tab} {cell} in "{current_title}": {content}'


def test_get_spreadsheet_says_its_own_fields_replace_the_cells_defaults():
    own = inspect.cleandoc(sheets_tools.get_spreadsheet.own_doc)
    assert "fields of your own replace them" in own
    assert own.index("its number format") < own.index("fields of your own replace them")
