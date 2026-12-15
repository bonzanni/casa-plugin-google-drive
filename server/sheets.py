"""The rules that keep Google Sheets from losing data with a success receipt, and the shapes of its results: pure
functions (Sheets design 2 to 4).

Sheets reads what the value tools send as if it were typed, so text that would lose characters with no sign of it is
refused before sending: digits with a leading zero, and text that begins with +. Text sent as a formula that does not
begin with = would be stored as a plain value, with a success receipt. Values and formulas do not go through the raw
edit tool, whose cell kinds empty every cell they cover and give no value for.

A read gives at most LIMIT characters of the text served, the third-party line `server._marked` puts first
included (ROOM): a range is cut to whole rows and says where to read on, a workbook is not shown at all and says how
to narrow the request. Results are served as JSON with characters as they are, escaped all when one cell holds what
UTF-8 cannot carry (content.as_json), and counted in the form served."""
import json
import re

import content
import outcomes
import raw_edits

LIMIT = 24_000
# What `server._marked` adds in front of a result: `"content_origin": `, the third-party line as JSON, and `, `.
ROOM = 160

VALUES_CHANGE = ("Google Sheets would change this text as if it were typed (a leading zero is dropped, a leading +"
                 " makes a formula): {places}. To keep the text put an apostrophe in front of it, or send a number, or"
                 " for a formula start with =. Nothing was sent.")
NOT_FORMULAS = ("A formula starts with =, and these do not: {places}. Google would store them as plain values and"
                " report success. Use update_values for values; an empty text clears a cell and null leaves it as it"
                " is. Nothing was sent.")
PLACE = "Row {row}, column {column} ({value})"
NAMED_PLACES = 10
MORE_ROWS = "The range goes on: read {next_range} for the rest."
ONE_ROW_TOO_LONG = ("The first row of this range is too long to show here. Ask for fewer columns, or for that row"
                    " alone: {one_row}. A cell too long to come even by itself comes only with the whole sheet:"
                    " download_file as CSV or XLSX.")
TOO_LONG = ("Nothing is shown because the answer has {size} characters and at most {limit} fit. Ask for smaller ranges,"
            " or name fewer fields.")
VALUES_ELSEWHERE = ("Request {at} ({kind}): values and formulas go through update_values, append_values and"
                    " update_formulas; {kind} is for formats and notes here.")
EMPTIES = " It would empty every cell it covers and gives no value for."
NOTHING_SENT = " Nothing was sent."
REPLACED = "Request {at} (findReplace): {count} {places} changed."
MATCHED_NOTHING = "Request {at} (findReplace): nothing matched."
HISTORY = "What was deleted can be brought back from the spreadsheet's version history, in Sheets."
NOT_A_CELL = "Name one cell, its column's letters then its row from 1, such as B3; {a1} is not one."

DELETIONS = ("deleteSheet", "deleteDimension", "deleteRange", "deleteDuplicates", "deleteNamedRange",
             "deleteProtectedRange")
# The raw kinds that write cells, whose field mask may not cover a cell's value; the first two empty what they
# cover and give no value for.
_CELL_KINDS = {"updateCells": EMPTIES, "repeatCell": EMPTIES, "appendCells": ""}

_FIELDS = ["properties.title", "properties.locale", "sheets.properties"]
_GRID_FIELDS = ["sheets.properties.sheetId", "sheets.properties.title", "sheets.data.startRow",
                "sheets.data.startColumn", "sheets.data.rowData.values.userEnteredValue",
                "sheets.data.rowData.values.formattedValue",
                "sheets.data.rowData.values.effectiveFormat.numberFormat"]

_FIRST_CELL = re.compile(r"(\$?[A-Za-z]*\$?)([0-9]+)(.*)", re.DOTALL)
_LAST_COLUMN = re.compile(r":(\$?[A-Za-z]+)\$?[0-9]*")
_CELL = re.compile(r"\$?([A-Za-z]+)\$?([1-9][0-9]*)")


class SheetRefused(ValueError):
    """Values, formulas, edits or a cell that the plugin does not send; its text says why."""


