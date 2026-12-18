"""The seven writing tools that need no tap: create_file, upload_file_revision, edit_text_file, update_file,
update_files, copy_file and trash_file.

Google's server is `Drive` (FakeGoogleMcp, which here also answers by file ID) behind the real sign-in
(`served`); the CLI is the stand-in build of tests/cli_standin.py (`Rig`). What is checked is where a write
leaves the plugin: the calls Google's server received, what the stand-in itself noted of its starts, and
the text the agent gets. One test sends the writes through Drive's real client, built from drive_config,
to the library's local stand-in for Google's server.
"""
import base64
import copy
import dataclasses
import hashlib
import inspect
import json
import mimetypes
import os
import shutil
import threading
from pathlib import Path

import anyio
import pytest
from mcp import Client
from mcp.server.mcpserver.exceptions import ToolError
from casa_google_signin import (ConfirmationRequired, GoogleMcp, GoogleQuotaExceeded, GoogleSignInNeeded,
                                GoogleToolError, GoogleUnavailable, GoogleWriteUnconfirmed)

import casa_handoff
import cli_run
import content
import outcomes
import server
from cli_builds import NO_PLATFORM
from content import NoToken
from drive_config import CONFIG
from drive_shape import FOLDER, GOOGLE_DOC, METADATA_ARGS
from file_bytes import (EMPTY_FILE_NEEDS_CLI, EMPTY_TEXT_NEEDS_CLI, FALLBACK_NOTE, FOLDER_HOLDS_NO_CONTENT,
                        GOOGLE_TYPE_NEEDS_CONVERSION, NOT_STAGED, TOOL_CALL_TEXT_DOWNLOAD_LIMIT,
                        TOOL_CALL_UPLOAD_LIMIT, UPLOAD_LIMIT_FILE, UPLOAD_LIMIT_TEXT)
from helpers import FakeGoogleMcp, run, without_help
from outcomes import CHECK_LINE, TWIN_LINE, WRONG_TYPE, NotConfirmed, NotDone
from test_file_bytes import ERR, OUT, Rig, flags, no_build, no_folder, standin, takes

# The library's own fake Google MCP server (a real local endpoint) and its stand-in grant.
from signin.test_signin_google_mcp import Grant, _servers, endpoint, google  # noqa: F401

HERE = Path(__file__).parent
T = CONFIG.texts
MAX = casa_handoff.MAX_FILE_BYTES
MD, DL, PEOPLE, REV = "get_file_metadata", "download_file_content", "get_file_permissions", "upload_file_revision"
# Google's writing tools, and the plugin's seven of this task.
WRITES = ("create_file", "upload_file_revision", "update_file", "copy_file", "trash_file", "share_file")
SEVEN = ("create_file", "upload_file_revision", "edit_text_file", "update_file", "update_files", "copy_file",
         "trash_file")
SIX = tuple(tool for tool in SEVEN if tool != "update_files")
TWINS = ("create_file", "copy_file")
WHAT = {"create_file": "Creating the file", "upload_file_revision": "Replacing the file's content",
        "edit_text_file": "Editing the file's text", "update_file": "Updating the file",
        "copy_file": "Copying the file", "trash_file": "Moving the file to the bin"}
BY_CLI, BY_CALL = "by the CLI", "by tool call"
ROUTES = [BY_CLI, BY_CALL]
NOT_STARTED = "Google's file-transfer program was not started."
NO_ANSWER = " Google gave no usable answer."


def recorded(name: str):
    return json.loads((HERE / "fixtures" / name).read_text())


TEXT = recorded("get_file_metadata_text.json")          # Notes.md, text/markdown, 43 bytes, nobody outside
PDF = recorded("get_file_metadata_pdf.json")
DOC = recorded("get_file_metadata_google_doc.json")
SHEET = recorded("get_file_metadata_google_sheet.json")
SHARED_OUTSIDE = recorded("get_file_metadata_shared_outside.json")
OWNED_OUTSIDE = recorded("get_file_metadata_owned_outside.json")
SHARED_FOLDER = recorded("get_file_metadata_folder_shared_outside.json")
PERSON = recorded("get_file_permissions_person.json")   # the recorded mixed list: a reader outside, the owner
LINK = recorded("get_file_permissions_link.json")
NOTES = base64.b64decode(recorded("download_file_content_text.json")["content"])
OLD = (HERE / "fixtures" / "rev_old.md").read_bytes()   # 35 bytes, the size the recorded create names
CURRENT = (HERE / "fixtures" / "rev_current.md").read_bytes()
SIX_BYTES = b"6bytes"                                   # the size the CLI's recorded create names
PDF_BYTES = b"%PDF-1.7\n" + bytes(range(256))
CREATED = recorded("create_file.json")
# The same receipt for the type a create asked for: a receipt is held to the type asked (outcomes.held_to).
KEPT_BINARY = dict(CREATED, mimeType="application/octet-stream")
PLAIN_MADE = dict(CREATED, mimeType="text/plain")
CONVERTED = recorded("create_file_converted.json")
FOLDER_MADE = recorded("create_folder.json")
UPDATED = recorded("update_file.json")
COPIED = recorded("copy_file.json")
REVISED = recorded("upload_file_revision.json")
CLI_CREATED = recorded("cli_create.json")["stdout"]
CLI_REVISED = recorded("cli_revision.json")["stdout"]
CLI_MADE = json.loads(CLI_CREATED)
CLI_STALE = recorded("cli_stale_etag.json")["stderr"]
STALE = recorded("error_stale_etag.json")["content"][0]["text"]
A, B = "ETAG-OF-VERSION-A", "ETAG-OF-VERSION-B"
EVERYONE = "jo jo@example.org (reader), operator operator@example.com (owner)"
# Every replacement token a recorded answer holds.
TOKENS = [TEXT["etag"], PDF["etag"], CREATED["etag"], CONVERTED["etag"], UPDATED["etag"], COPIED["etag"],
          REVISED["fileEtag"], CLI_MADE["etag"], json.loads(CLI_REVISED)["fileEtag"], SHARED_FOLDER["etag"]]

assert (len(NOTES), len(OLD), len(CURRENT), len(SIX_BYTES)) == (43, 35, 35, 6) and all(TOKENS)
assert CREATED["fileSize"] == "35" and CLI_MADE["fileSize"] == "6" and recorded("trash_file.json") == {}
assert STALE == "The provided etag does not match the item's current etag." and STALE in CLI_STALE
assert len({TEXT["id"], CREATED["id"], UPDATED["id"], COPIED["id"], REVISED["id"], CLI_MADE["id"]}) == 6


def plain(receipt: dict, **changed) -> dict:
    """The details Google gives of the file a receipt names: nobody outside can open it."""
    return {**copy.deepcopy(receipt), "externalityState": "NOT_EXTERNAL", "ownerName": "Operator Example", **changed}


# The folder the recorded text file, the created file and the renamed file are in.
PLAIN_FOLDER = plain(SHARED_FOLDER, id=UPDATED["parentId"], title="Notes")
assert TEXT["parentId"] == CREATED["parentId"] == UPDATED["parentId"] != SHARED_FOLDER["id"]


class Drive(FakeGoogleMcp):
    """Google's server as FakeGoogleMcp, which also answers by file: `files[id]` is what get_file_metadata
    gives for that file and `people[id]` what get_file_permissions gives (a result, an exception raised, or
    a list given in order whose last entry stays). `answers` comes first. A file it does not hold is the
    test's mistake."""

    def __init__(self):
        super().__init__()
        self.files: dict = {}
        self.people: dict = {}

    async def call(self, tool, arguments, *, confirm="none"):
        held = {MD: self.files, PEOPLE: self.people}.get(tool)
        if held is None or tool in self.answers:
            return await super().call(tool, arguments, confirm=confirm)
        self.calls.append((tool, copy.deepcopy(arguments), confirm))
        if arguments["fileId"] not in held:
            raise AssertionError(f"{tool}: no file {arguments['fileId']} is held")
        answer = held[arguments["fileId"]]
        if isinstance(answer, list):
            answer = answer.pop(0) if len(answer) > 1 else answer[0]
        if isinstance(answer, BaseException):
            raise answer
        return copy.deepcopy(answer)


@pytest.fixture
def fake():
    """Google's Drive, holding the recorded files and the files the recorded receipts name."""
    drive = Drive()
    for held in (TEXT, PDF, DOC, SHEET, plain(CREATED), plain(UPDATED), plain(COPIED), plain(CLI_MADE),
                 plain(FOLDER_MADE), PLAIN_FOLDER):
        drive.files[held["id"]] = held
    return drive


@pytest.fixture(autouse=True)
def handoff(tmp_path, monkeypatch) -> Path:
    """Casa's handoff folder."""
    root = tmp_path / "handoff"
    root.mkdir()
    monkeypatch.setenv(casa_handoff.HANDOFF_ENV, str(root))
    return root


@pytest.fixture
def rig_of(tmp_path, fake, leak_guard, monkeypatch):
    """A data folder with a build of the stand-in program, as the server's own builds and run folders.
    Made before the first tool call, which builds the file route over them."""
    made = []

    def make(**kwargs) -> Rig:
        rig = Rig(tmp_path / f"rig-{len(made)}", fake, leak_guard, **kwargs)
        monkeypatch.setattr(server, "_builds", rig.builds)
        monkeypatch.setattr(server, "_run_dirs", rig.run_dirs)
        made.append(rig)
        return rig
    return make


def routed(route: str, rig_of, **kwargs) -> Rig | None:
    """The route of a handoff upload: a build this process has seen start, or no build at all."""
    if route == BY_CALL:
        return None
    rig = rig_of(**kwargs)
    rig.known()
    return rig


def starts(rig: Rig | None) -> list:
    return rig.starts() if rig else []


def text_of(tool: str, **arguments) -> str:
    return run(getattr(server, tool), **arguments)


def done(tool: str, **arguments) -> dict:
    got = json.loads(text_of(tool, **arguments))
    assert got["status"] == "done"
    return got


def not_done(tool: str, **arguments) -> str:
    with pytest.raises(NotDone) as raised:
        text_of(tool, **arguments)
    assert str(raised.value).startswith("Not done: ")
    return str(raised.value)


def not_confirmed(tool: str, **arguments) -> str:
    with pytest.raises(NotConfirmed) as raised:
        text_of(tool, **arguments)
    assert str(raised.value).startswith("Not confirmed: ")
    return str(raised.value)


def through_the_sdk(tool: str, arguments: dict) -> dict:
    """The tool's result as Claude Code gets it: through the server, the SDK's handling of arguments included."""
    async def call():
        async with Client(server.mcp, mode="legacy") as client:
            return await client.call_tool(tool, arguments)
    result = anyio.run(call)
    assert not result.is_error, result.content
    return json.loads(result.content[0].text)


def refused_by_the_sdk(tool: str, arguments: dict) -> str:
    with pytest.raises(ToolError) as refused:
        run(server.mcp.call_tool, name=tool, arguments=arguments)
    return str(refused.value)


def sent(fake, *tools) -> list:
    """The calls of a writing tool Google received, in order."""
    return [call for call in fake.calls if call[0] in (tools or WRITES)]


def put(name: str = "Report.pdf", data: bytes = PDF_BYTES) -> str:
    """A file another plugin left in the handoff folder: its path."""
    return casa_handoff.publish("gmail", name, data=data)["path"]


def b64(data: bytes) -> str:
    return base64.b64encode(data).decode("ascii")


def bytes_of(data: bytes) -> dict:
    """Google's answer to download_file_content."""
    return {"content": b64(data), "id": TEXT["id"], "mimeType": TEXT["mimeType"], "title": TEXT["title"]}


def details_call(file_id: str) -> tuple:
    return (MD, {"fileId": file_id, **METADATA_ARGS}, "none")


