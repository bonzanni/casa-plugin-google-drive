"""The rule for Google's raw edit tools (design 4) and describe_edits, which gives Google's text per kind (design 6)."""
import json

import pytest
from mcp.server.mcpserver.exceptions import ToolError

import raw_edits
import server
from casa_google_signin import NotConnected
from google_kinds import KINDS
from helpers import run
from test_docs_tools import DOC_ID, REVISION, sdk_error
from raw_edits import ALLOWED, INSTEAD, LEFT_OUT, NOTES, RawEditRefused, check, described



def spelled(service: str) -> str:
    """The way out for a kind the plugin does not know: the kinds there are."""
    return "The kinds are: " + ", ".join(sorted(ALLOWED[service])) + "."


NOTHING = " Nothing was sent."
FIELDS = ('name the fields you mean in fields, separated by commas. Whatever fields covers without a value is emptied,'
          ' so "*" would clear everything the request does not give.')
EXAMPLE = {"sheets": "addSheet", "docs": "insertText"}
# A kind on the list that takes fields, and one that does not, per service.
WITH_FIELDS = {"sheets": "repeatCell", "docs": "updateTextStyle"}
PLAIN = {"sheets": "addSheet", "docs": "insertText"}
NAME_THEM = 'Name the fields you mean; "*" is refused.'


def refused(service: str, requests) -> str:
    with pytest.raises(RawEditRefused) as raised:
        check(service, requests)
    assert isinstance(raised.value, ValueError)
    said = str(raised.value)
    assert said.endswith(NOTHING) and not said.endswith(NOTHING * 2)
    return said


# ── The list ────────────────────────────────────────────────────────────────────────────────────

def test_the_list_is_the_catalogue_without_what_is_left_out_in_its_order():
    assert (len(ALLOWED["sheets"]), len(ALLOWED["docs"])) == (64, 38)
    for service in ("sheets", "docs"):
        assert ALLOWED[service] == tuple(kind for kind in KINDS[service] if kind not in LEFT_OUT[service])
        assert len(LEFT_OUT[service]) == 10


def test_every_name_the_rule_uses_is_googles():
    for service in ("sheets", "docs"):
        assert LEFT_OUT[service] <= set(KINDS[service])
        assert set(INSTEAD[service]) <= LEFT_OUT[service]
        assert set(NOTES[service]) <= set(ALLOWED[service])
    assert set(raw_edits.COMMENTS) <= LEFT_OUT["sheets"] & LEFT_OUT["docs"]


def test_every_kind_left_out_says_what_to_do_instead():
    assert set(INSTEAD["sheets"]) == LEFT_OUT["sheets"] and set(INSTEAD["docs"]) == LEFT_OUT["docs"]
    assert INSTEAD["sheets"]["insertComment"] == ("Comments go through add_sheet_comment, add_comment_reply and"
                                                  " resolve_comment_thread, which ask the user first.")
    assert INSTEAD["docs"]["replaceImage"] == "Images go through add_image_to_doc, which asks the user first."
    assert INSTEAD["sheets"]["refreshDataSource"] == "Google does not give this sign-in access to data sources."


def test_the_notes_are_the_plugins():
    assert set(NOTES["sheets"]) == {"mergeCells", "textToColumns", "cutPaste", "copyPaste", "pasteData", "updateCells",
                                    "repeatCell", "appendCells"}
    assert set(NOTES["docs"]) == {"deleteTableRow", "deleteTableColumn", "updateTextStyle", "updateParagraphStyle",
                                  "createHeader", "createFooter"}
    assert NOTES["sheets"]["mergeCells"] == ("Keeps only the first cell's content in each merged cell it makes;"
                                             " the rest is lost.")
    assert NOTES["sheets"]["updateCells"] == NOTES["sheets"]["repeatCell"]
    assert NOTES["docs"]["deleteTableRow"] == "At a merged cell it deletes every row the cell spans."
    assert NOTES["docs"]["deleteTableColumn"] == "At a merged cell it deletes every column the cell spans."


# ── check ───────────────────────────────────────────────────────────────────────────────────────

