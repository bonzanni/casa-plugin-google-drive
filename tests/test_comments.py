"""The two Drive comment tools, add_comment_reply and resolve_comment_thread: Google's three arguments, sent once,
with no tap and nothing read before the write.

Google's server is `Drive` (tests/test_server_writes.py), which answers get_file_metadata by file ID, behind the
real sign-in (`served`). What is checked is where a write leaves the plugin: the calls Google's server received,
with their arguments, and the text the agent gets. One test sends the writes through Drive's real client, built
from drive_config, to the library's local stand-in for Google's server.
"""
import copy
import dataclasses
import json

import pytest
from mcp.server.mcpserver.exceptions import ToolError
from casa_google_signin import GoogleMcp, GoogleWriteUnconfirmed

import server
from drive_config import CONFIG
from helpers import run
from outcomes import NotDone
from test_server_writes import (EVERYONE, MD, NO_ANSWER, PEOPLE, PERSON, ROWS, SHEET, TEXT, Drive, as_done,
                                details_call, done, not_confirmed, people_call, plain, recorded, text_of)

# The library's own fake Google MCP server (a real local endpoint) and its stand-in grant.
from signin.test_signin_google_mcp import Grant, _servers, endpoint, google  # noqa: F401

COMMENTS = ("add_comment_reply", "resolve_comment_thread")
REPLIED = recorded("add_comment_reply.json")                 # the reply as Google posted it: {..., postId}
RESOLVED = recorded("resolve_comment_thread.json")           # {}
THREADS = recorded("read_file_content_comments.json")        # read_file_content of the Sheet, with its comments
(THREAD,) = THREADS["commentThreads"]
# The Sheet the recorded comments are on, as get_file_metadata gives it: nobody outside can open it.
COMMENTED = plain(SHEET, id="1sheet", title=THREADS["title"])

assert RESOLVED == {} and REPLIED["postId"] and REPLIED["content"] == THREAD["replies"][0]["content"]
assert THREADS["viewUrl"].startswith("https://docs.google.com/spreadsheets/d/1sheet/")

# Each tool's call for the Sheet as it is, and what Google's tool of the same name is sent for it.
GOOGLES = {"add_comment_reply": dict(fileId="1sheet", commentId=THREAD["commentId"], replyContent="Probe reply"),
           "resolve_comment_thread": dict(fileId="1sheet", commentId=THREAD["commentId"], operation="RESOLVE")}
CALLS = GOOGLES
RECEIPTS = {"add_comment_reply": REPLIED, "resolve_comment_thread": RESOLVED}
WHAT = {"add_comment_reply": "Replying to the comment", "resolve_comment_thread": "Resolving the comment thread"}
# Where to look after a comment write that is not confirmed.
CHECK_COMMENTS = ("If those words say why Google refused, nothing was changed. Otherwise the change may have happened:"
                  " look (read the comments: read_file_content with includeComments) before trying again.")


@pytest.fixture
def fake():
    """Google's Drive, holding the Sheet with the recorded comments, and Notes.md."""
    drive = Drive()
    for held in (COMMENTED, TEXT):
        drive.files[held["id"]] = copy.deepcopy(held)
        drive.people[held["id"]] = PERSON
    return drive


def written(fake) -> list:
    """The comment writes Google received."""
    return [call for call in fake.calls if call[0] in COMMENTS]


def schema_of(tool: str) -> dict:
    return next(t for t in run(server.mcp.list_tools) if t.name == tool).input_schema


# ── Google's three arguments, nothing read before the write ────────────────────────────────────

@pytest.mark.parametrize("tool", COMMENTS)
def test_a_comment_write_is_googles_three_arguments_sent_once_with_nothing_read_before(served, fake, tool):
    fake.answers[tool] = copy.deepcopy(RECEIPTS[tool])
    done(tool, **CALLS[tool])
    # The write (Google's prompt answered once), then the look at who can open the file.
    assert fake.calls == [(tool, GOOGLES[tool], "once"), details_call("1sheet")]