def people_call(file_id: str) -> tuple:
    return (PEOPLE, {"fileId": file_id}, "none")


def as_done(receipt: dict, **more) -> dict:
    """A done result: the third-party line, the status, Google's receipt without its tokens, the plugin's own."""
    return {"content_origin": server.THIRD_PARTY, "status": "done", **content.without_tokens(receipt), **more}


def keys_of(value) -> set:
    """Every key, at any depth."""
    if isinstance(value, dict):
        return set(value) | {key for inner in value.values() for key in keys_of(inner)}
    if isinstance(value, list):
        return {key for inner in value for key in keys_of(inner)}
    return set()


def arranged(tool: str, fake) -> tuple[dict, str, dict]:
    """Arguments with which `tool` reaches its write by tool call, Google's tool it sends, and the recorded
    receipt of that tool."""
    if tool == "create_file":
        return dict(title="Draft.md", textContent=OLD.decode(), contentMimeType="text/markdown"), "create_file", CREATED
    if tool == "upload_file_revision":
        return dict(fileId=TEXT["id"], etag=A, handoff_path=put("Notes.md", CURRENT)), REV, REVISED
    if tool == "edit_text_file":
        fake.answers[DL] = bytes_of(NOTES)
        return dict(fileId=TEXT["id"], etag=A, old_text="- two\n", new_text="- 2\n"), REV, REVISED
    if tool in ("update_file", "update_files"):
        change = dict(fileId=UPDATED["id"], title="Renamed.md")
        return (change if tool == "update_file" else dict(items=[change])), "update_file", UPDATED
    if tool == "copy_file":
        return dict(fileId=TEXT["id"], title="Notes copy.md"), "copy_file", COPIED
    assert tool == "trash_file"
    return dict(fileId=TEXT["id"]), "trash_file", {}


# ── The sentences this task fixes ──────────────────────────────────────────────────────────────

def test_the_fixed_sentences():
    assert server.NO_TOKEN == ("a replacement needs the etag that came with the content it was made from;"
                               " read the file again to get one")
    assert server.NO_NEW_TEXT == ("Give new_text with old_text: the text to put in its place, or an empty text to"
                                  " delete that piece.")
    assert server.OUTSIDE_SHARED == "People outside the organisation can open this. Everyone with access: {who}."
    assert server.OUTSIDE_OWNED == ("This belongs to {owner}, outside the organisation."
                                    " Everyone with access: {who}.")
    assert server.OUTSIDE_UNKNOWN == "Who can open this could not be checked."
    assert server.TRASHED_TEXT == ("The file is in Drive's bin for 30 days. Only the user can restore it,"
                                   " in Drive.")


# ── The gate, and what the seven are served as ─────────────────────────────────────────────────

@pytest.mark.parametrize("tool", SEVEN)
def test_signed_out_a_write_is_not_done_and_nothing_leaves(served, fake, rig_of, tool):
    rig = routed(BY_CLI, rig_of)
    arguments, _, _ = arranged(tool, fake)
    assert served.erase()["erasure"] == "complete"
    assert not_done(tool, **arguments) == f"Not done: {T.require_not_connected}"
    # As the SDK hands it to the agent.
    assert refused_by_the_sdk(tool, arguments) == f"Error executing tool {tool}: Not done: {T.require_not_connected}"
    assert fake.calls == [] and rig.starts() == [] and server._google is None and server._files is None


@pytest.mark.parametrize("tool", SEVEN)
def test_a_write_asks_the_gate_before_it_asks_google(served, fake, rig_of, tool, monkeypatch):
    rig = routed(BY_CLI, rig_of)
    arguments, _, _ = arranged(tool, fake)
    monkeypatch.setattr(server._signin, "require", lambda: (_ for _ in ()).throw(ValueError("stop")))
    assert not_done(tool, **arguments) == "Not done: stop"
    assert fake.calls == [] and rig.starts() == []


NOT_OFFERED = {"writersCanShare", "downloadRestriction", "inheritedPermissionsDisabled", "pregeneratedId",
               "base64Content", "content", "mimeType", "disableConversionToGoogleType", "permissionId"}
OFFERED = {
    "create_file": {"title", "parentId", "textContent", "handoff_path", "contentMimeType", "convertToGoogleType"},
    "upload_file_revision": {"fileId", "etag", "handoff_path", "contentMimeType"},
    "edit_text_file": {"fileId", "etag", "old_text", "new_text", "append_text"},
    "update_file": {"fileId", "title", "description", "parentId", "starred", "folderColorRgb", "readOnly",
                    "readOnlyReason", "etag"},
    "update_files": {"items"},
    "copy_file": {"fileId", "title", "parentId"},
    "trash_file": {"fileId"},
}
REQUIRED = {"create_file": ["title"], "upload_file_revision": ["fileId", "etag", "handoff_path"],
            "edit_text_file": ["fileId", "etag"], "update_file": ["fileId"], "update_files": ["items"],
            "copy_file": ["fileId"], "trash_file": ["fileId"]}


@pytest.mark.parametrize("tool", SEVEN)
def test_no_write_offers_a_sharing_setting(served, fake, tool):
    schema = next(t for t in run(server.mcp.list_tools) if t.name == tool).input_schema
    assert set(schema["properties"]) == OFFERED[tool] and not NOT_OFFERED & set(schema["properties"])
    assert schema["additionalProperties"] is False and schema.get("required", []) == REQUIRED[tool]
    arguments, _, _ = arranged(tool, fake)
    for name in sorted(NOT_OFFERED):
        said = refused_by_the_sdk(tool, {**arguments, name: True})
        assert name in said and "Extra inputs are not permitted" in said
    assert fake.calls == []


@pytest.mark.parametrize("name", sorted(NOT_OFFERED | {"etag", "starred"}))
def test_a_batch_item_takes_no_setting_either(served, fake, name):
    items = [dict(fileId=UPDATED["id"], title="Renamed.md"), {"fileId": TEXT["id"], "title": "Other.md", name: True}]
    assert not_done("update_files", items=items) == f"Not done: {server.BAD_ITEM.format(at=2)}"
    assert fake.calls == []


def test_no_served_text_argument_is_read_as_json():
    """An argument typed `str | None` is parsed as JSON by the SDK before the tool sees it."""
    for tool in run(server.mcp.list_tools):
        for parameter in inspect.signature(server.TOOLS[tool.name]).parameters.values():
            assert parameter.annotation != (str | None), (tool.name, parameter.name)
    assert {name: inspect.signature(server.TOOLS[tool]).parameters[name].default
            for tool, name in (("create_file", "textContent"), ("edit_text_file", "new_text"),
                               ("update_file", "title"), ("update_file", "description"))} == {
        "textContent": None, "new_text": None, "title": None, "description": None}


def test_a_required_token_left_out_is_refused_before_the_tool(served, fake):
    for tool in ("upload_file_revision", "edit_text_file"):
        arguments, _, _ = arranged(tool, fake)
        del arguments["etag"]
        assert "etag" in refused_by_the_sdk(tool, arguments)
    assert fake.calls == []


def test_update_files_says_what_the_batch_does_not_notice(served):
    described = next(t for t in run(server.mcp.list_tools) if t.name == "update_files").description
    assert "A file shared outside on its own, in a folder that is not, is not noticed" in described
    assert "update_file reads the file itself" in described


# ── Guard 3: one of three outcomes, from the write's own answer, never repeated ────────────────

@pytest.mark.parametrize("tool", SIX)
def test_each_write_reports_one_of_three_outcomes(served, fake, tool):
    arguments, write, receipt = arranged(tool, fake)
    twin = " " + TWIN_LINE if tool in TWINS else ""
    fake.answers[write] = [copy.deepcopy(receipt), GoogleWriteUnconfirmed(T.mcp_no_answer),
                           GoogleSignInNeeded("Sign in again.")]

    got = done(tool, **arguments)
    assert {key: got[key] for key in content.without_tokens(receipt)} == content.without_tokens(receipt)
    assert next(iter(got)) == "content_origin" and len(sent(fake)) == 1

    text = not_confirmed(tool, **arguments)
    assert text == f"Not confirmed: {WHAT[tool]}.{NO_ANSWER} {CHECK_LINE}{twin}" and len(sent(fake)) == 2

    assert not_done(tool, **arguments) == f"Not done: {WHAT[tool]}. Sign in again."
    # Each write went once, to its own tool, answering Google's prompt once; no read answers one.
    assert [call[0] for call in sent(fake)] == [write] * 3
    assert all(confirm == ("once" if name in WRITES else "none") for name, _, confirm in fake.calls)


@pytest.mark.parametrize("tool, route", [("upload_file_revision", BY_CALL), ("upload_file_revision", BY_CLI),
                                         ("edit_text_file", BY_CALL)])
def test_a_replacement_names_the_callers_file_beside_the_revisions_id(served, fake, rig_of, tool, route):
    """Google's receipt for a new revision has the revision's ID as `id`: `fileId` is the file the caller named."""
    rig = routed(route, rig_of)
    arguments, write, receipt = arranged(tool, fake)
    if rig is not None:
        rig.plan(*takes(rig, CLI_REVISED))
        receipt = json.loads(CLI_REVISED)
    else:
        fake.answers[write] = copy.deepcopy(receipt)
    got = done(tool, **arguments)
    assert got["fileId"] == TEXT["id"] and got["id"] == receipt["id"] != TEXT["id"]
    assert next(iter(got)) == "content_origin"


def asked() -> ConfirmationRequired:
    return ConfirmationRequired("trash_file", {}, ["ALLOW_ONCE", "DENY"], "Google asks first.")


# What Google's client gave the write: the outcome, and what follows "<what>." in the text.
ROWS = {
    "a tool error": (lambda: GoogleToolError("File not found: x"), NotConfirmed, " Google said: File not found: x"),
    "the quota": (lambda: GoogleQuotaExceeded("Too many requests."), NotConfirmed, " Google said: Too many requests."),
    "no answer to a write": (lambda: GoogleWriteUnconfirmed("Nothing confirms it."), NotConfirmed, NO_ANSWER),
    "an answer that is not the receipt": (lambda: {"unexpected": True}, NotConfirmed, NO_ANSWER),
    "an exception nobody names": (lambda: RuntimeError("boom"), NotConfirmed, NO_ANSWER),
    "no sign-in": (lambda: GoogleSignInNeeded("Sign in again."), NotDone, " Sign in again."),
    "no attempt": (lambda: GoogleUnavailable("Google did not answer."), NotDone, " Google did not answer."),
    "a prompt not answered": (asked, NotDone, " " + outcomes._ASKED),
}


@pytest.mark.parametrize("row", list(ROWS))
@pytest.mark.parametrize("tool", SIX)
def test_a_write_that_is_not_done_for_certain_is_sent_once_and_says_which(served, fake, tool, row):
    """Guard 3 where the calls leave: whatever came back, the write went once, and "not done" is said only
    for the rows in which it was never taken."""
    arguments, write, _ = arranged(tool, fake)
    answer, kind, said = ROWS[row]
    fake.answers[write] = answer()
    with pytest.raises(kind) as raised:
        text_of(tool, **arguments)
    if kind is NotDone:
        assert str(raised.value) == f"Not done: {WHAT[tool]}.{said}"
    else:
        twin = " " + TWIN_LINE if tool in TWINS else ""
        assert str(raised.value) == f"Not confirmed: {WHAT[tool]}.{said} {CHECK_LINE}{twin}"
    assert [call[0] for call in sent(fake)] == [write]
    # Nothing is read afterwards: the outcome is the write's own answer.
    assert fake.calls[-1][0] == write