def test_a_good_batch_gives_each_kind_with_its_object():
    sheet, merge = {"properties": {"title": "Q1"}}, {"range": {"sheetId": 0}, "mergeType": "MERGE_ALL"}
    assert check("sheets", [{"addSheet": sheet}, {"mergeCells": merge}]) == [("addSheet", sheet), ("mergeCells", merge)]
    text = {"text": "Hello", "location": {"index": 1}}
    assert check("docs", [{"insertText": text}]) == [("insertText", text)]


@pytest.mark.parametrize("service", ["sheets", "docs"])
def test_no_requests_is_refused(service):
    assert refused(service, []) == "Give at least one request." + NOTHING


@pytest.mark.parametrize("service", ["sheets", "docs"])
@pytest.mark.parametrize("request_", [{PLAIN["sheets"]: {}, "deleteSheet": {}}, {}, "addSheet", ["addSheet", {}], None])
def test_a_request_that_is_not_one_kind_in_an_object_is_refused(service, request_):
    example = EXAMPLE[service]
    good = {PLAIN[service]: {}}
    assert refused(service, [good, request_]) == (
        f'Request 2 must be an object with exactly one kind of edit in it, such as {{"{example}": {{...}}}}.' + NOTHING)


@pytest.mark.parametrize("service", ["sheets", "docs"])
@pytest.mark.parametrize("value", [[], "x", None, 1])
def test_a_kind_whose_value_is_not_an_object_is_refused(service, value):
    kind = PLAIN[service]
    assert refused(service, [{kind: value}]) == f"Request 1 ({kind}): its value must be an object." + NOTHING


@pytest.mark.parametrize("service", ["sheets", "docs"])
@pytest.mark.parametrize("kind", ["add_sheet", "AddSheet", "insert_text", "notAKind", "batchUpdate"])
def test_a_kind_not_on_the_list_is_refused_by_its_name(service, kind):
    assert refused(service, [{kind: {}}]) == f"Request 1: this plugin does not send {kind}. {spelled(service)}" + NOTHING


@pytest.mark.parametrize("service", ["sheets", "docs"])
def test_every_kind_left_out_is_refused_with_what_to_do_instead(service):
    for kind in LEFT_OUT[service]:
        assert refused(service, [{kind: {}}]) == (
            f"Request 1: this plugin does not send {kind}. {INSTEAD[service][kind]}" + NOTHING)


def test_a_comment_is_refused_in_both_services():
    said = refused("sheets", [{"addSheet": {}}, {"insertComment": {"content": "x", "anchor": "A1"}}])
    assert said == f"Request 2: this plugin does not send insertComment. {INSTEAD['sheets']['insertComment']}" + NOTHING
    said = refused("docs", [{"insertComment": {"content": "x"}}])
    assert said == f"Request 1: this plugin does not send insertComment. {INSTEAD['docs']['insertComment']}" + NOTHING


def test_an_unknown_kind_is_answered_with_every_kind_there_is_and_none_left_out():
    """add_sheet is a spelling Google took (recording 027); the plugin names the kinds instead."""
    for service, kind in (("sheets", "add_sheet"), ("docs", "insertPageNumber")):
        for said in (refused(service, [{kind: {}}]), str(pytest.raises(RawEditRefused, described, service, [kind]).value)):
            named = said.split("The kinds are: ", 1)[1].removesuffix(NOTHING).removesuffix(".").split(", ")
            assert named == sorted(ALLOWED[service]) and not set(named) & LEFT_OUT[service], (service, said[:60])
    assert "insertPageNumber" not in KINDS["docs"]


def test_a_kind_of_one_service_is_not_taken_by_the_other():
    assert refused("docs", [{"addSheet": {}}]) == f"Request 1: this plugin does not send addSheet. {spelled('docs')}" + NOTHING
    assert refused("sheets", [{"insertText": {}}]).startswith("Request 1: this plugin does not send insertText.")


