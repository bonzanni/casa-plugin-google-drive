"""Google Sheets' nine tools under Google's names, served by the server module handed to `register` (Sheets
design 2): two reads and seven writes, none behind a tap. And the plugin's own add_sheet_comment, behind the tap
(design 4a).

A read never answers Google's prompt: when Google asks first, the result says how to ask the user (`allow_reading`,
to which both reads are added). What a read gives is cut to `sheets.LIMIT`. A write is sent once to Google's Sheets
server, Google's prompt answered once, and is done only on its own receipt (`sheets.judge`); what stops it before
it is sent, the rules of `sheets` among them, reads "Not done:". After a write that is done, the result says who
can open the spreadsheet written to when people outside the organisation can.

The tools reach the server only through `_app`, so that this module never imports it: run as a script, the server
is `__main__`, and an import would build a second one."""
from typing import Annotated, Literal

from pydantic import Field

import raw_edits
import sheets

_app = None         # the server module, set by `register`

# Where to look after a write that is not confirmed (server._finish's `look`).
LOOK_AT_CELLS = "read the cells: get_values"
LOOK_AT_WORKBOOK = "read the workbook: get_spreadsheet, or the cells: get_values"
LOOK_AT_DESTINATION = "read the destination's tabs: get_spreadsheet with the destination's ID as spreadsheetId"

WHOLE_GRID = "Give ranges with includeGridData: the cells of a whole workbook do not fit in one answer."

_RECEIPT = (' The result is Google\'s receipt with status "done"; outside says who can open the spreadsheet when'
            ' people outside the organisation can.')
_ERRORS = ' An error that begins "Not done:" {nothing}. One that begins "Not confirmed:" may have {done}.'
QUOTE_THE_TAB = (" Put a tab's name in quotes: 'Q1'!A1:F9 for cells, 'Q1' for the whole tab (an apostrophe in the name"
                 " doubled); a bare Q1 is that cell of the first tab.")
_TYPED = (" Sheets reads text as if it were typed: send a date as 2026-04-03 and a number as a number, never as text;"
          " an apostrophe in front keeps a text as it is. Only text of digits alone with a leading zero (00123,"
          " 0612345678) and text with a leading + are refused, as Sheets would drop the zero or make it a formula;"
          ' other text is sent and read as typed ("0.50" becomes 0.5), so put an apostrophe in front of what must'
          " stay as it is.")


async def _read_values(spreadsheetId: str, range: str, *, confirm: str) -> str:
    """get_values' one call to Google: the cells as they show, cut to whole rows within the limit, marked."""
    answer = await _app._call("get_values", {"spreadsheetId": spreadsheetId, "range": range}, confirm=confirm,
                              service="sheets")
    return _app._ok(_app._marked(sheets.shown_values(answer)))


async def _read_workbook(spreadsheetId: str, ranges: list[str] | None = None, includeGridData: bool = False,
                         fields: list[str] | None = None, commentsIncluded: bool = False, *, confirm: str) -> str:
    """get_spreadsheet's one call to Google, never unlimited: the cells of a whole workbook are refused, and with no
    fields named the plugin's are asked for, and "comments" with commentsIncluded. Within the limit, marked; over it,
    only the size."""
    if includeGridData and not fields and not ranges:
        raise ValueError(WHOLE_GRID)
    fields = list(fields or sheets.workbook_fields(includeGridData))
    if commentsIncluded and "comments" not in fields:
        fields.append("comments")       # without it Google gives no comments, and does not say so (measured)
    arguments = _app._given({"spreadsheetId": spreadsheetId, "ranges": ranges, "includeGridData": includeGridData,
                             "fields": fields, "commentsIncluded": commentsIncluded})
    answer = await _app._call("get_spreadsheet", arguments, confirm=confirm, service="sheets")
    return _app._ok(_app._marked(sheets.shown_workbook(answer)))


async def get_values(spreadsheetId: str, range: str) -> str:
    return await _app._read_or_relay("get_values", {"spreadsheetId": spreadsheetId, "range": range})