@pytest.mark.parametrize("tool", SEVEN)
def test_a_write_google_did_not_answer_is_not_confirmed_under_drives_own_configuration(
        served, fake, google, endpoint, monkeypatch, tool):  # noqa: F811
    """drive_config end to end: the list of writing tools and the switch for an unanswered write decide
    what Drive's real client raises for Google's 503, and so what the tool says. Said "not done", the
    change would be sent again."""
    config = dataclasses.replace(CONFIG, mcp=dataclasses.replace(CONFIG.mcp, url=google.url))
    client = GoogleMcp(Grant(endpoint, config), config, timeout=5.0)

    class WritesReachGoogle:
        """Reads answered by `fake`; every other call sent by Drive's real client."""

        async def call(self, name, arguments, *, confirm="none"):
            if name in (MD, DL, PEOPLE):
                return await fake.call(name, arguments, confirm=confirm)
            return await client.call(name, arguments, confirm=confirm)

    monkeypatch.setattr(server._signin, "google_mcp", lambda **_: WritesReachGoogle())
    google.fault("tools/call", "status", status=503, body=b"busy")
    arguments, write, _ = arranged(tool, fake)
    if tool == "update_files":
        got = json.loads(text_of(tool, items=[*arguments["items"], dict(fileId=TEXT["id"], title="Next.md")]))
        assert [item["status"] for item in got["items"]] == ["not confirmed", "not attempted"]
        assert got["check"] == CHECK_LINE and got["done"] == 0
    else:
        twin = " " + TWIN_LINE if tool in TWINS else ""
        assert not_confirmed(tool, **arguments) == f"Not confirmed: {WHAT[tool]}.{NO_ANSWER} {CHECK_LINE}{twin}"
    assert [request["payload"]["params"]["name"] for request in google.calls()] == [write]


# ── create_file ────────────────────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("convert", [False, True])
@pytest.mark.parametrize("how", ["a handoff file by tool call", "a handoff file by the CLI", "text"])
def test_a_file_keeps_its_type_unless_asked(served, fake, rig_of, how, convert):
    asked_for = {"convertToGoogleType": True} if convert else {}
    if how == "a handoff file by the CLI":
        rig = routed(BY_CLI, rig_of)
        rig.plan(*takes(rig, CLI_CREATED))
        got = done("create_file", title="Upload.bin", handoff_path=put("Upload.bin", SIX_BYTES), **asked_for)
        (arguments,) = rig.transfers()
        assert flags(arguments)["disableConversionToGoogleType"] == ("false" if convert else "true")
        assert sent(fake) == [] and got["became"] == "application/octet-stream"
        return
    receipt = CONVERTED if convert else CREATED
    fake.answers["create_file"] = receipt
    given = {"textContent": OLD.decode()} if how == "text" else {"handoff_path": put("Draft.md", OLD)}
    got = done("create_file", title="Draft.md", **given, contentMimeType="text/markdown", **asked_for)
    ((_, arguments, confirm),) = sent(fake)
    assert arguments["disableConversionToGoogleType"] is (not convert) and confirm == "once"
    assert got["became"] == receipt["mimeType"]
    assert got["became"] == ("application/vnd.google-apps.document" if convert else "text/markdown")


def test_a_create_from_text_is_one_call_and_says_what_the_file_became(served, fake):
    fake.answers["create_file"] = CREATED
    got = done("create_file", title="Draft.md", parentId=CREATED["parentId"], textContent=OLD.decode(),
               contentMimeType="text/markdown")
    assert got == as_done(CREATED, became="text/markdown")
    assert fake.calls == [("create_file", {"title": "Draft.md", "parentId": CREATED["parentId"],
                                           "contentMimeType": "text/markdown",
                                           "disableConversionToGoogleType": True, "textContent": OLD.decode()},
                           "once"), details_call(CREATED["id"])]


@pytest.mark.parametrize("route", ROUTES)
def test_a_create_from_a_handoff_file_says_what_was_sent(served, fake, rig_of, route):
    rig = routed(route, rig_of)
    path = put("Upload.bin", SIX_BYTES)
    if rig:
        rig.plan(*takes(rig, CLI_CREATED))
        receipt, note = CLI_MADE, {}
    else:
        receipt = dict(KEPT_BINARY, fileSize="6")
        fake.answers["create_file"] = receipt
        note = {"note": FALLBACK_NOTE.format(reason=NO_PLATFORM)}
    got = done("create_file", title="Upload.bin", parentId=CLI_MADE["parentId"], handoff_path=path)
    assert got == as_done(receipt, became=receipt["mimeType"], sha256=hashlib.sha256(SIX_BYTES).hexdigest(), **note)
    if rig:
        (arguments,) = rig.transfers()
        assert {key: value for key, value in flags(arguments).items() if key not in ("filePath", "oauth_token")} == {
            "title": "Upload.bin", "parentId": CLI_MADE["parentId"], "contentMimeType": "application/octet-stream",
            "disableConversionToGoogleType": "true"}
        assert (rig.seen / "uploaded").read_bytes() == SIX_BYTES and sent(fake) == []
    else:
        assert sent(fake) == [("create_file", {
            "title": "Upload.bin", "parentId": CLI_MADE["parentId"], "contentMimeType": "application/octet-stream",
            "disableConversionToGoogleType": True, "base64Content": b64(SIX_BYTES)}, "once")]
    assert Path(path).read_bytes() == SIX_BYTES            # the handoff file stays where it was


def test_a_create_with_no_content_makes_a_folder(served, fake):
    fake.answers["create_file"] = FOLDER_MADE
    got = done("create_file", title="Archive", parentId=FOLDER_MADE["parentId"], contentMimeType=FOLDER)
    assert got == as_done(FOLDER_MADE, became=FOLDER)
    assert sent(fake) == [("create_file", {"title": "Archive", "parentId": FOLDER_MADE["parentId"],
                                           "contentMimeType": FOLDER}, "once")]
    fake.calls.clear()
    done("create_file", title="Archive")
    assert sent(fake) == [("create_file", {"title": "Archive"}, "once")]


def test_a_create_with_no_content_is_held_to_the_type_asked_for(served, fake):
    """No content, so no size: the receipt's type is all there is to hold it to (outcomes.held_to)."""
    # A folder asked for, in any case: the folder's receipt is the folder.
    for asked in (FOLDER, "Application/Vnd.Google-Apps.FOLDER"):
        fake.answers["create_file"] = FOLDER_MADE
        assert done("create_file", title="Archive", contentMimeType=asked)["became"] == FOLDER
    # A Doc asked for: a folder's receipt is not the Doc, and nothing says the Doc was made.
    fake.calls.clear()
    fake.answers["create_file"] = FOLDER_MADE
    said = not_confirmed("create_file", title="Empty", contentMimeType=GOOGLE_DOC)
    wrong = WRONG_TYPE.format(made=FOLDER, asked=GOOGLE_DOC)
    assert said == f"Not confirmed: Creating the file. {wrong} {CHECK_LINE} {TWIN_LINE}"
    assert len(sent(fake)) == 1
    # A Doc's receipt for the Doc asked for.
    fake.answers["create_file"] = dict(CONVERTED, fileSize="1")
    assert done("create_file", title="Empty", contentMimeType=GOOGLE_DOC)["became"] == GOOGLE_DOC


def test_two_content_sources_are_refused(served, fake, rig_of):
    rig = routed(BY_CLI, rig_of)
    for text in ("some text", ""):
        said = not_done("create_file", title="Draft.md", textContent=text, handoff_path=put())
        assert said == f"Not done: {server.ONE_CONTENT}"
    assert fake.calls == [] and rig.starts() == []


def bad_path(where: str, tmp_path: Path) -> str:
    good = Path(put("Report.pdf", PDF_BYTES))
    if where == "gone":
        good.unlink()
    elif where == "expired":
        shutil.rmtree(good.parent)                          # as Casa's sweep leaves it
    elif where == "a directory":
        return str(good.parent)
    elif where == "outside the handoff folder":
        (tmp_path / "Report.pdf").write_bytes(PDF_BYTES)
        return str(tmp_path / "Report.pdf")
    elif where == "over 25 MB":
        os.truncate(good, MAX + 1)
    elif where == "not a full path":
        return "gmail/Report.pdf"
    return str(good)


@pytest.mark.parametrize("where", ["gone", "expired", "a directory", "outside the handoff folder", "over 25 MB",
                                   "not a full path"])
@pytest.mark.parametrize("tool", ["create_file", "upload_file_revision"])
def test_a_bad_handoff_path_reaches_google_never(served, fake, rig_of, tmp_path, tool, where):
    """Review Focus 4."""
    rig = routed(BY_CLI, rig_of)
    rig.plan(*takes(rig))
    path = bad_path(where, tmp_path)
    with pytest.raises(casa_handoff.HandoffError) as why:
        casa_handoff.capture(path)
    arguments = {"title": "Report.pdf"} if tool == "create_file" else {"fileId": PDF["id"], "etag": A}
    said = not_done(tool, handoff_path=path, **arguments)
    assert said == f"Not done: {why.value}" and path in said
    assert fake.calls == [] and rig.starts() == []


def test_the_handoff_file_is_read_off_the_event_loop(served, fake, monkeypatch):
    """Nothing that can wait runs on the event loop: a handoff file is up to 25 MB on a disk."""
    where = []
    real = casa_handoff.capture

    def capture(path):
        where.append(threading.get_ident())
        return real(path)
    monkeypatch.setattr(casa_handoff, "capture", capture)
    fake.answers["create_file"] = dict(KEPT_BINARY, fileSize="6")
    fake.answers[REV] = REVISED
    loop_thread = threading.get_ident()
    done("create_file", title="Upload.bin", handoff_path=put("Upload.bin", SIX_BYTES))
    done(REV, fileId=TEXT["id"], etag=A, handoff_path=put("Notes.md", CURRENT))
    assert len(where) == 2 and loop_thread not in where


@pytest.mark.parametrize("route", ROUTES)
def test_an_omitted_content_type_is_settled_before_the_upload(served, fake, rig_of, route):
    rig = routed(route, rig_of)
    fake.answers["create_file"] = dict(CREATED, fileSize="6")
    fake.answers[REV] = REVISED

    def type_sent(tool: str, receipt: str, **arguments) -> str:
        """The content type that left with the one upload this call made."""
        fake.calls.clear()
        if rig:
            rig.plan(*takes(rig, receipt))
            before = len(rig.transfers())
        done(tool, **arguments)
        if rig:
            assert len(rig.transfers()) == before + 1 and sent(fake) == []
            return flags(rig.transfers()[-1])["contentMimeType"]
        ((_, call, _),) = sent(fake)
        return call["contentMimeType"]

    def created(name: str, kind: str, **more) -> str:
        """The type sent for a create Google answers with a receipt of type `kind`, the type expected."""
        fake.answers["create_file"] = dict(CREATED, fileSize="6", mimeType=kind)
        receipt = json.dumps({**CLI_MADE, "mimeType": kind}, indent=2)
        return type_sent("create_file", receipt, title="Kept title.txt", handoff_path=put(name, SIX_BYTES), **more)

    # From the handoff file's own name, by Python's built-in table and the plugin's few more; never from the title.
    assert created("Report.pdf", "application/pdf") == "application/pdf"
    assert created("Picture.PNG", "image/png") == "image/png"
    # Types Python's table does not have.
    office = "application/vnd.openxmlformats-officedocument."
    assert created("GUIDE.md", "text/markdown") == "text/markdown"
    assert created("Notes.MARKDOWN", "text/markdown") == "text/markdown"
    assert created("Letter.docx", office + "wordprocessingml.document") == office + "wordprocessingml.document"
    assert created("Data.zzz9", "application/octet-stream") == "application/octet-stream"
    assert created("NoSuffix", "application/octet-stream") == "application/octet-stream"
    # Compressed: not the type of what is inside.
    assert created("Table.csv.gz", "application/octet-stream") == "application/octet-stream"
    assert created("Report.pdf", "application/x-own", contentMimeType="application/x-own") == "application/x-own"
    # A revision: the file's own type, whatever the handoff file is called.
    revised = dict(fileId=TEXT["id"], etag=A, handoff_path=put("Report.pdf", CURRENT))
    assert type_sent(REV, CLI_REVISED, **revised) == "text/markdown"
    assert type_sent(REV, CLI_REVISED, **revised, contentMimeType="text/plain") == "text/plain"


