"""The server's side of the sign-in: its two sign-in tools, the gate in front of every Drive tool,
the runtime it builds when a sign-in comes into service and drops when it leaves, and what its
tools are served as.

The sign-in itself is the shared library's and is tested there, in `tests/signin/`. These tests
run the real library under the server's own wrappers and hooks (the `served` fixture) and check
what the server adds.
"""
import copy
import inspect
import json

import pytest
from mcp.server.mcpserver.exceptions import ToolError

import server
from casa_google_signin import NotConnected, SignIn
from drive_config import CONFIG
from file_bytes import FileBytes
from helpers import run
from outcomes import NotDone

T = CONFIG.texts
FILE_ID = "1oV-wYnhwsCqHdreCi038J7i5ELS0A1m3"

# Each Drive tool of this task, with arguments the SDK lets through.
DRIVE_CALLS = {
    "search_files": dict(query="title contains 'Report'"),
    "list_recent_files": dict(),
    "get_file_metadata": dict(fileId=FILE_ID),
    "get_file_permissions": dict(fileId=FILE_ID),
    "list_file_revisions": dict(fileId=FILE_ID),
    "list_shared_drives": dict(),
    "get_shared_drive_metadata": dict(sharedDriveId="0AAexampleDrive"),
    "get_folder_tree": dict(),
    "read_file_content": dict(fileId=FILE_ID),
    "download_file": dict(fileId=FILE_ID),
    "get_file_checksums": dict(fileIds=[FILE_ID]),
    "send_file_to_chat": dict(fileId=FILE_ID),
    "allow_reading": dict(tool="get_file_metadata", arguments={"fileId": FILE_ID}),
    # Sheets
    "get_values": dict(spreadsheetId=FILE_ID, range="A1:C5"),
    "get_spreadsheet": dict(spreadsheetId=FILE_ID),
    # Docs
    "read_doc": dict(documentId=FILE_ID),
}
SIGN_IN_TOOLS = {"setup_google_drive", "google_drive_auth_collect", "erase_google_drive", "erase_google_drive_data"}
# The tools that ask neither Google nor the sign-in.
OFFLINE = {"describe_edits"}
# Every writing tool, with arguments the SDK lets through: a stage adds its own. Behind the same gate,
# they say "Not done:" when it stops them (test_no_write_leaves_without_a_sign_in).
WRITE_CALLS = {
    "create_file": dict(title="Notes.md", textContent="text"),
    "upload_file_revision": dict(fileId=FILE_ID, etag="an-etag", handoff_path="/data/handoff/gmail/x/Notes.md"),
    "edit_text_file": dict(fileId=FILE_ID, etag="an-etag", old_text="old", new_text="new"),
    "update_file": dict(fileId=FILE_ID, title="Renamed.md"),
    "update_files": dict(items=[dict(fileId=FILE_ID, title="Renamed.md")]),
    "copy_file": dict(fileId=FILE_ID),
    "trash_file": dict(fileId=FILE_ID),
    # Sheets
    "update_values": dict(spreadsheetId=FILE_ID, range="A1", values=[["x"]]),
    "append_values": dict(spreadsheetId=FILE_ID, range="A1", values=[["x"]]),
    "update_formulas": dict(spreadsheetId=FILE_ID, range="A1", formulas=[["=1"]]),
    "insert_dimension": dict(spreadsheetId=FILE_ID, sheetId=0, dimension="ROWS", startIndex=0, endIndex=1),
    "batch_clear_values": dict(spreadsheetId=FILE_ID, ranges=["A1"]),
    "copy_sheet_to_another_spreadsheet": dict(spreadsheetId=FILE_ID, sheetId=0, destinationSpreadsheetId=FILE_ID),
    "update_spreadsheet": dict(spreadsheetId=FILE_ID, requests=[{"addSheet": {}}]),
    # Docs
    "replace_in_doc": dict(documentId=FILE_ID, replacements=[dict(old_text="old", new_text="new")]),
    "add_to_doc": dict(documentId=FILE_ID, paragraphs=[dict(text="New", style="body")], at_end=True),
    "comment_on_doc": dict(documentId=FILE_ID, comments=[dict(on_text="old", comment="Why?")]),
    "settle_doc_suggestions": dict(documentId=FILE_ID, accept=["s.1"]),
    "update_doc": dict(documentId=FILE_ID, requests=[{"insertText": {"location": {"index": 1, "tabId": "t.0"},
                                                                     "text": "x"}}], revision="rev-1"),
}
# The two sharing tools, behind Casa's tap; gated and "Not done:" in the same way: tests/test_server_sharing.py.
# And Docs' image tool, behind the tap too: tests/test_docs_tools.py.
SHARE_CALLS = {
    "share_file": dict(fileId=FILE_ID, role="reader", current_title="Notes.md", current_folder="Projects",
                       emailAddress="jo@example.org"),
    "share_file_by_link": dict(fileId=FILE_ID, role="reader", current_title="Notes.md", current_folder="Projects"),
    # Docs
    "add_image_to_doc": dict(documentId=FILE_ID, image_url="https://example.org/a.png", current_title="Notes.md",
                             at_end=True),
}
# The comment tools, behind Casa's tap; gated and "Not done:" in the same way: tests/test_comments.py and, for
# Sheets, tests/test_sheets_tools.py.
COMMENT_CALLS = {
    "add_comment_reply": dict(fileId=FILE_ID, commentId="c1", replyContent="Thanks", current_title="Notes.md"),
    "resolve_comment_thread": dict(fileId=FILE_ID, commentId="c1", operation="RESOLVE", current_title="Notes.md"),
    # Sheets
    "add_sheet_comment": dict(spreadsheetId=FILE_ID, tab="Sheet1", cell="B3", content="Check", current_title="Notes.md"),
}


