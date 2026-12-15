"""The clients for Google's three servers, Drive, Sheets and Docs: one stored sign-in, one client each, built when
the sign-in comes into service and dropped when it leaves, and the one way to Google (`_call`) naming the server.

What a write's answer means is decided as for Drive (`outcomes`), with a judge of the stage's for what a Sheets or
Docs receipt is; what Google says when a server's API is switched off is passed on as Google said it."""
import dataclasses
import json
from pathlib import Path

import pytest
from casa_google_signin import GoogleMcp, GoogleToolError, GoogleUnavailable

import server
from drive_config import CONFIG, SERVICES
from helpers import run
from outcomes import NotConfirmed, Outcome, Written
from test_server_reads import DRIVE_READERS

# The library's own fake Google MCP server (a real local endpoint) and its stand-in grant.
from signin.test_signin_google_mcp import Grant, _servers, endpoint, google  # noqa: F401

FIXTURES = Path(__file__).parent / "fixtures"
REAL_CLIENT = server._client        # `served` replaces it with one that hands out the fakes
LISTING = "list_labels"             # a plain read the library's fake server answers
OFF = ("Google refused get_values (HTTP 403): Sheets MCP API has not been used in project 1 before or it is disabled."
       " Enable it by visiting https://example.com/enable")


def catalogue(name: str) -> list[dict]:
    """Google's tools/list of a server, as recorded."""
    return json.loads((FIXTURES / f"{name}_tools_list.json").read_text())["tools"]


def test_each_service_has_its_own_server_and_the_same_sign_in():
    assert {n: c.mcp.url for n, c in SERVICES.items()} == {
        "sheets": "https://sheetsmcp.googleapis.com/mcp/v1", "docs": "https://docsmcp.googleapis.com/mcp/v1"}
    for name, config in SERVICES.items():
        assert config.scopes == CONFIG.scopes and config.mcp.confirm_modes == frozenset({"once"})
        assert config.mcp.unanswered_write_is_unconfirmed
        # the writing tools are those Google's own catalogue does not mark readOnlyHint
        assert config.mcp.maybe_done_tools == {
            t["name"] for t in catalogue(name) if not t["annotations"]["readOnlyHint"]}
        # the sign-in is Drive's: names, tools and the client's environment, all as Drive's
        assert (config.product, config.slug, config.env_prefix, config.tools, config.erase) == (
            CONFIG.product, CONFIG.slug, CONFIG.env_prefix, CONFIG.tools, CONFIG.erase)


def test_each_service_names_its_server_and_what_to_look_at():
    assert {n: (c.mcp.server_name, c.mcp.check_suffix) for n, c in SERVICES.items()} == {
        "sheets": ("Sheets", " Read the cells before trying again."),
        "docs": ("Docs", " Read the document before trying again.")}
    for config in SERVICES.values():
        assert config.mcp.unconfirmed_text == CONFIG.mcp.unconfirmed_text


def test_a_call_goes_to_the_service_it_names(served, fakes):
    fakes["sheets"].answers["get_values"] = {"range": "A!A1"}
    server._signin.require()
    run(server._call, tool="get_values", arguments={"range": "A!A1"}, service="sheets")
    assert fakes["sheets"].calls == [("get_values", {"range": "A!A1"}, "none")] and fakes["drive"].calls == []
    assert fakes["docs"].calls == []


def test_a_call_that_names_no_service_goes_to_drive(served, fakes):
    fakes["drive"].answers["get_file_permissions"] = {"permissions": []}
    server._signin.require()
    assert run(server._read, tool="get_file_permissions", arguments={"fileId": "f1"})["permissions"] == []
    assert fakes["drive"].calls == [("get_file_permissions", {"fileId": "f1"}, "none")]
    assert fakes["sheets"].calls == fakes["docs"].calls == []