def test_the_common_types_pythons_table_lacks_are_known_by_name():
    office, open_document = "application/vnd.openxmlformats-officedocument.", "application/vnd.oasis.opendocument."
    assert {name: server._type_by_name("A file." + name) for name in (
        "md", "markdown", "docx", "xlsx", "pptx", "odt", "ods", "odp", "webp")} == {
        "md": "text/markdown", "markdown": "text/markdown",
        "docx": office + "wordprocessingml.document", "xlsx": office + "spreadsheetml.sheet",
        "pptx": office + "presentationml.presentation", "odt": open_document + "text",
        "ods": open_document + "spreadsheet", "odp": open_document + "presentation", "webp": "image/webp"}
    # Compressed: not the type of what is inside.
    assert server._type_by_name("GUIDE.md.gz") == "application/octet-stream"
    # A name that could be read as a web address is a file name all the same.
    assert server._type_by_name("Re: GUIDE.md#1.gz") == "application/octet-stream"
    assert server._type_by_name("Re: which one?.docx") == office + "wordprocessingml.document"


def test_the_content_type_never_comes_from_the_machines_own_table(served, fake, tmp_path, monkeypatch):
    """A machine's /etc/mime.types differs from the next one's; Python's built-in table does not."""
    table = tmp_path / "mime.types"
    table.write_text("application/x-of-this-machine zzz9\n")
    for name in ("knownfiles", "inited", "_db", "types_map", "common_types", "encodings_map", "suffix_map"):
        monkeypatch.setattr(mimetypes, name, getattr(mimetypes, name))      # put back afterwards
    mimetypes.knownfiles, mimetypes.inited, mimetypes._db = [str(table)], False, None
    assert mimetypes.guess_type("Data.zzz9")[0] == "application/x-of-this-machine"
    fake.answers["create_file"] = dict(KEPT_BINARY, fileSize="6")
    done("create_file", title="Data.zzz9", handoff_path=put("Data.zzz9", SIX_BYTES))
    ((_, arguments, _),) = sent(fake)
    assert arguments["contentMimeType"] == "application/octet-stream"


def test_text_given_inline_is_plain_text_unless_said(served, fake):
    fake.answers["create_file"] = [PLAIN_MADE, CREATED]
    done("create_file", title="Draft.txt", textContent=OLD.decode())
    done("create_file", title="Draft.md", textContent=OLD.decode(), contentMimeType="text/markdown")
    assert [call[1]["contentMimeType"] for call in sent(fake)] == ["text/plain", "text/markdown"]


def test_text_that_looks_like_json_is_kept_as_text(served, fake):
    """Through the served tools, the SDK's handling of arguments included."""
    for text in ("null", "{}", "[]", "12", "true", '"quoted"', '{"a": 1}'):
        fake.calls.clear()
        size = len(text.encode())
        fake.answers["create_file"] = [dict(PLAIN_MADE, fileSize=str(size)), dict(PLAIN_MADE, fileSize=str(size + 1))]
        assert through_the_sdk("create_file", {"title": "Value.json", "textContent": text})["status"] == "done"
        # The receipt's size is compared with the bytes of that text: one more is not this file.
        said = refused_by_the_sdk("create_file", {"title": "Value.json", "textContent": text})
        assert f"The file's size reads {size + 1} bytes and {size} were sent." in said
        assert [call[1]["textContent"] for call in sent(fake)] == [text, text]

        fake.calls.clear()
        fake.answers["update_file"] = UPDATED
        through_the_sdk("update_file", {"fileId": UPDATED["id"], "description": text})
        through_the_sdk("update_file", {"fileId": UPDATED["id"], "title": text})
        assert [call[1] for call in sent(fake)] == [{"fileId": UPDATED["id"], "description": text},
                                                    {"fileId": UPDATED["id"], "title": text}]

        fake.calls.clear()
        fake.answers[DL] = bytes_of(NOTES)
        fake.answers[REV] = REVISED
        through_the_sdk("edit_text_file", {"fileId": TEXT["id"], "etag": A, "old_text": "- two\n", "new_text": text})
        ((_, arguments, _),) = sent(fake)
        assert base64.b64decode(arguments["base64Content"]) == NOTES.replace(b"- two\n", text.encode())


def test_an_inline_create_is_sized_in_bytes(served, fake):
    letter = chr(233)                                       # one character, two bytes
    fake.answers["create_file"] = [dict(PLAIN_MADE, fileSize="2"), dict(PLAIN_MADE, fileSize="1")]
    assert done("create_file", title="E.txt", textContent=letter)["became"] == "text/plain"
    assert len(sent(fake)) == 1
    said = not_confirmed("create_file", title="E.txt", textContent=letter)
    assert said == (f"Not confirmed: Creating the file. The file's size reads 1 bytes and 2 were sent."
                    f" {CHECK_LINE} {TWIN_LINE}")
    assert [call[1]["textContent"] for call in sent(fake)] == [letter, letter]


@pytest.mark.parametrize("how", ["text", "a handoff file by tool call", "a handoff file by the CLI"])
def test_an_empty_create_is_done(served, fake, rig_of, how):
    """Review Focus 5: the receipt's size 0 equals the 0 bytes sent."""
    empty = dict(CREATED, fileSize="0")
    if how == "a handoff file by the CLI":
        rig = routed(BY_CLI, rig_of)
        rig.plan(*takes(rig, json.dumps(dict(CLI_MADE, fileSize="0"))))
        got = done("create_file", title="Empty.bin", handoff_path=put("Empty.bin", b""))
        assert (rig.seen / "uploaded").read_bytes() == b"" and len(rig.transfers()) == 1 and sent(fake) == []
    elif how == "text":
        # Google's tool call refuses empty content for anything but its own types (seen live): the CLI carries it.
        rig = routed(BY_CLI, rig_of)
        rig.plan(*takes(rig, json.dumps(dict(CLI_MADE, fileSize="0", mimeType="text/plain"))))
        got = done("create_file", title="Empty.txt", textContent="")
        assert (rig.seen / "uploaded").read_bytes() == b"" and len(rig.transfers()) == 1 and sent(fake) == []
        assert flags(rig.transfers()[0])["contentMimeType"] == "text/plain"
        assert got["became"] == "text/plain" and "sha256" not in got and "note" not in got
    else:
        # Only of Google's own types does its tool call take empty content.
        fake.answers["create_file"] = dict(CONVERTED, fileSize="0")
        got = done("create_file", title="Empty", handoff_path=put("Empty.bin", b""), contentMimeType=GOOGLE_DOC)
        ((_, arguments, _),) = sent(fake)
        assert arguments["base64Content"] == "" and "textContent" not in arguments
    assert got["fileSize"] == "0"
    if "handoff" in how:
        assert got["sha256"] == hashlib.sha256(b"").hexdigest()


def test_an_empty_text_without_the_cli_is_not_done_before_anything_is_sent(served, fake, rig_of):
    no_build(rig_of, NO_PLATFORM)
    said = not_done("create_file", title="Empty.txt", textContent="")
    assert said == f"Not done: Creating the file. {EMPTY_TEXT_NEEDS_CLI.format(reason=NO_PLATFORM)}"
    assert sent(fake) == []
    # An empty handoff file the same, in words for a file.
    said = not_done("create_file", title="Empty.bin", handoff_path=put("Empty.bin", b""))
    assert said == f"Not done: Creating the file. {EMPTY_FILE_NEEDS_CLI.format(reason=NO_PLATFORM)}"
    assert sent(fake) == []
    # Of a Google type, empty text goes by tool call as before.
    fake.answers["create_file"] = dict(CONVERTED, fileSize="0")
    assert done("create_file", title="Empty", textContent="", contentMimeType=GOOGLE_DOC)["fileSize"] == "0"
    ((_, arguments, _),) = sent(fake)
    assert (arguments["textContent"], arguments["contentMimeType"]) == ("", GOOGLE_DOC)
    # Google makes the Doc, and its receipt names its own size, not the 0 bytes sent (seen live).
    fake.calls.clear()
    fake.answers["create_file"] = dict(CONVERTED, fileSize="1")
    got = done("create_file", title="empty-doc", textContent="", contentMimeType=GOOGLE_DOC)
    assert (got["fileSize"], got["became"]) == ("1", GOOGLE_DOC)
    # Content of a Google type: Google refuses it (seen live); it converts content into a Google file.
    fake.calls.clear()
    for given in ({"textContent": "Hello from Casa"}, {"handoff_path": put("Notes.md", OLD)}):
        for convert in (False, True):
            said = not_done("create_file", title="Hello", contentMimeType=GOOGLE_DOC, convertToGoogleType=convert,
                            **given)
            assert said == f"Not done: Creating the file. {GOOGLE_TYPE_NEEDS_CONVERSION}"
    assert sent(fake) == []
    # A folder holds no content: refused before anything is written.
    fake.calls.clear()
    for given in ({"textContent": "x"}, {"handoff_path": put("Notes.md", OLD)}, {"handoff_path": put("E.bin", b"")}):
        said = not_done("create_file", title="Archive", contentMimeType=FOLDER, **given)
        assert said == f"Not done: Creating the file. {FOLDER_HOLDS_NO_CONTENT}"
    assert sent(fake) == []
    # Some text still goes by tool call.
    fake.calls.clear()
    fake.answers["create_file"] = dict(PLAIN_MADE, fileSize="1")
    assert done("create_file", title="Empty.txt", textContent=" ")["fileSize"] == "1"
    ((_, arguments, _),) = sent(fake)
    assert arguments["textContent"] == " "


@pytest.mark.parametrize("how", ["text", "a handoff file by tool call", "a handoff file by the CLI"])
def test_a_create_whose_receipt_names_another_size_is_not_confirmed(served, fake, rig_of, how):
    said = ("Not confirmed: Creating the file. The file's size reads {named} bytes and 35 were sent."
            f" {CHECK_LINE} {TWIN_LINE}")
    if how == "a handoff file by the CLI":
        rig = routed(BY_CLI, rig_of)
        rig.plan(*takes(rig, CLI_CREATED))                  # names 6 bytes
        assert not_confirmed("create_file", title="Draft.bin", handoff_path=put("Draft.bin", OLD)) == said.format(named=6)
        assert len(rig.transfers()) == 1 and sent(fake) == []
        # Asked to convert, the receipt still names the binary it was sent as, and 6 of its 35 bytes.
        assert not_confirmed("create_file", title="Draft.bin", handoff_path=put("Draft.bin", OLD),
                             convertToGoogleType=True) == said.format(named=6)
        assert len(rig.transfers()) == 2 and sent(fake) == []
        return
    given = {"textContent": OLD.decode()} if how == "text" else {"handoff_path": put("Draft.md", OLD)}
    given["contentMimeType"] = "text/markdown"      # the type the recorded receipt names
    fake.answers["create_file"] = [dict(CREATED, fileSize="34"),
                                   {key: CREATED[key] for key in CREATED if key != "fileSize"},
                                   dict(CREATED, fileSize="34")]
    assert not_confirmed("create_file", title="Draft.md", **given) == said.format(named=34)
    assert not_confirmed("create_file", title="Draft.md", **given).startswith("Not confirmed: Creating the file.")
    assert len(sent(fake)) == 2 and fake.calls[-1][0] == "create_file"
    # Asked to convert, the receipt names the type the file was sent as: kept, and one byte short.
    assert not_confirmed("create_file", title="Draft.md", **given, convertToGoogleType=True) == said.format(named=34)
    assert len(sent(fake)) == 3 and fake.calls[-1][0] == "create_file"