get_values.__doc__ = (
    "Read a range of a Google Sheet as its cells show, row by row." + QUOTE_THE_TAB + " Whether a cell holds a"
    " formula, a text or a date is in get_spreadsheet with includeGridData. A range longer than 24,000 characters"
    " comes cut to whole rows, and more says where to read on. If Google asks the user first, the result says how:"
    " allow_reading.")


async def get_spreadsheet(spreadsheetId: str, ranges: list[str] | None = None, includeGridData: bool = False,
                          fields: list[str] | None = None, commentsIncluded: bool = False) -> str:
    return await _app._read_or_relay("get_spreadsheet", _app._given(locals()))


get_spreadsheet.__doc__ = (
    "Without fields: the spreadsheet's title, its locale and its tabs, each with its ID (sheetId) and size. With"
    " includeGridData and ranges, and without fields: for each cell what was typed (a formula, a text, a number), what"
    " it shows and its number format; a date is a number with a date format; fields of your own replace them."
    " includeGridData needs ranges or fields." + QUOTE_THE_TAB
    + " An answer over 24,000 characters is not shown: the result gives its size and how to narrow the request. If"
    " Google asks the user first, the result says how: allow_reading.")


async def _write(tool: str, arguments: dict, *, what: str, check=None, show=sheets.receipt, count: int = 1,
                 target_id: str = "", look: str = LOOK_AT_CELLS) -> str:
    """A write to Google's Sheets server: `check` and the sign-in before it, then sent once, done on its own
    receipt (one reply per request for a batch of `count`), and who can open the spreadsheet written to. Not
    confirmed, it says where to look: `look`."""
    with _app._nothing_sent():
        if check:
            check()
        _app._signin.require()
    written = await _app._call_write(tool, arguments, service="sheets", judge=sheets.judge(tool, count))
    return await _app._finish(written, what=what, target_id=target_id or arguments["spreadsheetId"], show=show,
                              look=look)


async def update_values(spreadsheetId: str, range: str, values: list[list]) -> str:
    return await _write("update_values", dict(locals()), what="Writing the values",
                        check=lambda: sheets.check_values(values))


update_values.__doc__ = (
    "Write values into a range of a Google Sheet, given as rows of cells; null leaves a cell as it is, an empty text"
    " clears it. Formulas go through update_formulas." + QUOTE_THE_TAB + _TYPED + _RECEIPT
    + _ERRORS.format(nothing="changed nothing", done="written the values: read the cells before trying again"))


async def append_values(spreadsheetId: str, range: str, values: list[list]) -> str:
    return await _write("append_values", dict(locals()), what="Adding the rows",
                        check=lambda: sheets.check_values(values))


append_values.__doc__ = (
    "Add rows to a Google Sheet: Google finds the table at range (such as Sheet1!A1) and adds them after its last"
    " row. The same call sent twice adds the rows twice." + QUOTE_THE_TAB + _TYPED + _RECEIPT
    + _ERRORS.format(nothing="added nothing", done="added the rows: read the table before trying again, or they may"
                                                   " be there twice"))


async def update_formulas(spreadsheetId: str, range: str, formulas: list[list]) -> str:
    return await _write("update_formulas", dict(locals()), what="Writing the formulas",
                        check=lambda: sheets.check_formulas(formulas))


update_formulas.__doc__ = (
    "Write formulas into a range of a Google Sheet: each text starts with =; an empty text clears a cell, null leaves"
    " it as it is, and a number or true or false is written as it is. Separate a formula's arguments with"
    " semicolons, =SUM(A1;A2), which workbooks in every language take: with commas =SUM(1,2) gives 1.2 in a Dutch or"
    " German workbook, with no error. A decimal number is better"
    " in a cell of its own than inside a formula." + QUOTE_THE_TAB + _RECEIPT
    + _ERRORS.format(nothing="changed nothing", done="written the formulas: read the cells before trying again"))