def test_a_read_and_a_write_name_their_service(served, fakes):
    fakes["docs"].answers["read_doc"] = {"title": "Notes"}
    fakes["docs"].answers["update_doc"] = {"replies": []}
    server._signin.require()
    assert run(server._read, tool="read_doc", arguments={"documentId": "d1"}, service="docs")["title"] == "Notes"
    written = run(server._call_write, tool="update_doc", arguments={"documentId": "d1"}, service="docs",
                  judge=lambda answer: None)
    assert (written.outcome, written.receipt) == (Outcome.DONE, {"replies": []})
    assert fakes["docs"].calls == [("read_doc", {"documentId": "d1"}, "none"),
                                   ("update_doc", {"documentId": "d1"}, "once")]
    assert fakes["drive"].calls == fakes["sheets"].calls == []


def test_the_judge_decides_a_write_and_its_words_are_passed_on(served, fakes):
    fakes["sheets"].answers["update_values"] = {"status": "failure"}
    server._signin.require()
    written = run(server._call_write, tool="update_values", arguments={}, service="sheets",
                  judge=lambda answer: "Bad range")
    assert (written.outcome, written.words) == (Outcome.NOT_CONFIRMED, "Bad range")
    with pytest.raises(NotConfirmed, match="^Not confirmed: Writing the cells. Google said: Bad range "):
        run(server._finish, w=written, what="Writing the cells", target_id="s1")


def test_a_done_write_shows_what_show_makes_of_the_receipt(served, fakes):
    fakes["drive"].answers["get_file_metadata"] = {"id": "s1", "title": "Index", "viewUrl": "https://example.com/s1",
                                                   "mimeType": "application/vnd.google-apps.spreadsheet"}
    written = Written(Outcome.DONE, {"status": "success", "updatedCells": 4}, "", True)
    server._signin.require()
    got = json.loads(run(server._finish, w=written, what="Writing the cells", target_id="s1",
                         show=lambda receipt: {"cells": receipt["updatedCells"]}, more={"spreadsheetId": "s1"}))
    assert got == {"content_origin": server.THIRD_PARTY, "status": "done", "cells": 4, "spreadsheetId": "s1"}
    # who can open the file is still read about the target, from Drive
    assert [call[0] for call in fakes["drive"].calls] == ["get_file_metadata"]


def test_a_done_write_whose_receipt_show_cannot_shape_is_still_done(served, fakes):
    """A write that is done never reads as an error: when `show` fails on the receipt, the receipt is shown as
    it came."""
    fakes["drive"].answers["get_file_metadata"] = {"id": "s1", "title": "Index", "viewUrl": "https://example.com/s1",
                                                   "mimeType": "application/vnd.google-apps.spreadsheet"}
    written = Written(Outcome.DONE, {"status": "success", "updatedRange": "A!A1"}, "", True)
    server._signin.require()
    got = json.loads(run(server._finish, w=written, what="Writing the cells", target_id="s1",
                         show=lambda receipt: {"cells": receipt["updatedCells"]}, more={"spreadsheetId": "s1"}))
    assert got == {"content_origin": server.THIRD_PARTY, "status": "done", "updatedRange": "A!A1",
                   "spreadsheetId": "s1"}


def test_the_clients_are_built_once_in_service_and_go_when_the_sign_in_goes(served, fakes):
    assert server._services == {}
    server._signin.require()
    assert server._services == {"sheets": fakes["sheets"], "docs": fakes["docs"]}
    built = server._services
    server._signin.require()
    assert server._services is built
    assert served.erase()["erasure"] == "complete"
    assert server._services == {} and server._google is None