# What Google answers to a create of 35 bytes it was asked to convert: (its receipt, the words when not done).
ASKED_TO_CONVERT = {
    "it became a Google file": (CONVERTED, None),
    "kept as it was, at the size sent": (KEPT_BINARY, None),
    "kept as it was, at another size": (dict(KEPT_BINARY, fileSize="6"),
                                         "The file's size reads 6 bytes and 35 were sent."),
    "kept as it was, and no size is named": ({key: KEPT_BINARY[key] for key in KEPT_BINARY if key != "fileSize"},
                                              "Google's receipt names no readable size; 35 bytes were sent."),
}


@pytest.mark.parametrize("how", ["text", "a handoff file by tool call", "a handoff file by the CLI"])
@pytest.mark.parametrize("answer", list(ASKED_TO_CONVERT))
def test_a_create_asked_to_convert_is_held_to_its_size_unless_it_became_a_google_file(served, fake, rig_of, how, answer):
    """Guard 3 (the gate on Tasks 11 to 15, round 1). Google converts only a type it has a Google type for;
    a file it kept as it was sent is as many bytes as were sent, whatever was asked."""
    receipt, words = ASKED_TO_CONVERT[answer]
    assert CONVERTED["mimeType"] == "application/vnd.google-apps.document" and CONVERTED["fileSize"] == "1"
    by_cli = how == "a handoff file by the CLI"
    rig = routed(BY_CLI if by_cli else BY_CALL, rig_of)
    if by_cli:
        rig.plan(*takes(rig, json.dumps(receipt, indent=2)))
    else:
        fake.answers["create_file"] = [receipt]
    # Both ask for application/octet-stream: the receipt kept as it was names that type.
    given = ({"textContent": OLD.decode(), "contentMimeType": "application/octet-stream"} if how == "text"
             else {"handoff_path": put("Upload.bin", OLD)})
    arguments = dict(title="Upload.bin", **given, convertToGoogleType=True)
    if words is None:
        got = done("create_file", **arguments)
        assert got["became"] == receipt["mimeType"] and got["id"] == receipt["id"]
    else:
        assert not_confirmed("create_file", **arguments) == (
            f"Not confirmed: Creating the file. {words} {CHECK_LINE} {TWIN_LINE}")
    # One write, by the one route, and it asked for the conversion.
    if by_cli:
        (started,) = rig.transfers()
        assert flags(started)["disableConversionToGoogleType"] == "false" and sent(fake) == []
        assert (rig.seen / "uploaded").read_bytes() == OLD
    else:
        ((_, sent_arguments, confirm),) = sent(fake)
        assert sent_arguments["disableConversionToGoogleType"] is False and confirm == "once" and starts(rig) == []


@pytest.mark.parametrize("how", ["text", "a handoff file by tool call", "a handoff file by the CLI"])
def test_a_create_not_asked_to_convert_that_became_a_google_file_is_not_confirmed(served, fake, rig_of, how):
    by_cli = how == "a handoff file by the CLI"
    rig = routed(BY_CLI if by_cli else BY_CALL, rig_of)
    if by_cli:
        rig.plan(*takes(rig, json.dumps(CONVERTED, indent=2)))
    else:
        fake.answers["create_file"] = [CONVERTED]
    given = {"textContent": OLD.decode()} if how == "text" else {"handoff_path": put("Upload.bin", OLD)}
    wrong = WRONG_TYPE.format(made=CONVERTED["mimeType"],
                              asked="text/plain" if how == "text" else "application/octet-stream")
    assert not_confirmed("create_file", title="Upload.bin", **given) == (
        f"Not confirmed: Creating the file. {wrong} {CHECK_LINE} {TWIN_LINE}")
    assert len(rig.transfers()) == 1 and sent(fake) == [] if by_cli else len(sent(fake)) == 1


# ── Details that describe another file (the gate on Tasks 11 to 15, round 1) ──────────────────

WRONG_FILE = "Google's answer about {fileId} described another file, so nothing was done."


def test_the_sentence_for_details_of_another_file():
    assert server.WRONG_FILE == WRONG_FILE


@pytest.mark.parametrize("route", ROUTES)
@pytest.mark.parametrize("tool", ["upload_file_revision", "edit_text_file"])
def test_a_replacement_whose_details_describe_another_file_is_not_done(served, fake, rig_of, route, tool):
    """Report.pdf's content is to be replaced, and Google's details describe Notes.md: nothing is sent."""
    rig = routed(route, rig_of)
    if rig:
        rig.plan(*takes(rig, CLI_REVISED))
    fake.answers[MD] = TEXT                                 # Notes.md's details, whatever file is asked about
    fake.answers[DL] = bytes_of(NOTES)
    fake.answers[REV] = REVISED
    assert PDF["id"] != TEXT["id"]
    if tool == "upload_file_revision":
        arguments = dict(fileId=PDF["id"], etag=A, handoff_path=put("Notes.md", CURRENT))
    else:
        arguments = dict(fileId=PDF["id"], etag=A, old_text="- two\n", new_text="- 2\n")
    said = not_done(tool, **arguments)
    assert said == f"Not done: {WRONG_FILE.format(fileId=PDF['id'])}"
    assert said == "Not done: Google's answer about 16EM8OIU4GZCFJcYFkNC8R4Mo0ctnhgQr described another file, so nothing was done."
    # The details were asked for, and nothing after: no write, no read of the bytes, no start.
    assert fake.calls == [details_call(PDF["id"])] and sent(fake) == [] and starts(rig) == []
    assert TEXT["etag"] not in said


@pytest.mark.parametrize("tool", SIX)
def test_a_look_afterwards_that_describes_another_file_leaves_the_write_done(served, fake, tool):
    arguments, write, receipt = arranged(tool, fake)
    fake.answers[write] = receipt
    target = receipt["id"] if tool in TWINS else arguments["fileId"]
    other = dict(SHARED_OUTSIDE)                            # another file, which people outside can open
    assert other["id"] != target and other["externalityState"] == "SHARED_EXTERNALLY"
    before = [fake.files[target]] if tool in ("upload_file_revision", "edit_text_file") else []
    fake.files[target] = [*before, other]
    fake.people[target] = PERSON
    got = done(tool, **arguments)
    # Nothing of the other file is said of this one: not who can open it, only that it could not be checked.
    assert got["outside"] == server.OUTSIDE_UNKNOWN and len(sent(fake)) == 1
    assert people_call(target) not in fake.calls and people_call(other["id"]) not in fake.calls


# ── What file_bytes refuses or cannot start is not done, under its words ───────────────────────

def test_content_over_the_tool_calls_limit_is_not_done(served, fake):
    size = TOOL_CALL_UPLOAD_LIMIT + 1
    path = put("Big.bin", b"\0" * size)
    by_file = UPLOAD_LIMIT_FILE.format(size=size, reason=NO_PLATFORM)
    by_text = UPLOAD_LIMIT_TEXT.format(size=size)
    assert not_done("create_file", title="Big.bin", handoff_path=path) == f"Not done: Creating the file. {by_file}"
    assert not_done(REV, fileId=PDF["id"], etag=A, handoff_path=path) == (
        f"Not done: Replacing the file's content. {by_file}")
    assert not_done("create_file", title="Big.txt", textContent="a" * size) == f"Not done: Creating the file. {by_text}"
    # An edit whose result is over the limit, from a file that is under it.
    fake.answers[DL] = bytes_of(NOTES)
    said = not_done("edit_text_file", fileId=TEXT["id"], etag=A, append_text="a" * TOOL_CALL_UPLOAD_LIMIT)
    assert said == f"Not done: Editing the file's text. {UPLOAD_LIMIT_TEXT.format(size=TOOL_CALL_UPLOAD_LIMIT + 43)}"
    assert sent(fake) == []


@pytest.mark.parametrize("tool", ["create_file", "upload_file_revision"])
@pytest.mark.parametrize("fails", ["the staging", "the start", "a value the runner refuses"])
def test_an_upload_the_cli_never_started_is_not_done_and_goes_nowhere_else(served, fake, rig_of, monkeypatch, tool,
                                                                         fails):
    if fails == "the staging":
        rig = routed(BY_CLI, rig_of)
        monkeypatch.setattr(rig.run_dirs, "new", no_folder)
        words = NOT_STAGED.format(error="OSError: No space left on device")
    else:
        rig = routed(BY_CLI, rig_of, **({"build": standin("/no/such/interpreter")} if fails == "the start" else {}))
        words = NOT_STARTED
    rig.plan(*takes(rig))
    # An ID that would be read as an option of the program: the runner refuses to start it.
    odd = "-x" if fails == "a value the runner refuses" else ""
    fake.files["-x"] = dict(TEXT, id="-x")
    arguments = (dict(title="Upload.bin", parentId=odd, handoff_path=put("Upload.bin", SIX_BYTES))
                 if tool == "create_file"
                 else dict(fileId=odd or TEXT["id"], etag=A, handoff_path=put("Notes.md", CURRENT)))
    assert not_done(tool, **arguments) == f"Not done: {WHAT[tool]}. {words}"
    assert rig.starts() == [] and sent(fake) == []


@pytest.mark.parametrize("tool", ["create_file", "upload_file_revision"])
def test_an_upload_by_the_cli_reports_one_of_three_outcomes(served, fake, rig_of, tool):
    """Guard 3 on the other route: the program is started once per call, and what it ends as never goes
    to the tool call."""
    rig = routed(BY_CLI, rig_of)
    twin = " " + TWIN_LINE if tool in TWINS else ""
    program = "Google's file-transfer program said:"

    def call():
        return (dict(title="Upload.bin", handoff_path=put("Upload.bin", SIX_BYTES)) if tool == "create_file"
                else dict(fileId=TEXT["id"], etag=A, handoff_path=put("Notes.md", CURRENT)))

    rig.plan(*takes(rig, CLI_CREATED if tool == "create_file" else CLI_REVISED))
    assert "note" not in done(tool, **call())
    rig.plan(["write", ERR, "Error: it broke\n"], ["exit", 1])
    said = f"Not confirmed: {WHAT[tool]}. {program} Error: it broke\n {CHECK_LINE}{twin}"
    assert not_confirmed(tool, **call()) == said
    rig.plan(["write", OUT, "not a receipt"])
    assert not_confirmed(tool, **call()) == f"Not confirmed: {WHAT[tool]}.{NO_ANSWER} {CHECK_LINE}{twin}"
    rig.plan(["exit", 3])
    assert not_confirmed(tool, **call()) == f"Not confirmed: {WHAT[tool]}.{NO_ANSWER} {CHECK_LINE}{twin}"
    assert len(rig.transfers()) == 4 and sent(fake) == []


@pytest.mark.parametrize("tool", ["create_file", "upload_file_revision"])
def test_a_receipt_from_a_run_that_never_became_the_program_is_not_done(served, fake, rig_of, monkeypatch, tmp_path,
                                                                      tool):
    """Guard 3: done needs the launcher's word that Google's program took the process over. A launcher that
    prints the recorded receipt and ends well by itself is not Google's answer, and nothing is sent again."""
    rig = routed(BY_CLI, rig_of)
    receipt = CLI_CREATED if tool == "create_file" else CLI_REVISED
    other = tmp_path / "launcher.py"
    other.write_text(f"import sys\nsys.stdout.write({receipt!r})\n")
    monkeypatch.setattr(cli_run, "LAUNCHER", other)
    arguments = (dict(title="Upload.bin", handoff_path=put("Upload.bin", SIX_BYTES)) if tool == "create_file"
                 else dict(fileId=TEXT["id"], etag=A, handoff_path=put("Notes.md", CURRENT)))
    twin = " " + TWIN_LINE if tool in TWINS else ""
    assert not_confirmed(tool, **arguments) == f"Not confirmed: {WHAT[tool]}.{NO_ANSWER} {CHECK_LINE}{twin}"
    assert rig.starts() == [] and sent(fake) == []