def _refuse_places(values: list[list], wrong, text: str) -> None:
    """SheetRefused with `text` naming the first NAMED_PLACES places whose value is `wrong`, and how many more."""
    places = [PLACE.format(row=row, column=column, value=json.dumps(value, ensure_ascii=False))
              for row, cells in enumerate(values, start=1)
              for column, value in enumerate(cells, start=1) if wrong(value)]
    if places:
        named = "; ".join(places[:NAMED_PLACES])
        more = len(places) - NAMED_PLACES
        raise SheetRefused(text.format(places=named + (f" and {more} more" if more > 0 else "")))


def _would_change(value) -> bool:
    """Text Sheets would read as a number without its leading zero, or as a formula: ASCII digits only after
    spaces, more than one and the first a 0; or a + first."""
    if not isinstance(value, str):
        return False
    text = value.strip()
    leading_zero = len(text) > 1 and text.isascii() and text.isdigit() and text.startswith("0")
    return leading_zero or text.startswith("+")


def check_values(values: list[list]) -> None:
    """Refuses values that Sheets would change as if typed, naming their places; everything else passes."""
    _refuse_places(values, _would_change, VALUES_CHANGE)


def check_formulas(formulas: list[list]) -> None:
    """Refuses text that is neither empty nor starts with =; numbers, true or false and null pass as they are."""
    _refuse_places(formulas, lambda value: isinstance(value, str) and value != "" and not value.startswith("="),
                   NOT_FORMULAS)


def _served_size(result: dict) -> int:
    """The length of `result` as served behind the third-party line (content.as_json)."""
    return len(content.as_json(result)) + ROOM


def _fits(result: dict) -> bool:
    """Whether `result`, as served, is at most LIMIT."""
    return _served_size(result) <= LIMIT


def _moved_on(a1_range: str, rows: int) -> str:
    """The range with its first row `rows` further on; what comes before the last `!`, the tab, kept as it is."""
    tab, bang, cells = a1_range.rpartition("!")
    column, row, rest = _FIRST_CELL.fullmatch(cells).groups()
    return f"{tab}{bang}{column}{int(row) + rows}{rest}"


def _first_row(a1_range: str) -> str:
    """The range's first row alone: its first cell to its last column, in that row; the tab kept as it is."""
    tab, bang, cells = a1_range.rpartition("!")
    column, row, rest = _FIRST_CELL.fullmatch(cells).groups()
    last = _LAST_COLUMN.fullmatch(rest)
    return f"{tab}{bang}{column}{row}" + (f":{last[1]}{row}" if last else "")


def shown_values(answer: dict) -> dict:
    """get_values' answer within LIMIT; over it, the rows that fit whole, how many of how many, and where to read
    on. When not even the first row fits: no rows, the ways out (that row alone first), and where to read on after
    it when there are more. No `values` is no rows."""
    rows = answer.get("values", [])
    whole = {**answer, "values": rows}
    if _fits(whole):
        return whole

    def first(count: int) -> dict:
        return {**answer, "values": rows[:count], "rows_shown": count, "rows_in_range": len(rows),
                "more": MORE_ROWS.format(next_range=_moved_on(answer["range"], count))}

    # The most rows that fit: each one more makes the result longer.
    fitting, over = 0, len(rows)
    while over - fitting > 1:
        middle = (fitting + over) // 2
        fitting, over = (middle, over) if _fits(first(middle)) else (fitting, middle)
    if fitting == 0:
        after = " " + MORE_ROWS.format(next_range=_moved_on(answer["range"], 1)) if len(rows) > 1 else ""
        return {**answer, "values": [], "more": ONE_ROW_TOO_LONG.format(one_row=_first_row(answer["range"])) + after}
    return first(fitting)


def workbook_fields(include_grid: bool) -> list[str]:
    """The fields get_spreadsheet asks for when none are named: the workbook and its tabs, or per cell what was
    typed, what it shows and its number format."""
    return list(_GRID_FIELDS if include_grid else _FIELDS)