def _served() -> set[str]:
    return {tool.name for tool in run(server.mcp.list_tools)}


def _call_tool(name: str, arguments: dict):
    return run(server.mcp.call_tool, name=name, arguments=arguments)


# ── One SignIn, built from the plugin's configuration ──────────────────────────────────────────

def test_the_server_holds_one_sign_in_wired_to_its_two_hooks():
    signin = server._signin                     # the module's own: no test world replaces it here
    assert isinstance(signin, SignIn) and signin.config is CONFIG
    assert signin.auth.on_activate is server._on_activate
    assert signin.service.on_leave is server._on_leave
    assert signin.data_dir == server.PLUGIN_DATA and signin.plugin_root == server.PLUGIN_ROOT


def test_the_builds_and_the_run_folders_are_the_processs_own_from_its_start():
    """Made when the module is imported, on the plugin's data folder, and kept whatever the sign-in
    does: what this process has seen start is remembered by its `Builds` alone."""
    assert str(server._builds._cli) == f"{server.PLUGIN_DATA}/cli"
    assert str(server._run_dirs._runs) == f"{server.PLUGIN_DATA}/runs"


def test_every_served_tool_is_a_sign_in_tool_a_gated_tool_or_offline():
    """A tool added without an entry here has no test that it is gated."""
    assert _served() == (SIGN_IN_TOOLS | OFFLINE | set(DRIVE_CALLS) | set(WRITE_CALLS) | set(SHARE_CALLS)
                         | set(COMMENT_CALLS))


def test_the_served_functions_are_listed_by_name():
    assert set(server.TOOLS) == _served()
    assert server.TOOLS["describe_edits"] is server.describe_edits


def test_setup_is_the_only_tool_that_makes_a_link_and_takes_no_arguments():
    assert inspect.signature(server.setup_google_drive).parameters == {}
    assert not hasattr(server, "google_drive_auth_start")


# ── The sign-in tools add nothing to the library's answer but the file route ───────────────────

def test_the_sign_in_tools_pass_the_librarys_answer_through(served, monkeypatch):
    signin = server._signin
    answers = {"setup": {"auth_url": None, "status": "retry_later", "account": "operator@example.com",
                         "instructions": "x — y"},
               "collect": {"status": "ok", "messages": ["one", "two"], "promoted": True}}
    monkeypatch.setattr(signin, "setup", lambda: copy.deepcopy(answers["setup"]))
    monkeypatch.setattr(signin, "collect", lambda: copy.deepcopy(answers["collect"]))

    setup = json.loads(run(server.setup_google_drive))
    assert list(setup) == [*answers["setup"], "file_transfer"]
    assert {key: setup[key] for key in answers["setup"]} == answers["setup"]
    assert json.loads(server.google_drive_auth_collect()) == answers["collect"]


@pytest.mark.parametrize("tool", list(DRIVE_CALLS))
def test_with_no_sign_in_every_drive_tool_gives_the_librarys_text_and_asks_google_nothing(
        served, fake, tool):
    assert served.erase()["erasure"] == "complete"
    with pytest.raises(NotConnected) as refused:
        run(server.TOOLS[tool], **DRIVE_CALLS[tool])
    assert str(refused.value) == T.require_not_connected and "setup_google_drive" in str(refused.value)
    # As the SDK hands it to the agent: the library's sentence, word for word.
    with pytest.raises(ToolError) as told:
        _call_tool(tool, DRIVE_CALLS[tool])
    assert str(told.value) == f"Error executing tool {tool}: {T.require_not_connected}"
    assert fake.calls == [] and server._google is None and server._files is None