@pytest.mark.parametrize("service", ["sheets", "docs"])
@pytest.mark.parametrize("fields", ["*", " * ", "bold,*", "textFormat.*", ["bold"], None, 1])
def test_fields_that_cover_everything_or_are_not_text_are_refused(service, fields):
    kind = WITH_FIELDS[service]
    said = refused(service, [{PLAIN[service]: {}}, {kind: {"fields": fields}}])
    assert said == f"Request 2 ({kind}): {FIELDS}" + NOTHING


@pytest.mark.parametrize("service", ["sheets", "docs"])
@pytest.mark.parametrize("fields", ["bold", "", "userEnteredFormat.textFormat.bold,link"])
def test_fields_that_name_fields_are_passed_on(service, fields):
    kind = WITH_FIELDS[service]
    assert check(service, [{kind: {"fields": fields}}]) == [(kind, {"fields": fields})]
    assert check(service, [{kind: {}}]) == [(kind, {})]


def test_fields_is_held_to_the_rule_in_any_kind():
    """fields is read in every kind, not only in the ones whose text names it."""
    assert refused("sheets", [{"addSheet": {"fields": "*"}}]).startswith("Request 1 (addSheet): name the fields")


def test_a_good_first_request_does_not_save_a_bad_second():
    with pytest.raises(RawEditRefused, match="^Request 2: this plugin does not send deleteComment"):
        check("docs", [{"insertText": {"text": "x"}}, {"deleteComment": {}}])
    with pytest.raises(RawEditRefused, match=r"^Request 3 \(repeatCell\)"):
        check("sheets", [{"addSheet": {}}, {"repeatCell": {"fields": "bold"}}, {"repeatCell": {"fields": "*"}}])


# ── described ───────────────────────────────────────────────────────────────────────────────────

def test_a_kind_with_a_note_has_it_before_googles_text():
    assert described("sheets", ["mergeCells", "addSheet"]) == {
        "mergeCells": NOTES["sheets"]["mergeCells"] + "\n\n" + KINDS["sheets"]["mergeCells"],
        "addSheet": KINDS["sheets"]["addSheet"]}


def test_a_kind_that_takes_fields_says_that_star_is_refused_after_the_note_and_before_googles_text():
    """Google's text offers "*", which check refuses."""
    assert described("sheets", ["repeatCell"])["repeatCell"] == "\n\n".join(
        (NOTES["sheets"]["repeatCell"], NAME_THEM, KINDS["sheets"]["repeatCell"]))
    assert described("docs", ["updateTableCellStyle"])["updateTableCellStyle"] == (
        NAME_THEM + "\n\n" + KINDS["docs"]["updateTableCellStyle"])
    said = 0
    for service in ("sheets", "docs"):
        for kind, text in described(service, list(ALLOWED[service])).items():
            takes_fields = "`fields`" in KINDS[service][kind]
            assert (NAME_THEM in text) == takes_fields, kind
            said += takes_fields
    assert said == 25


def test_described_refuses_a_kind_not_on_the_list_as_check_does_without_the_request():
    with pytest.raises(RawEditRefused) as raised:
        described("docs", ["insertText", "insertComment"])
    assert str(raised.value) == f"This plugin does not send insertComment. {INSTEAD['docs']['insertComment']}"
    with pytest.raises(RawEditRefused) as raised:
        described("sheets", ["add_sheet"])
    assert str(raised.value) == f"This plugin does not send add_sheet. {spelled('sheets')}"


# ── describe_edits, as served ───────────────────────────────────────────────────────────────────

def call(arguments: dict) -> str:
    result = run(server.mcp.call_tool, name="describe_edits", arguments=arguments)
    assert not result.is_error
    return result.content[0].text


def refused_by_the_sdk(arguments: dict) -> str:
    with pytest.raises(ToolError) as refused_:
        run(server.mcp.call_tool, name="describe_edits", arguments=arguments)
    return str(refused_.value)


def test_describe_edits_gives_the_note_then_googles_text(served, fakes):
    got = json.loads(call({"service": "sheets", "kinds": ["mergeCells"]}))
    assert list(got) == ["service", "kinds"] and got["service"] == "sheets"
    text = got["kinds"]["mergeCells"]
    assert text.startswith(NOTES["sheets"]["mergeCells"]) and KINDS["sheets"]["mergeCells"] in text
    got = json.loads(call({"service": "docs", "kinds": ["insertText", "deleteTableRow"]}))
    assert got["kinds"] == described("docs", ["insertText", "deleteTableRow"])
    assert all(f.calls == [] for f in fakes.values())