def shown_workbook(answer: dict) -> dict:
    """get_spreadsheet's `content` as it came within LIMIT; over it, only its size as it would have been served (the
    third-party line included, as LIMIT counts it) and how to narrow the request."""
    workbook = answer["content"]
    size = _served_size(workbook)
    if size <= LIMIT:
        return workbook
    return {"too_long": size, "how_to_narrow": TOO_LONG.format(size=size, limit=LIMIT)}


def _covers_value(fields: str) -> bool:
    """Whether a field mask names a cell's value, whole or in part, in any spelling Google takes."""
    return any(path.split(".")[0].strip().lower().replace("_", "") == "userenteredvalue"
               for path in fields.split(","))


def check_edits(requests: list) -> list[tuple[str, dict]]:
    """The batch as raw_edits' rule gives it; besides, an updateCells, repeatCell or appendCells whose fields cover
    userEnteredValue is refused, saying that nothing was sent."""
    pairs = raw_edits.check("sheets", requests)
    for at, (kind, edit) in enumerate(pairs, start=1):
        if kind in _CELL_KINDS and _covers_value(edit.get("fields", "")):
            raise SheetRefused(VALUES_ELSEWHERE.format(at=at, kind=kind) + _CELL_KINDS[kind] + NOTHING_SENT)
    return pairs


def _is_number(value) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _is_int(value) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _updated(content) -> bool:
    return isinstance(content, dict) and isinstance(content.get("updatedRange"), str) \
        and _is_number(content.get("updatedCells"))


def _replied(content: dict, count: int) -> bool:
    return isinstance(content.get("replies"), list) and len(content["replies"]) == count


# Per Google tool: whether the `content` of an answer whose status is success holds that write's fields.
_HOLDS = {
    "update_values": lambda content, count: _updated(content),
    "update_formulas": lambda content, count: _updated(content),
    "append_values": lambda content, count: _updated(content.get("updates")),
    "batch_clear_values": lambda content, count: isinstance(content.get("clearedRanges"), list),
    "copy_sheet_to_another_spreadsheet": lambda content, count: _is_int(content.get("sheetId"))
    and isinstance(content.get("title"), str),
    "insert_dimension": _replied,
    "update_spreadsheet": _replied,
}


def judge(write: str, count: int = 1) -> outcomes.Judge:
    """What decides whether an answer is the receipt of Google's tool `write`: its `content.status` is "success" and
    the write's fields are there; for a batch, one reply per request sent (`count`). None for a receipt, else ""."""
    holds = _HOLDS[write]

    def judged(answer) -> str | None:
        content = answer.get("content") if isinstance(answer, dict) else None
        if isinstance(content, dict) and content.get("status") == "success" and holds(content, count):
            return None
        return ""
    return judged


def receipt(answer: dict) -> dict:
    """A write's receipt as shown: the answer's `content`, without Google's `status`."""
    return {key: value for key, value in answer["content"].items() if key != "status"}


def edits_result(pairs: list[tuple[str, dict]], answer: dict) -> dict:
    """update_spreadsheet's result: Google's replies as they came, with a note per find and replace on how many
    places changed, and one on where deletions come back from."""
    replies = answer["content"]["replies"]
    notes = []
    for at, ((kind, _), reply) in enumerate(zip(pairs, replies), start=1):
        if kind == "findReplace":
            count = reply.get("findReplace", {}).get("occurrencesChanged", 0)
            notes.append(REPLACED.format(at=at, count=count, places="place" if count == 1 else "places") if count
                         else MATCHED_NOTHING.format(at=at))
    if any(kind in DELETIONS for kind, _ in pairs):
        notes.append(HISTORY)
    return {"replies": replies, **({"notes": notes} if notes else {})}


def cell(a1: str) -> tuple[int, int]:
    """One cell in A1 notation, `B3`, `b3` or `$B$3`, as its row and column counted from zero; else SheetRefused."""
    named = _CELL.fullmatch(a1)
    if named is None:
        raise SheetRefused(NOT_A_CELL.format(a1=json.dumps(a1, ensure_ascii=False)))
    letters, row = named.groups()
    column = 0
    for letter in letters.upper():
        column = column * 26 + ord(letter) - ord("A") + 1
    return int(row) - 1, column - 1