def test_a_thread_is_reopened_as_asked(served, fake):
    fake.answers["resolve_comment_thread"] = {}
    got = done("resolve_comment_thread", **{**CALLS["resolve_comment_thread"], "operation": "REOPEN"})
    assert written(fake) == [("resolve_comment_thread", {**GOOGLES["resolve_comment_thread"], "operation": "REOPEN"},
                              "once")]
    assert got == as_done({})
    fake.answers["resolve_comment_thread"] = {"text": "x"}
    said = not_confirmed("resolve_comment_thread", **{**CALLS["resolve_comment_thread"], "operation": "REOPEN"})
    assert said == f"Not confirmed: Reopening the comment thread.{NO_ANSWER} {CHECK_COMMENTS}"


@pytest.mark.parametrize("operation", ["DELETE", "OPERATION_UNSPECIFIED", "resolve", ""])
def test_no_other_operation_reaches_google(served, fake, operation):
    """The schema offers RESOLVE and REOPEN only, and the SDK refuses anything else before the tool."""
    fake.answers["resolve_comment_thread"] = {}
    with pytest.raises(ToolError) as refused:
        run(server.mcp.call_tool, name="resolve_comment_thread",
            arguments={**CALLS["resolve_comment_thread"], "operation": operation})
    assert "operation" in str(refused.value)
    assert fake.calls == []
    assert schema_of("resolve_comment_thread")["properties"]["operation"]["enum"] == ["RESOLVE", "REOPEN"]


@pytest.mark.parametrize("tool", COMMENTS)
def test_the_schema_is_googles_three_arguments(served, tool):
    schema = schema_of(tool)
    assert set(schema["properties"]) == set(GOOGLES[tool])
    assert sorted(schema["required"]) == sorted(GOOGLES[tool])


# ── Guard 3: done only on the write's receipt, sent once ───────────────────────────────────────

@pytest.mark.parametrize("tool", COMMENTS)
def test_done_on_the_recorded_receipt(served, fake, tool):
    fake.answers[tool] = copy.deepcopy(RECEIPTS[tool])
    got = done(tool, **CALLS[tool])
    assert got == as_done(RECEIPTS[tool])
    assert "outside" not in got


@pytest.mark.parametrize("answer, tool", [({}, "add_comment_reply"), ({"postId": ""}, "add_comment_reply"),
                                          ({"postId": 5}, "add_comment_reply"), ({"text": "x"}, "add_comment_reply"),
                                          (REPLIED, "resolve_comment_thread"),
                                          ({"text": "x"}, "resolve_comment_thread")])
def test_a_comment_write_without_its_receipt_is_not_confirmed(served, fake, answer, tool):
    fake.answers[tool] = copy.deepcopy(answer)
    said = not_confirmed(tool, **CALLS[tool])
    assert said == f"Not confirmed: {WHAT[tool]}.{NO_ANSWER} {CHECK_COMMENTS}"
    assert written(fake) == [(tool, GOOGLES[tool], "once")]
    assert fake.calls[-1][0] == tool                     # nothing read afterwards changes it


@pytest.mark.parametrize("row", list(ROWS))
@pytest.mark.parametrize("tool", COMMENTS)
def test_a_comment_write_google_did_not_answer_is_sent_once_and_says_which(served, fake, tool, row):
    answer, kind, words = ROWS[row]
    fake.answers[tool] = answer()
    with pytest.raises(kind) as raised:
        text_of(tool, **CALLS[tool])
    if kind is NotDone:
        assert str(raised.value) == f"Not done: {WHAT[tool]}.{words}"
    else:
        assert str(raised.value) == f"Not confirmed: {WHAT[tool]}.{words} {CHECK_COMMENTS}"
    assert written(fake) == [(tool, GOOGLES[tool], "once")]
    assert fake.calls[-1][0] == tool