def test_describe_edits_works_with_no_sign_in_and_asks_nobody(served, fakes, monkeypatch):
    assert served.erase()["erasure"] == "complete"
    monkeypatch.setattr(server._signin, "require", lambda: (_ for _ in ()).throw(NotConnected("asked")))
    got = json.loads(call({"service": "docs", "kinds": ["updateTextStyle"]}))
    assert got["kinds"]["updateTextStyle"].startswith(NOTES["docs"]["updateTextStyle"])
    assert all(f.calls == [] for f in fakes.values()) and server._google is None and server._services == {}


@pytest.mark.parametrize("kinds", [[], ["addSheet"] * 11])
def test_describe_edits_takes_1_to_10_kinds(served, kinds):
    assert refused_by_the_sdk({"service": "sheets", "kinds": kinds}) == (
        "Error executing tool describe_edits: Give 1 to 10 kinds.")
    assert len(json.loads(call({"service": "sheets", "kinds": list(ALLOWED["sheets"][:10])}))["kinds"]) == 10


def test_describe_edits_refuses_a_kind_left_out(served, fakes):
    assert refused_by_the_sdk({"service": "sheets", "kinds": ["addSheet", "insertComment"]}) == (
        f"Error executing tool describe_edits: This plugin does not send insertComment."
        f" {INSTEAD['sheets']['insertComment']}")
    assert "service" in refused_by_the_sdk({"service": "drive", "kinds": ["addSheet"]})
    assert all(f.calls == [] for f in fakes.values())


def test_describe_edits_says_what_it_is():
    tool = next(t for t in run(server.mcp.list_tools) if t.name == "describe_edits")
    assert tool.description == (
        "What Google's text says about kinds of edit that update_spreadsheet (service \"sheets\") and update_doc"
        " (service \"docs\") take: their fields, and this plugin's note where a kind does more than its name says."
        " Look up a kind before its first use. Reads nothing and calls nobody.")
    assert tool.input_schema["properties"]["service"]["enum"] == ["sheets", "docs"]
    assert set(tool.input_schema["required"]) == {"service", "kinds"}


@pytest.mark.parametrize("service", ["sheets", "docs"])
def test_the_ten_longest_kinds_fit_in_one_answer(service, served):
    longest = sorted(ALLOWED[service], key=lambda kind: len(described(service, [kind])[kind]))[-10:]
    assert len(call({"service": service, "kinds": longest})) < 24_000


DOC_POST = "Comments, replies and a new text for a post go through comment_on_doc."
DOC_DELETE = ("Google lets no agent delete a comment or a reply: change its text or resolve the thread with"
              " comment_on_doc.")
DOC_SETTLE = ("Suggestions are accepted and rejected with settle_doc_suggestions; to make one, give suggest: true"
              " to replace_in_doc, add_to_doc or update_doc.")


@pytest.mark.parametrize("kind,words", [
    ("insertComment", DOC_POST), ("addCommentReply", DOC_POST), ("updateCommentPost", DOC_POST),
    ("deleteComment", DOC_DELETE), ("deleteCommentReply", DOC_DELETE),
    ("acceptSuggestion", DOC_SETTLE), ("rejectSuggestion", DOC_SETTLE),
    ("deleteSuggestion", "Google lets no agent delete a suggestion: reject it with settle_doc_suggestions.")])
def test_docs_thread_kinds_are_refused_with_the_same_advice(served, fakes, kind, words):
    error = sdk_error("update_doc", dict(documentId=DOC_ID, revision=REVISION, requests=[{kind: {}}]))
    assert error == f"Not done: Request 1: this plugin does not send {kind}. {words}{NOTHING}"
    assert refused_by_the_sdk({"service": "docs", "kinds": [kind]}) == (
        f"Error executing tool describe_edits: This plugin does not send {kind}. {words}")
    assert all(f.calls == [] for f in fakes.values())