# ── Guard 2: the caller's token, and no token handed out ───────────────────────────────────────

@pytest.mark.parametrize("route", ROUTES)
def test_a_revision_needs_the_callers_token(served, fake, rig_of, route):
    rig = routed(route, rig_of)
    if rig:
        rig.plan(*takes(rig, CLI_REVISED))
    fake.answers[REV] = REVISED
    path = put("Notes.md", CURRENT)
    assert not_done(REV, fileId=TEXT["id"], etag="", handoff_path=path) == f"Not done: {server.NO_TOKEN}"
    assert fake.calls == [] and starts(rig) == []
    # With the token the content came with, it is sent, once, carrying that token.
    got = done(REV, fileId=TEXT["id"], etag=A, handoff_path=path)
    if rig:
        (arguments,) = rig.transfers()
        assert [argument for argument in arguments if argument.startswith("--etag")] == [f"--etag={A}"]
        assert (rig.seen / "uploaded").read_bytes() == CURRENT and sent(fake) == []
        assert got == as_done(json.loads(CLI_REVISED), fileId=TEXT["id"])
    else:
        assert sent(fake) == [(REV, {"fileId": TEXT["id"], "etag": A, "contentMimeType": "text/markdown",
                                     "base64Content": b64(CURRENT)}, "once")]
        assert got == as_done(REVISED, fileId=TEXT["id"], note=FALLBACK_NOTE.format(reason=NO_PLATFORM))


@pytest.mark.parametrize("meta", [DOC, SHEET, plain(FOLDER_MADE)], ids=["a Google Doc", "a Google Sheet", "a folder"])
@pytest.mark.parametrize("route", ROUTES)
def test_a_google_file_takes_no_revision(served, fake, rig_of, route, meta):
    rig = routed(route, rig_of)
    if rig:
        rig.plan(*takes(rig, CLI_REVISED))
    said = not_done(REV, fileId=meta["id"], etag=A, handoff_path=put("Report.pdf"))
    assert said == f"Not done: {server.NOT_REPLACEABLE.format(mime_type=meta['mimeType'])}"
    assert fake.calls == [details_call(meta["id"])] and starts(rig) == []


@pytest.mark.parametrize("fails", [GoogleUnavailable("Google did not answer."), asked(), {"text": "not data"}],
                         ids=["no answer", "Google asks first", "an answer that is not data"])
def test_a_revision_whose_file_cannot_be_read_first_is_not_done(served, fake, rig_of, fails):
    rig = routed(BY_CLI, rig_of)
    rig.plan(*takes(rig, CLI_REVISED))
    fake.files[TEXT["id"]] = fails
    why = str(fails) if isinstance(fails, Exception) else server.UNREADABLE.format(tool=MD)
    assert not_done(REV, fileId=TEXT["id"], etag=A, handoff_path=put("Notes.md", CURRENT)) == f"Not done: {why}"
    assert fake.calls == [details_call(TEXT["id"])] and rig.starts() == []


def test_edit_text_file_sends_the_callers_token_not_the_fresh_one(served, fake, rig_of):
    rig = routed(BY_CLI, rig_of)                            # a build is there: an edit still goes by tool call
    fake.files[TEXT["id"]] = dict(TEXT, etag=B)
    fake.answers[DL] = bytes_of(NOTES)
    fake.answers[REV] = REVISED
    edit = dict(fileId=TEXT["id"], old_text="- two\n", new_text="- 2\n")
    assert not_done("edit_text_file", etag="", **edit) == f"Not done: {server.NO_TOKEN}"
    assert fake.calls == [] and rig.starts() == []

    got = done("edit_text_file", etag=A, **edit)
    assert got == as_done(REVISED, fileId=TEXT["id"])
    assert fake.calls[:3] == [details_call(TEXT["id"]), (DL, {"fileId": TEXT["id"]}, "none"),
                              (REV, {"fileId": TEXT["id"], "etag": A, "contentMimeType": "text/markdown",
                                     "base64Content": b64(NOTES.replace(b"- two\n", b"- 2\n"))}, "once")]
    assert B not in json.dumps(fake.calls) and len(sent(fake)) == 1 and rig.starts() == []


@pytest.mark.parametrize("route", ROUTES)
def test_a_handoff_revision_carries_the_callers_token_on_both_routes(served, fake, rig_of, route):
    """The caller read version A; the file is at B by now. What leaves carries A's token, so Google refuses."""
    rig = routed(route, rig_of)
    fake.files[TEXT["id"]] = dict(TEXT, etag=B)
    call = dict(fileId=TEXT["id"], etag=A, handoff_path=put("Notes.md", CURRENT))
    if rig:
        rig.plan(["write", ERR, CLI_STALE], ["exit", 1])
        said = not_confirmed(REV, **call)
        (arguments,) = rig.transfers()
        assert [argument for argument in arguments if argument.startswith("--etag")] == [f"--etag={A}"]
        assert flags(arguments)["fileId"] == TEXT["id"] and rig.starts() == [arguments] and sent(fake) == []
        assert said == (f"Not confirmed: Replacing the file's content. Google's file-transfer program said:"
                        f" {without_help(CLI_STALE)} {CHECK_LINE}")
    else:
        fake.answers[REV] = GoogleToolError(STALE)
        said = not_confirmed(REV, **call)
        assert sent(fake) == [(REV, {"fileId": TEXT["id"], "etag": A, "contentMimeType": "text/markdown",
                                     "base64Content": b64(CURRENT)}, "once")]
        assert said == f"Not confirmed: Replacing the file's content. Google said: {STALE} {CHECK_LINE}"
    assert B not in json.dumps([fake.calls, starts(rig)]) and B not in said and STALE in said


def a_done_write(name: str, fake, rig_of) -> str:
    """The text of a write that is done, on the recorded receipt of its tool."""
    tool = name.split()[0]
    if name.endswith(BY_CLI):
        rig = routed(BY_CLI, rig_of)
        rig.plan(*takes(rig, CLI_CREATED if tool == "create_file" else CLI_REVISED))
        arguments = (dict(title="Upload.bin", handoff_path=put("Upload.bin", SIX_BYTES)) if tool == "create_file"
                     else dict(fileId=TEXT["id"], etag=A, handoff_path=put("Notes.md", CURRENT)))
    else:
        arguments, write, receipt = arranged(tool, fake)
        fake.answers[write] = receipt
    return text_of(tool, **arguments)


@pytest.mark.parametrize("name", [*SEVEN, f"create_file {BY_CLI}", f"upload_file_revision {BY_CLI}"])
@pytest.mark.parametrize("shared", [False, True], ids=["nobody outside", "shared outside"])
def test_a_done_write_hands_out_no_token(served, fake, rig_of, name, shared):
    if shared:
        for file_id, held in fake.files.items():
            fake.files[file_id] = dict(held, externalityState="SHARED_EXTERNALLY")
            fake.people[file_id] = PERSON
    text = a_done_write(name, fake, rig_of)
    got = json.loads(text)
    assert not keys_of(got) & {"etag", "fileEtag"} and not [token for token in TOKENS + [A] if token in text]
    assert '"etag"' not in text and '"fileEtag"' not in text
    assert ("outside" in got or "shared_places" in got) is shared


def test_a_token_nested_in_a_receipt_is_not_handed_out_either(served, fake):
    fake.answers["update_file"] = dict(UPDATED, parent={"id": UPDATED["parentId"], "etag": "NESTED-TOKEN-1"},
                                       revisions=[{"id": REVISED["id"], "fileEtag": "NESTED-TOKEN-2"}])
    text = text_of("update_file", fileId=UPDATED["id"], starred=True)
    assert json.loads(text) == as_done(UPDATED, parent={"id": UPDATED["parentId"]}, revisions=[{"id": REVISED["id"]}])
    assert "NESTED-TOKEN" not in text and not keys_of(json.loads(text)) & {"etag", "fileEtag"}


# ── edit_text_file ─────────────────────────────────────────────────────────────────────────────

GOOD_EDIT = dict(old_text="- two\n", new_text="- 2\n")
TOO_LARGE = TOOL_CALL_TEXT_DOWNLOAD_LIMIT + 1
# name: (the file's details; the bytes its download gives, the exception it raises, or None when none may be
# asked for; the edit; the reason)
REFUSED_EDITS = {
    "a Google Doc": (DOC, None, GOOD_EDIT, lambda: server.NOT_A_TEXT_FILE.format(mime_type=DOC["mimeType"])),
    "a PDF": (PDF, None, GOOD_EDIT, lambda: server.NOT_A_TEXT_FILE.format(mime_type="application/pdf")),
    "a short download": (TEXT, NOTES[:-1], GOOD_EDIT, NoToken.SHORT),
    "a download longer than reported": (TEXT, NOTES + b"\n", GOOD_EDIT, NoToken.SHORT),
    "no size reported": ({key: TEXT[key] for key in TEXT if key != "fileSize"}, NOTES, GOOD_EDIT,
                         NoToken.SIZE_UNKNOWN),
    "a file that is not UTF-8": (dict(TEXT, fileSize="4"), b"\xff\xfeab", dict(old_text="a", new_text="b"),
                                 NoToken.NOT_UTF8),
    "old_text twice": (TEXT, NOTES, dict(old_text="- ", new_text="* "), content.OLD_TEXT_REPEATED.format(places=2)),
    "aa in aaa": (dict(TEXT, fileSize="3"), b"aaa", dict(old_text="aa", new_text="b"),
                  content.OLD_TEXT_REPEATED.format(places=2)),
    "old_text not there": (TEXT, NOTES, dict(old_text="- three\n", new_text="- 3\n"), content.OLD_TEXT_ABSENT),
    "more than a tool call downloads": (dict(TEXT, fileSize=str(TOO_LARGE)), None, GOOD_EDIT,
                                        server.TEXT_TOO_LARGE.format(size=TOO_LARGE)),
    "the byte read not answered": (TEXT, GoogleUnavailable("Google did not answer."), GOOD_EDIT,
                                   "Google did not answer."),
    "Google asking before the byte read": (TEXT, asked(), GOOD_EDIT, "Google asks first."),
}


@pytest.mark.parametrize("case", list(REFUSED_EDITS))
def test_edit_text_file_uploads_nothing_when_refused(served, fake, case):
    meta, data, edit, why = REFUSED_EDITS[case]
    why = why() if callable(why) else why
    fake.files[meta["id"]] = meta
    fake.answers[REV] = REVISED
    if data is not None:
        fake.answers[DL] = bytes_of(data) if isinstance(data, bytes) else data
    assert not_done("edit_text_file", fileId=meta["id"], etag=A, **edit) == f"Not done: {why}"
    read = [(DL, {"fileId": meta["id"]}, "none")] if data is not None else []
    assert fake.calls == [details_call(meta["id"]), *read]


@pytest.mark.parametrize("edit, why", [
    (dict(old_text="- two\n"), "NO_NEW_TEXT"),
    (dict(old_text="- two\n", append_text="- three\n"), "ONE_EDIT"),
    (dict(old_text="- two\n", new_text="- 2\n", append_text="- three\n"), "ONE_EDIT"),
    (dict(new_text="- 2\n", append_text="- three\n"), "ONE_EDIT"),
    (dict(new_text="", append_text="- three\n"), "ONE_EDIT"),
    (dict(), "ONE_EDIT"),
    (dict(new_text="- 2\n"), "OLD_TEXT_EMPTY"),
    (dict(new_text=""), "OLD_TEXT_EMPTY"),
], ids=["old_text alone", "old_text and append_text", "all three", "new_text and append_text",
        "an empty new_text and append_text", "nothing", "new_text alone", "an empty new_text alone"])