@pytest.mark.parametrize("tool", COMMENTS)
def test_an_unanswered_comment_write_is_never_sent_again(served, fake, tool):
    fake.answers[tool] = [GoogleWriteUnconfirmed("Nothing confirms it."), copy.deepcopy(RECEIPTS[tool])]
    assert not_confirmed(tool, **CALLS[tool]) == f"Not confirmed: {WHAT[tool]}.{NO_ANSWER} {CHECK_COMMENTS}"
    assert len(written(fake)) == 1


@pytest.mark.parametrize("tool", COMMENTS)
def test_a_comment_write_google_did_not_answer_is_not_confirmed_under_drives_own_configuration(
        served, fake, google, endpoint, monkeypatch, tool):  # noqa: F811
    """drive_config end to end: Google's 503 on the write reaches Drive's real client, whose list of writing tools
    makes it "not confirmed". Said "not done", the reply would be asked for again."""
    config = dataclasses.replace(CONFIG, mcp=dataclasses.replace(CONFIG.mcp, url=google.url))
    client = GoogleMcp(Grant(endpoint, config), config, timeout=5.0)

    class WritesReachGoogle:
        async def call(self, name, arguments, *, confirm="none"):
            if name in (MD, PEOPLE):
                return await fake.call(name, arguments, confirm=confirm)
            return await client.call(name, arguments, confirm=confirm)

    monkeypatch.setattr(server._signin, "google_mcp", lambda **_: WritesReachGoogle())
    google.fault("tools/call", "status", status=503, body=b"busy")
    assert not_confirmed(tool, **CALLS[tool]) == f"Not confirmed: {WHAT[tool]}.{NO_ANSWER} {CHECK_COMMENTS}"
    assert [(request["payload"]["params"]["name"], request["payload"]["params"]["arguments"])
            for request in google.calls()] == [(tool, GOOGLES[tool])]


@pytest.mark.parametrize("tool", COMMENTS)
def test_a_comment_write_names_the_people_outside(served, fake, tool):
    fake.answers[tool] = copy.deepcopy(RECEIPTS[tool])
    fake.files["1sheet"] = {**COMMENTED, "externalityState": "SHARED_EXTERNALLY"}
    got = done(tool, **CALLS[tool])
    assert got["outside"] == server.OUTSIDE_SHARED.format(who=EVERYONE)
    assert fake.calls[-3:] == [(tool, GOOGLES[tool], "once"), details_call("1sheet"), people_call("1sheet")]


# ── Where commentId comes from, and what the tools say ─────────────────────────────────────────

def test_the_comments_read_gives_the_thread_a_reply_names(served, fake):
    fake.answers["read_file_content"] = copy.deepcopy(THREADS)
    got = json.loads(text_of("read_file_content", fileId="1sheet", includeComments=True))
    assert got["commentThreads"] == THREADS["commentThreads"]
    fake.answers["add_comment_reply"] = copy.deepcopy(REPLIED)
    done("add_comment_reply", fileId="1sheet", commentId=got["commentThreads"][0]["commentId"],
         replyContent="Probe reply")
    assert written(fake) == [("add_comment_reply", GOOGLES["add_comment_reply"], "once")]


@pytest.mark.parametrize("tool", COMMENTS)
def test_the_tools_ask_no_tap_and_say_what_their_errors_mean(served, tool):
    described = next(t for t in run(server.mcp.list_tools) if t.name == tool).description
    assert "Protected" not in described and "approval" not in described
    assert "For a Google Doc, comment_on_doc does this for many threads in one call." in described
    assert "commentId comes from read_file_content with includeComments" in described
    # Google gives comments for its own three kinds only; a comment on any other file is the user's, in Drive.
    assert "Google Docs, Sheets and Slides only" in described and "any other file" not in described
    assert "for the user to answer in Drive" in described
    assert "Google may mail people who follow the thread" in described
    assert 'An error that begins "Not done:"' in described and 'One that begins "Not confirmed:"' in described
    assert len(described) <= server.DESCRIPTION_LIMIT