def test_a_real_client_is_built_for_each_service(served, google, monkeypatch):  # noqa: F811
    """`_client` as the server has it: Google's server at the configuration's address, the stored sign-in's
    token on the request. The two services are put at the two addresses of the library's local server."""
    monkeypatch.setattr(server, "_client", REAL_CLIENT)
    at = {"sheets": "json", "docs": "sse"}
    monkeypatch.setattr(server, "SERVICES", {name: dataclasses.replace(
        config, mcp=dataclasses.replace(config.mcp, url=google.urls[at[name]])) for name, config in SERVICES.items()})
    server._signin.require()
    assert all(type(client) is GoogleMcp for client in server._services.values())
    token, _scopes = server._signin.auth.google_grant()
    google.valid_tokens.add(token)
    for name in ("sheets", "docs"):
        assert run(server._call, tool=LISTING, arguments={}, service=name)["labels"][0]["name"] == "Projects"
    calls = google.calls()
    assert [call["server"] for call in calls] == ["json", "sse"]
    assert {call["auth"] for call in calls} == {f"Bearer {token}"}
    assert served.google.behind(token) == "rt-active"         # the stored sign-in's grant


@pytest.mark.parametrize("name", sorted(SERVICES))
def test_a_503_to_a_write_is_not_confirmed(google, endpoint, monkeypatch, name):  # noqa: F811
    """Each service's configuration end to end, as stage 1's Drive test: its writing tools, and the switch for an
    unanswered write, decide what the real client raises for Google's 503. Said "not done", a write would be
    sent again."""
    config = dataclasses.replace(SERVICES[name], mcp=dataclasses.replace(SERVICES[name].mcp, url=google.url))
    monkeypatch.setattr(server, "_services", {name: GoogleMcp(Grant(endpoint, config), config, timeout=5.0)})
    tools = catalogue(name)
    for tool in (t["name"] for t in tools if not t["annotations"]["readOnlyHint"]):
        google.fault("tools/call", "status", status=503, body=b"busy")
        written = run(server._call_write, tool=tool, arguments={}, service=name, judge=lambda answer: None)
        assert (written.outcome, written.receipt) == (Outcome.NOT_CONFIRMED, None), tool
    for tool in (t["name"] for t in tools if t["annotations"]["readOnlyHint"]):
        google.fault("tools/call", "status", status=503, body=b"busy")
        with pytest.raises(GoogleUnavailable) as unavailable:
            run(server._call, tool=tool, arguments={}, service=name)
        assert config.mcp.check_suffix not in str(unavailable.value), tool
    assert [call["payload"]["params"]["name"] for call in google.calls()] == [t["name"] for t in sorted(
        tools, key=lambda t: t["annotations"]["readOnlyHint"])]


def test_an_api_that_is_off_is_passed_on_in_googles_words(served, fakes):
    fakes["sheets"].answers["get_values"] = GoogleToolError(OFF)
    fakes["sheets"].answers["update_values"] = GoogleToolError(OFF)
    server._signin.require()
    with pytest.raises(GoogleToolError) as refused:
        run(server._read, tool="get_values", arguments={"range": "A!A1"}, service="sheets")
    assert str(refused.value) == OFF
    written = run(server._call_write, tool="update_values", arguments={}, service="sheets", judge=lambda answer: None)
    with pytest.raises(NotConfirmed) as told:
        run(server._finish, w=written, what="Writing the cells", target_id="s1")
    assert f"Google said: {OFF} " in str(told.value)
    assert [call[0] for call in fakes["sheets"].calls] == ["get_values", "update_values"]


def test_a_reader_added_to_the_table_is_named_in_the_refusal(served, monkeypatch):
    async def get_values(spreadsheetId: str, *, confirm: str) -> str:
        return ""
    # Drive's readers and this one: the stages' own readers are named by their own tests.
    monkeypatch.setattr(server, "_READERS", {**{name: server._READERS[name] for name in DRIVE_READERS},
                                             "get_values": get_values})
    with pytest.raises(ValueError) as refused:
        run(server.allow_reading, tool="search_files", arguments={})
    assert str(refused.value) == (
        "'search_files' cannot be allowed here: tool must be one of download_file, get_file_metadata, get_values,"
        " read_file_content, as the blocked read named it.")