@pytest.mark.parametrize("tool", list(DRIVE_CALLS))
def test_every_drive_tool_asks_the_gate_before_it_asks_google(served, fake, tool, monkeypatch):
    monkeypatch.setattr(server._signin, "require", lambda: (_ for _ in ()).throw(NotConnected("stop")))
    with pytest.raises(NotConnected, match="^stop$"):
        run(server.TOOLS[tool], **DRIVE_CALLS[tool])
    assert fake.calls == []


@pytest.mark.parametrize("tool", [*WRITE_CALLS, *SHARE_CALLS, *COMMENT_CALLS])
def test_no_write_leaves_without_a_sign_in(served, fakes, tool, monkeypatch):
    """In service with the gate stopped, and signed out: the library's sentence, word for word, and no call to any
    of Google's servers. With the clients in place, a write that skipped the gate would reach a fake; with
    none, it would fail in other words."""
    arguments = {**WRITE_CALLS, **SHARE_CALLS, **COMMENT_CALLS}[tool]
    said = f"Not done: {T.require_not_connected}"
    require = server._signin.require
    require()
    assert server._google is fakes["drive"] and server._services == {"sheets": fakes["sheets"], "docs": fakes["docs"]}
    monkeypatch.setattr(server._signin, "require",
                        lambda: (_ for _ in ()).throw(NotConnected(T.require_not_connected)))
    with pytest.raises(NotDone) as refused:
        run(server.TOOLS[tool], **arguments)
    assert str(refused.value) == said

    monkeypatch.setattr(server._signin, "require", require)
    assert served.erase()["erasure"] == "complete"
    with pytest.raises(NotDone) as refused:
        run(server.TOOLS[tool], **arguments)
    assert str(refused.value) == said and server._google is None and server._services == {}
    assert all(f.calls == [] for f in fakes.values())


@pytest.mark.parametrize("tool", [*DRIVE_CALLS, *WRITE_CALLS, *SHARE_CALLS, *COMMENT_CALLS, *SIGN_IN_TOOLS, *OFFLINE])
def test_every_tool_refuses_an_argument_it_does_not_declare(served, fake, tool):
    with pytest.raises(ToolError) as refused:
        _call_tool(tool, {**{**DRIVE_CALLS, **WRITE_CALLS, **SHARE_CALLS, **COMMENT_CALLS}.get(tool, {}),
                          "notAnArgument": "x"})
    assert "notAnArgument" in str(refused.value) and "Extra inputs are not permitted" in str(refused.value)
    assert fake.calls == []
    schema = next(t for t in run(server.mcp.list_tools) if t.name == tool).input_schema
    assert schema["additionalProperties"] is False


def test_googles_tools_carry_googles_descriptions():
    import google_args
    tools = {t.name: t for t in run(server.mcp.list_tools)}
    for name in ("search_files", "list_recent_files", "get_file_metadata", "get_file_permissions",
                 "list_file_revisions", "list_shared_drives", "get_shared_drive_metadata", "read_file_content"):
        assert google_args.DESCRIPTIONS[name][:100] in tools[name].description
        for argument, described in google_args.ARGUMENTS[name].items():
            if name in ("search_files", "list_recent_files", "get_file_metadata") and argument in (
                    "excludeContentSnippets", "snippetVerbosity"):
                continue  # The plugin describes its own default (test_descriptions.py).
            assert tools[name].input_schema["properties"][argument]["description"].startswith(described)


# ── The runtime: built when a sign-in comes into service, dropped when it leaves ───────────────

def test_the_google_client_and_the_file_route_are_built_once_in_service_and_dropped_on_leaving(
        served, fake):
    assert server._google is None and server._files is None
    fake.answers["get_file_permissions"] = {"permissions": []}
    run(server.get_file_permissions, fileId=FILE_ID)
    files = server._files
    assert server._google is fake and isinstance(files, FileBytes)
    assert (files._signin, files._google, files._builds, files._run_dirs) == (
        server._signin, fake, server._builds, server._run_dirs)
    run(server.get_file_permissions, fileId=FILE_ID)
    assert server._files is files                       # built once

    builds, run_dirs = server._builds, server._run_dirs
    assert served.erase()["erasure"] == "complete"
    assert server._google is None and server._files is None
    assert server._builds is builds and server._run_dirs is run_dirs     # kept, signed in or not


def test_the_start_sweeps_what_runs_of_a_session_that_is_gone_left(served, monkeypatch):
    left = served.dir / "runs" / "left-by-a-session-that-is-gone"
    left.mkdir(parents=True)
    (left / "download").write_bytes(b"part")
    sweeps, real = [], server._run_dirs.sweep
    monkeypatch.setattr(server._run_dirs, "sweep", lambda: sweeps.append(1) or real())
    monkeypatch.setattr(server.mcp, "run", lambda *args, **kwargs: None)
    server.main()
    assert sweeps == [1] and not left.exists()