async def insert_dimension(spreadsheetId: str, sheetId: int, dimension: Literal["ROWS", "COLUMNS"], startIndex: int,
                           endIndex: int, inheritFromBefore: bool = False) -> str:
    return await _write("insert_dimension", dict(locals()), what="Inserting the rows or columns")


insert_dimension.__doc__ = (
    "Insert empty rows or columns into the tab with this sheetId, from startIndex to endIndex, counted from 0, the"
    " end excluded. What was below or to the right moves on: read again before the next write." + _RECEIPT
    + _ERRORS.format(nothing="inserted nothing", done="inserted them: look (get_values) before trying again"))


async def batch_clear_values(spreadsheetId: str, ranges: list[str]) -> str:
    return await _write("batch_clear_values", dict(locals()), what="Clearing the cells")


batch_clear_values.__doc__ = (
    "Empty the cells of one or more ranges of a Google Sheet. What was cleared comes back only from the"
    " spreadsheet's version history." + QUOTE_THE_TAB + _RECEIPT
    + _ERRORS.format(nothing="cleared nothing", done="cleared the cells: read them before trying again"))


async def copy_sheet_to_another_spreadsheet(spreadsheetId: str, sheetId: int, destinationSpreadsheetId: str) -> str:
    return await _write("copy_sheet_to_another_spreadsheet", dict(locals()), what="Copying the tab",
                        target_id=destinationSpreadsheetId, look=LOOK_AT_DESTINATION)


copy_sheet_to_another_spreadsheet.__doc__ = (
    "Copy the tab with this sheetId into another spreadsheet, or the same one, as a new tab there. The result is"
    ' Google\'s receipt with status "done" and the new tab\'s sheetId; outside says who can open the destination'
    " when people outside the organisation can."
    + _ERRORS.format(nothing="copied nothing", done="made the copy: look (get_spreadsheet with the"
                                                   " destination's ID as spreadsheetId) before trying again, or there"
                                                   " may be two"))


async def update_spreadsheet(spreadsheetId: str, requests: list[dict]) -> str:
    arguments = dict(locals())
    pairs = []      # each request as its kind and its object, once checked
    return await _write("update_spreadsheet", arguments, what="Editing the spreadsheet",
                        check=lambda: pairs.extend(sheets.check_edits(requests)),
                        show=lambda receipt: sheets.edits_result(pairs, receipt), count=len(requests),
                        look=LOOK_AT_WORKBOOK)


update_spreadsheet.__doc__ = (
    "Change a Google Sheet's structure and looks: tabs, formats, notes, merges, filters, charts, sorting. Values and"
    " formulas go through update_values, append_values and update_formulas. Each request is one kind; name the fields"
    " you mean, never *: a field named without a value is cleared. Rows and columns count from 0, the end excluded,"
    " in the tab given by its sheetId. mergeCells keeps only the first cell's content; textToColumns writes over the"
    " columns to its right; cutPaste empties the source; a paste writes the whole source, also into a smaller"
    " destination. A deletion comes back only from the spreadsheet's version history. describe_edits gives a kind's"
    " fields." + _ERRORS.format(nothing="changed nothing", done="made the change: read the spreadsheet before trying"
                                                                " again")
    + " Kinds: " + ", ".join(raw_edits.ALLOWED["sheets"]) + ".")


# ── A comment on a cell, behind a tap ──────────────────────────────────────────────────────────
#
# The plugin's own tool, one of Casa's protected tools: the title on the card is checked against the file just before
# the write (server._titled), the tab is found by its exact title, and Google's insertComment goes out once through
# update_spreadsheet, whose raw requests never carry it. Done only when Google says the comment is saved and names
# the new thread.

NOTHING_WRITTEN = "nothing was written"
NO_TAB = 'There is no tab "{tab}". The tabs are: {titles}.'
TAB_FIELDS = ["sheets.properties.sheetId", "sheets.properties.title"]