def test_edit_text_file_uploads_nothing_when_it_is_not_one_change(served, fake, rig_of, edit, why):
    """Refused before any call: no read, no upload, no start."""
    rig = routed(BY_CLI, rig_of)
    fake.answers[DL] = bytes_of(NOTES)
    fake.answers[REV] = REVISED
    sentence = content.OLD_TEXT_EMPTY if why == "OLD_TEXT_EMPTY" else getattr(server, why)
    assert not_done("edit_text_file", fileId=TEXT["id"], etag=A, **edit) == f"Not done: {sentence}"
    assert fake.calls == [] and rig.starts() == []
    if edit == dict(old_text="- two\n"):
        # With new_text given empty, the same call deletes the piece and is done.
        assert done("edit_text_file", fileId=TEXT["id"], etag=A, **edit, new_text="") == as_done(REVISED, fileId=TEXT["id"])
        ((_, arguments, _),) = sent(fake)
        assert base64.b64decode(arguments["base64Content"]) == NOTES.replace(b"- two\n", b"") != NOTES


@pytest.mark.parametrize("fails", [GoogleUnavailable("Google did not answer."), asked()],
                         ids=["no answer", "Google asks first"])
@pytest.mark.parametrize("read", [MD, DL])
def test_edit_text_file_uploads_nothing_when_a_read_fails(served, fake, read, fails):
    fake.answers[DL] = bytes_of(NOTES)
    fake.answers[REV] = REVISED
    fake.answers[read] = fails
    assert not_done("edit_text_file", fileId=TEXT["id"], etag=A, **GOOD_EDIT) == f"Not done: {fails}"
    assert sent(fake) == [] and fake.calls[-1][0] == read and all(call[2] == "none" for call in fake.calls)


def test_an_edit_uploads_exactly_the_new_texts_bytes(served, fake):
    """No newline or byte-order-mark handling between the file's bytes and the upload."""
    before = b"\xef\xbb\xbfone\r\ntwo\rthree\n\n" + ("caf" + chr(233) + " " + chr(0x1F600)).encode()
    fake.files[TEXT["id"]] = dict(TEXT, fileSize=str(len(before)), mimeType="application/json")
    fake.answers[DL] = bytes_of(before)
    fake.answers[REV] = REVISED
    done("edit_text_file", fileId=TEXT["id"], etag=A, old_text="two\r", new_text="2\r\n")
    done("edit_text_file", fileId=TEXT["id"], etag=A, append_text="\r\nend")
    assert [(base64.b64decode(call[1]["base64Content"]), call[1]["contentMimeType"]) for call in sent(fake)] == [
        (before.replace(b"two\r", b"2\r\n"), "application/json"), (before + b"\r\nend", "application/json")]


class Kept(Drive):
    """Google's server keeping one text file as Google does: a revision is taken only with the file's
    current token, and the file then has a new one."""

    def __init__(self, data: bytes):
        super().__init__()
        self.data, self.version = data, 1

    def token(self) -> str:
        return f"ETAG-OF-VERSION-{self.version}"

    async def call(self, tool, arguments, *, confirm="none"):
        self.calls.append((tool, copy.deepcopy(arguments), confirm))
        if tool == MD:
            return dict(TEXT, fileSize=str(len(self.data)), etag=self.token())
        if tool == DL:
            return bytes_of(self.data)
        assert tool == REV
        if arguments["etag"] != self.token():
            raise GoogleToolError(STALE)
        self.data = base64.b64decode(arguments["base64Content"])
        self.version += 1
        return dict(REVISED, fileEtag=self.token())


@pytest.mark.parametrize("change", [dict(old_text="- two\n", new_text="- two\n- three\n"),
                                    dict(append_text="- three\n")], ids=["a replacement", "an addition"])
def test_the_same_edit_twice_applies_once(served, monkeypatch, change):
    drive = Kept(NOTES)
    monkeypatch.setattr(server._signin, "google_mcp", lambda **_: drive)
    call = dict(fileId=TEXT["id"], etag=drive.token(), **change)
    done("edit_text_file", **call)
    said = not_confirmed("edit_text_file", **call)
    assert said == f"Not confirmed: Editing the file's text. Google said: {STALE} {CHECK_LINE}"
    assert drive.data == NOTES + b"- three\n" and drive.version == 2
    assert [arguments["etag"] for _, arguments, _ in sent(drive)] == ["ETAG-OF-VERSION-1"] * 2


# ── update_file, copy_file, trash_file ─────────────────────────────────────────────────────────

@pytest.mark.parametrize("given, sent_as", [
    (dict(title="Renamed.md"), dict(title="Renamed.md")),
    (dict(description=""), dict(description="")),                           # an empty description clears it
    (dict(parentId=SHARED_FOLDER["id"]), dict(parentId=SHARED_FOLDER["id"])),
    (dict(starred=False), dict(starred=False)),
    (dict(readOnly=True, readOnlyReason="Signed"), dict(readOnly=True, readOnlyReason="Signed")),
    (dict(folderColorRgb="#4986e7"), dict(folderColorRgb="#4986e7")),
    (dict(title="Renamed.md", etag=A), dict(title="Renamed.md", etag=A)),
    (dict(title="Renamed.md", description="About", parentId="", folderColorRgb="", readOnlyReason="", etag=""),
     dict(title="Renamed.md", description="About")),
])
def test_update_file_sends_only_what_was_given(served, fake, given, sent_as):
    fake.answers["update_file"] = UPDATED
    assert done("update_file", fileId=UPDATED["id"], **given) == as_done(UPDATED)
    assert fake.calls == [("update_file", {"fileId": UPDATED["id"], **sent_as}, "once"), details_call(UPDATED["id"])]


@pytest.mark.parametrize("given", [dict(), dict(etag=A), dict(parentId="", folderColorRgb="")])
def test_an_update_with_no_change_is_refused(served, fake, given):
    assert not_done("update_file", fileId=UPDATED["id"], **given) == f"Not done: {server.NO_CHANGE}"
    assert fake.calls == []


def test_the_status_is_the_plugins_never_a_field_of_the_receipt(served, fake):
    fake.answers["update_file"] = dict(UPDATED, status="pending")
    fake.answers["trash_file"] = {}
    assert done("update_file", fileId=UPDATED["id"], starred=True) == as_done(UPDATED)
    fake.answers["update_file"] = GoogleToolError("File not found: x")
    with pytest.raises(NotConfirmed):
        text_of("update_file", fileId=UPDATED["id"], starred=True)


def test_copy_file_sends_what_was_given_and_reads_the_copy(served, fake):
    fake.answers["copy_file"] = COPIED
    assert done("copy_file", fileId=TEXT["id"]) == as_done(COPIED)
    assert done("copy_file", fileId=TEXT["id"], title="Notes copy.md", parentId=COPIED["parentId"]) == as_done(COPIED)
    assert fake.calls == [
        ("copy_file", {"fileId": TEXT["id"]}, "once"), details_call(COPIED["id"]),
        ("copy_file", {"fileId": TEXT["id"], "title": "Notes copy.md", "parentId": COPIED["parentId"]}, "once"),
        details_call(COPIED["id"])]


def test_trash_says_where_it_went_and_who_can_restore(served, fake):
    fake.answers["trash_file"] = {}
    got = done("trash_file", fileId=TEXT["id"])
    assert got == as_done({}, note="The file is in Drive's bin for 30 days. Only the user can restore it, in Drive.")
    assert fake.calls == [("trash_file", {"fileId": TEXT["id"]}, "once"), details_call(TEXT["id"])]


# ── After a write: who can open it ─────────────────────────────────────────────────────────────

def test_a_write_into_a_shared_place_says_who_can_open_it(served, fake):
    fake.answers["update_file"] = UPDATED
    target = UPDATED["id"]

    def outside(details: dict, people) -> str | None:
        fake.calls.clear()
        fake.files[target], fake.people[target] = plain(UPDATED, **details), people
        return done("update_file", fileId=target, starred=True).get("outside")

    # The recorded mixed list: both are named as having access, neither is called an outsider.
    assert outside(dict(externalityState="SHARED_EXTERNALLY"), PERSON) == (
        "People outside the organisation can open this. Everyone with access:"
        " jo jo@example.org (reader), operator operator@example.com (owner).")
    assert fake.calls[1:] == [details_call(target), people_call(target)]
    assert outside(dict(externalityState="SHARED_EXTERNALLY"), LINK) == (
        "People outside the organisation can open this. Everyone with access:"
        " anyone with the link (reader), operator operator@example.com (owner).")
    assert outside(dict(externalityState="OWNED_EXTERNALLY", ownerName="sam"), PERSON) == (
        f"This belongs to sam, outside the organisation. Everyone with access: {EVERYONE}.")
    assert fake.calls[1:] == [details_call(target), people_call(target)]
    # Owned outside, and Google does not say by whom: no sentence about an owner without a name.
    for nobody in (None, ""):
        assert outside(dict(externalityState="OWNED_EXTERNALLY", ownerName=nobody), PERSON) == (
            "Who can open this could not be checked.")
    # Nobody outside can open it, or Google does not say: nothing is said and the people are not asked for.
    # Google's other two states (made by somebody outside, no organisation to be outside of) open it to nobody.
    for state in ("NOT_EXTERNAL", "EXTERNALITY_STATE_UNSPECIFIED", "CREATOR_EXTERNAL", "NOT_APPLICABLE", None):
        assert outside(dict(externalityState=state), PERSON) is None
        assert fake.calls[1:] == [details_call(target)]


@pytest.mark.parametrize("tool", SIX)
def test_a_write_into_a_shared_place_says_who_can_open_it_at_the_file_it_touched(served, fake, tool):
    """The new file for a create and a copy (never the source); the caller's file for the rest (a revision's
    receipt names the revision, not the file)."""
    arguments, write, receipt = arranged(tool, fake)
    fake.answers[write] = receipt
    target = receipt["id"] if tool in TWINS else arguments["fileId"]
    assert target != REVISED["id"] and (tool != "copy_file" or target != arguments["fileId"])
    for file_id in fake.files:
        fake.people[file_id] = LINK                         # anyone's, were it asked about
    fake.files[target] = dict(fake.files[target], externalityState="SHARED_EXTERNALLY")
    fake.people[target] = PERSON
    got = done(tool, **arguments)
    assert got["outside"] == server.OUTSIDE_SHARED.format(who=EVERYONE)
    after = fake.calls[fake.calls.index(sent(fake)[0]) + 1:]
    assert after == [details_call(target), people_call(target)]


# What the look after the write meets: (the details read, the people read); None for the file as it is, shared
# outside. Google's own errors are a ValueError; the last three are not (an AttributeError and a TypeError from
# reading the list, and an error of any other kind), and they change the write no more than the others do.
FAILED_LOOKS = {
    "the details": (lambda: GoogleUnavailable("Google did not answer."), None),
    "the people": (None, lambda: GoogleUnavailable("Google did not answer.")),
    "Google asks first": (None, asked),
    "an answer that is not data": (None, lambda: {"text": "not data"}),
    "nobody listed": (None, lambda: {"permissions": []}),
    "an entry that is not an object": (None, lambda: {"permissions": [5]}),
    "no list of people": (None, lambda: {"permissions": None}),
    "the details read breaks": (lambda: RuntimeError("broken"), None),
}