async def _tab_id(spreadsheetId: str, tab: str) -> int:
    """The sheetId of the tab whose title is `tab`, compared exactly, read now without answering Google; else
    refused, naming the tabs there are."""
    answer = await _app._call("get_spreadsheet", {"spreadsheetId": spreadsheetId, "fields": TAB_FIELDS},
                              service="sheets")
    tabs = [found["properties"] for found in answer["content"]["sheets"]]
    for properties in tabs:
        if properties["title"] == tab:
            return properties["sheetId"]
    raise sheets.SheetRefused(NO_TAB.format(tab=tab, titles=", ".join(f'"{p["title"]}"' for p in tabs)))


def _thread_id(answer: dict):
    """The new thread's commentId in insertComment's answer."""
    return answer["content"]["replies"][0]["insertComment"]["commentThread"]["commentId"]


def _comment_saved(answer: dict) -> str | None:
    """insertComment's receipt: Google says every comment is saved, and the new thread's commentId is a text."""
    thread = _thread_id(answer)
    if answer["content"]["commentUpdateState"] == "ALL_SAVED" and isinstance(thread, str) and thread:
        return None
    return ""


async def add_sheet_comment(
        spreadsheetId: Annotated[str, Field(description="The ID of the spreadsheet.")],
        tab: Annotated[str, Field(description=(
            "The tab's title, exactly as get_spreadsheet gave it. The approval card shows it."))],
        cell: Annotated[str, Field(description=(
            "One cell of the tab, its column's letters then its row from 1, such as B3. The approval card shows"
            " it."))],
        content: Annotated[str, Field(description="The plain text of the comment. The approval card shows it.")],
        current_title: Annotated[str, Field(description=(
            "The spreadsheet's title, exactly as read (get_spreadsheet or get_file_metadata). The approval card shows"
            " it, and nothing is written if the title is now another."))]) -> str:
    """Comment on one cell of a Google Sheet: a new comment thread on cell (such as B3) of the tab titled tab. Protected: requires the user's tap-approval. Give the user the spreadsheet's link and the whole comment in your message before asking: the card names the spreadsheet by its title only, and may cut a long comment. Replies and resolving go through add_comment_reply and resolve_comment_thread, with the commentId the result gives. Nothing is written unless the spreadsheet still has current_title and is not in the bin. The result has status "done", the new thread's commentId, tab and cell; outside says who can open the spreadsheet when people outside the organisation can. An error that begins "Not done:" wrote nothing. One that begins "Not confirmed:" may have added it: read the comments (read_file_content with includeComments) before trying again, or the comment may be there twice."""
    with _app._nothing_sent():
        row, column = sheets.cell(cell)
        _app._signin.require()
        await _app._titled(spreadsheetId, current_title, NOTHING_WRITTEN)
        sheet_id = await _tab_id(spreadsheetId, tab)
    comment = {"content": content, "coordinate": {"sheetId": sheet_id, "rowIndex": row, "columnIndex": column}}
    written = await _app._call_write("update_spreadsheet", {"spreadsheetId": spreadsheetId,
                                                            "requests": [{"insertComment": comment}]},
                                     service="sheets", judge=_comment_saved)
    return await _app._finish(written, what="Writing the comment", target_id=spreadsheetId,
                              show=lambda receipt: {"commentId": _thread_id(receipt), "tab": tab, "cell": cell},
                              look=_app.LOOK_AT_COMMENTS)


_READS = (get_values, get_spreadsheet)
_WRITES = (update_values, append_values, update_formulas, insert_dimension, batch_clear_values,
           copy_sheet_to_another_spreadsheet, update_spreadsheet)


def register(app) -> None:
    """Serve the nine tools from the server module `app`, each described as Google's tool of the same name, and
    let allow_reading run the two reads; and add_sheet_comment, in its own words."""
    global _app
    _app = app
    for tool in (*_READS, *_WRITES):
        app._tool(app._google_described(tool))
    app._READERS.update({"get_values": _read_values, "get_spreadsheet": _read_workbook})
    app._tool(add_sheet_comment)