@pytest.mark.parametrize("fails", list(FAILED_LOOKS))
@pytest.mark.parametrize("tool", SIX)
def test_a_failed_look_afterwards_leaves_the_write_done(served, fake, tool, fails):
    details, people = FAILED_LOOKS[fails]
    arguments, write, receipt = arranged(tool, fake)
    fake.answers[write] = receipt
    target = receipt["id"] if tool in TWINS else arguments["fileId"]
    shared = dict(fake.files[target], externalityState="SHARED_EXTERNALLY")
    # The same file is read before a replacement: only the look after the write fails.
    before = [fake.files[target]] if tool in ("upload_file_revision", "edit_text_file") else []
    fake.files[target] = [*before, details() if details else shared]
    fake.people[target] = people() if people else PERSON
    got = done(tool, **arguments)
    assert got == as_done(receipt, **{key: got[key] for key in ("became", "fileId", "note") if key in got},
                          outside="Who can open this could not be checked.")
    assert len(sent(fake)) == 1


# ── update_files ───────────────────────────────────────────────────────────────────────────────

def batch(count: int) -> list[dict]:
    return [dict(fileId=f"1file{at}", title=f"Name {at}.md") for at in range(1, count + 1)]


def statuses(got: dict) -> list[str]:
    return [item["status"] for item in got["items"]]


def test_update_files_goes_on_after_words_and_stops_without_them(served, fake):
    def ran(answers: list, count: int) -> tuple[dict, str]:
        fake.calls.clear()
        fake.answers["update_file"] = list(answers)
        text = text_of("update_files", items=batch(count))
        return json.loads(text), text

    got, text = ran([UPDATED, GoogleToolError("File not found: 1file2"), UPDATED,
                     GoogleWriteUnconfirmed("Nothing confirms it."), UPDATED], 5)
    assert statuses(got) == ["done", "not confirmed", "done", "not confirmed", "not attempted"]
    assert got["items"] == [
        {"fileId": "1file1", "status": "done"},
        {"fileId": "1file2", "status": "not confirmed", "words": "File not found: 1file2"},
        {"fileId": "1file3", "status": "done"},
        {"fileId": "1file4", "status": "not confirmed"},
        {"fileId": "1file5", "status": "not attempted"}]
    assert (got["done"], got["stopped"]) == (2, True)
    assert sent(fake) == [("update_file", {"fileId": f"1file{at}", "title": f"Name {at}.md"}, "once")
                          for at in range(1, 5)]
    assert got["check"] == CHECK_LINE and text.count(CHECK_LINE) == 1 and TWIN_LINE not in text
    assert list(got)[:2] == ["content_origin", "items"]

    # No unconfirmed item: no line.
    got, text = ran([UPDATED, UPDATED], 2)
    assert statuses(got) == ["done", "done"] and (got["done"], got["stopped"]) == (2, False)
    assert "check" not in got and CHECK_LINE not in text and len(sent(fake)) == 2

    got, _ = ran([UPDATED, GoogleQuotaExceeded("Too many requests."), UPDATED], 3)
    assert statuses(got) == ["done", "not confirmed", "not attempted"] and len(sent(fake)) == 2
    assert got["items"][1]["words"] == "Too many requests." and got["check"] == CHECK_LINE and got["stopped"] is True

    got, _ = ran([{}, UPDATED], 2)
    assert statuses(got) == ["not confirmed", "not attempted"] and len(sent(fake)) == 1 and got["done"] == 0

    got, _ = ran([{"text": json.dumps(UPDATED)}, UPDATED], 2)
    assert statuses(got) == ["done", "done"] and len(sent(fake)) == 2 and "check" not in got

    got, text = ran([GoogleUnavailable("Google did not answer."), UPDATED], 2)
    assert statuses(got) == ["not done", "not attempted"] and len(sent(fake)) == 1
    assert got["items"][0]["words"] == "Google did not answer." and "check" not in got and CHECK_LINE not in text

    # Google asked and was not answered: nothing was done to this item, and the next is tried.
    got, _ = ran([asked(), UPDATED], 2)
    assert statuses(got) == ["not done", "done"] and got["items"][0]["words"] == outcomes._ASKED
    assert (got["done"], got["stopped"]) == (1, False) and len(sent(fake)) == 2

    # The last item unanswered: nothing was left untried.
    got, _ = ran([UPDATED, RuntimeError("boom")], 2)
    assert statuses(got) == ["done", "not confirmed"] and got["stopped"] is False and got["check"] == CHECK_LINE


def test_a_batch_item_sends_its_changes_and_no_token(served, fake):
    fake.answers["update_file"] = UPDATED
    items = [dict(fileId="1file1", title="Name.md", description="", parentId=SHARED_FOLDER["id"]),
             dict(fileId="1file2", description="About"), dict(fileId="1file3", parentId=CREATED["parentId"]),
             dict(fileId="1file4", title="Other.md", parentId="")]
    fake.files[SHARED_FOLDER["id"]] = plain(SHARED_FOLDER)
    fake.files[CREATED["parentId"]] = plain(SHARED_FOLDER, id=CREATED["parentId"])
    assert statuses(json.loads(text_of("update_files", items=items))) == ["done"] * 4
    as_sent = (*items[:3], dict(fileId="1file4", title="Other.md"))
    assert sent(fake) == [("update_file", item, "once") for item in as_sent]


def test_a_batch_locks_and_unlocks_files_alongside_other_changes(served, fake):
    fake.answers["update_file"] = {key: UPDATED[key] for key in UPDATED if key != "parentId"}
    items = [*batch(1), dict(fileId="1file2", readOnly=True),
             dict(fileId="1file3", readOnly=True, readOnlyReason=" Signed "),
             dict(fileId="1file4", readOnly=False), dict(fileId="1file5", title="Other.md", readOnly=True),
             dict(fileId="1file6", readOnly=True, readOnlyReason="")]
    got = json.loads(text_of("update_files", items=items))
    assert fake.calls == [("update_file", item, "once") for item in
                          (*items[:-1], dict(fileId="1file6", readOnly=True))]
    # As JSON booleans: in Python 1 == True, so the equality above would not tell.
    assert [type(arguments["readOnly"]) for _, arguments, _ in fake.calls[1:]] == [bool] * 5
    assert got == {"content_origin": server.THIRD_PARTY,
                   "items": [{"fileId": item["fileId"], "status": "done"} for item in items],
                   "done": 6, "stopped": False}


@pytest.mark.parametrize("changes", [
    dict(readOnly="true"), dict(readOnly=1), dict(readOnlyReason="Signed"),
    dict(readOnly=False, readOnlyReason="Signed"), dict(readOnly=True, readOnlyReason=7),
    dict(readOnly=False, readOnlyReason=""),
])
def test_a_bad_lock_or_unlock_stops_the_batch_before_the_first_call(served, fake, changes):
    items = [*batch(1), dict(fileId="1file2", **changes)]
    assert not_done("update_files", items=items) == (
        "Not done: Item 2 is not a change update_files makes: an item is a fileId with at least one of title,"
        " description, parentId (each a text) and readOnly (true or false), and nothing else but a"
        " readOnlyReason (a text) next to readOnly true.")
    assert fake.calls == []


@pytest.mark.parametrize("items, why", [
    ([], "BATCH_SIZE:0"),
    (batch(51), "BATCH_SIZE:51"),
    ([*batch(2), dict(title="Name.md")], "BAD_ITEM:3"),
    ([*batch(2), dict(fileId="", title="Name.md")], "BAD_ITEM:3"),
    ([*batch(2), dict(fileId=7, title="Name.md")], "BAD_ITEM:3"),
    ([dict(fileId="1file1"), *batch(2)], "BAD_ITEM:1"),
    ([dict(fileId="1file1", parentId=""), *batch(2)], "BAD_ITEM:1"),
    ([*batch(1), dict(fileId="1file2", title=None)], "BAD_ITEM:2"),
    ([*batch(1), dict(fileId="1file2", description=["About"])], "BAD_ITEM:2"),
    ([*batch(1), dict(fileId="1file2", title="Name.md", etag=A)], "BAD_ITEM:2"),
    ([*batch(49), dict(fileId="1file50", title="Name.md", starred=True)], "BAD_ITEM:50"),
], ids=["no items", "51 items", "no fileId", "an empty fileId", "a fileId that is not text", "no change",
        "an empty parentId alone", "a title that is null", "a description that is a list", "an etag",
        "a setting on the last of fifty"])
def test_a_batch_is_checked_whole_before_the_first_call(served, fake, items, why):
    name, number = why.split(":")
    sentence = (server.BATCH_SIZE.format(count=number) if name == "BATCH_SIZE"
                else server.BAD_ITEM.format(at=number))
    fake.answers["update_file"] = UPDATED
    assert not_done("update_files", items=items) == f"Not done: {sentence}"
    assert fake.calls == []


def test_fifty_items_are_a_batch(served, fake):
    fake.answers["update_file"] = {key: UPDATED[key] for key in UPDATED if key != "parentId"}
    got = json.loads(text_of("update_files", items=batch(50)))
    assert (got["done"], got["stopped"], len(sent(fake))) == (50, False, 50) and "shared_places" not in got
    assert fake.calls == sent(fake)                         # a receipt that names no folder: nothing to look at


def test_a_batch_move_into_a_shared_place_says_so_once(served, fake):
    shared, plain_folder = SHARED_FOLDER["id"], UPDATED["parentId"]
    fake.files[shared] = SHARED_FOLDER
    fake.files[plain_folder] = plain(SHARED_FOLDER, id=plain_folder)
    fake.people[shared] = PERSON
    moved = [dict(fileId=f"1file{at}", parentId=shared) for at in (1, 2, 3)]
    renamed = dict(fileId=UPDATED["id"], title="Renamed.md")        # its receipt names the folder it is in

    def ran(items: list, answers: list) -> dict:
        fake.calls.clear()
        fake.answers["update_file"] = list(answers)
        return json.loads(text_of("update_files", items=items))

    here = dict(UPDATED, parentId=shared)
    # The folder an item was moved to is the one the call named, whatever the receipt names: no folder, or
    # another one (shared outside too, were it looked at).
    elsewhere = "1elsewhere"
    fake.files[elsewhere], fake.people[elsewhere] = dict(SHARED_FOLDER, id=elsewhere), LINK
    unplaced = {key: UPDATED[key] for key in UPDATED if key != "parentId"}
    got = ran([*moved, renamed], [dict(UPDATED, parentId=elsewhere), unplaced, unplaced, UPDATED])
    assert got["shared_places"] == [{"parentId": shared, "outside": server.OUTSIDE_SHARED.format(who=EVERYONE)}]
    assert (got["done"], statuses(got)) == (4, ["done"] * 4)
    # Two looks at folders, after the last write; none at a file.
    assert fake.calls[4:] == [details_call(shared), people_call(shared), details_call(plain_folder)]
    assert not keys_of(got) & {"etag", "fileEtag"}

    # One description changed where it is, in a folder shared outside.
    got = ran([dict(fileId=UPDATED["id"], description="About")], [here])
    assert got["shared_places"] == [{"parentId": shared, "outside": server.OUTSIDE_SHARED.format(who=EVERYONE)}]
    assert fake.calls[1:] == [details_call(shared), people_call(shared)]

    # The people cannot be read: said, and every item is still done.
    fake.people[shared] = GoogleUnavailable("Google did not answer.")
    got = ran([*moved, renamed], [here, unplaced, here, UPDATED])
    assert got["shared_places"] == [{"parentId": shared, "outside": "Who can open this could not be checked."}]
    assert (got["done"], statuses(got), got["stopped"]) == (4, ["done"] * 4, False) and "check" not in got

    # A move that is not done is no reason to look at the folder.
    fake.people[shared] = PERSON
    got = ran([moved[0], renamed], [GoogleToolError("File not found: 1file1"), UPDATED])
    assert "shared_places" not in got and fake.calls[2:] == [details_call(plain_folder)]
