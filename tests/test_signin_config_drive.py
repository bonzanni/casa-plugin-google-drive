"""Drive's configuration of the sign-in library."""
import dataclasses
import json
import os
from pathlib import Path

import pytest

import casa_google_signin.userinfo
import drive_config
from casa_google_signin import GoogleMcp, GoogleUnavailable, GoogleWriteUnconfirmed
from drive_config import CONFIG, WRITING_TOOLS
from helpers import run
from test_served_tools import NOT_SERVED

# The library's own fake Google MCP server (a real local endpoint) and its
# stand-in grant, for what Drive's configuration lets leave for Google.
from signin.test_signin_google_mcp import (_READ_ARGS, Grant, _answers, _servers,  # noqa: F401
                                           endpoint, google)


def test_the_three_scopes_in_order():
    assert CONFIG.scopes == (
        "openid",
        "https://www.googleapis.com/auth/userinfo.email",
        "https://www.googleapis.com/auth/drive",
    )


def test_the_names():
    assert (CONFIG.product, CONFIG.slug, CONFIG.env_prefix) == ("Google Drive", "google-drive", "GOOGLE_DRIVE")
    assert CONFIG.identity is casa_google_signin.userinfo.account_email
    # Asserted against plugin.json's setupTool, eraseTool, eraseDataOnlyTool from Task 17 on.
    tools = CONFIG.tools
    assert (tools.setup, tools.collect, tools.erase, tools.erase_data) == (
        "setup_google_drive", "google_drive_auth_collect", "erase_google_drive", "erase_google_drive_data")


def test_googles_server_and_the_texts():
    mcp = CONFIG.mcp
    assert mcp.url == "https://drivemcp.googleapis.com/mcp/v1"
    assert mcp.server_name == "Drive"
    assert mcp.maybe_done_tools == WRITING_TOOLS
    assert mcp.check_suffix == " Look at the file or its folder before trying again."
    assert mcp.unconfirmed_text == "Google may have made this change, but nothing confirms it."
    assert CONFIG.erase.extra_keep == frozenset({"cli", "runs"})


def test_no_standing_answer_can_be_asked_for():
    assert CONFIG.mcp.confirm_modes == frozenset({"once"})


def _drive_client(google, endpoint):
    config = dataclasses.replace(CONFIG, mcp=dataclasses.replace(CONFIG.mcp, url=google.url))
    grant = Grant(endpoint, config)
    return GoogleMcp(grant, config, timeout=5.0), grant


def test_a_standing_answer_never_leaves_for_google(google, endpoint):
    """Google's prompt offers ALLOW_TOOL_ALWAYS; Drive's client never sends it,
    nor anything else, when asked for it."""
    client, grant = _drive_client(google, endpoint)
    try:
        run(client.call, tool="get_thread", arguments=dict(_READ_ARGS), confirm="always")
    except ValueError as exc:
        raised = exc
    else:
        raised = None
    assert google.reads == []
    assert google.requests == []
    assert grant.asked == []
    assert type(raised) is ValueError


@pytest.mark.parametrize("tool", sorted(WRITING_TOOLS))
def test_a_write_google_did_not_answer_is_unconfirmed(google, endpoint, tool):
    """A 503 to a writing tool: Google may have made the change, so it is
    never reported as unavailable (which reads "nothing happened"), and the
    write is sent once."""
    client, _grant = _drive_client(google, endpoint)
    google.fault("tools/call", "status", status=503, body=b"busy")
    with pytest.raises(GoogleWriteUnconfirmed) as info:
        run(client.call, tool=tool, arguments={"fileId": "f1"})
    assert str(info.value).startswith(CONFIG.mcp.unconfirmed_text)
    assert len(google.calls()) == 1


def test_a_read_google_did_not_answer_is_unavailable(google, endpoint):
    client, _grant = _drive_client(google, endpoint)
    google.fault("tools/call", "status", status=503, body=b"busy")
    with pytest.raises(GoogleUnavailable) as info:
        run(client.call, tool="get_file_metadata", arguments={"fileId": "f1"})
    assert type(info.value) is GoogleUnavailable
    assert len(google.calls()) == 1


def test_a_one_time_answer_is_what_leaves_for_google(google, endpoint):
    client, _grant = _drive_client(google, endpoint)
    assert run(client.call, tool="get_thread", arguments=dict(_READ_ARGS), confirm="once") == {"ok": True}
    calls = google.calls()
    assert [_answers(c).get("approval_choice", {}).get("content") for c in calls] == [
        None, {"approval_choice": "ALLOW_ONCE"}]
    assert google.reads == ["ALLOW_ONCE"]


def test_the_writing_tool_switch_is_on():
    assert CONFIG.mcp.unanswered_write_is_unconfirmed is True


def test_the_writing_tools():
    assert drive_config.WRITING_TOOLS == frozenset(
        {"create_file", "upload_file_revision", "update_file", "copy_file", "trash_file", "share_file",
         "add_comment_reply", "resolve_comment_thread"})


def test_every_changing_tool_is_a_writing_tool():
    tools = json.loads((Path(__file__).parent / "fixtures" / "tools_list.json").read_text())["tools"]
    changing = {t["name"] for t in tools if not t["annotations"]["readOnlyHint"]}
    assert changing  # the fixture lists Google's changing tools
    assert changing <= WRITING_TOOLS | NOT_SERVED


def test_the_world_is_signed_in_with_the_fake_in_service(world, fake):
    signin = world.signin()
    signin.require()
    assert signin.google_mcp() is fake
    assert os.environ["CLAUDE_PLUGIN_DATA"] == str(world.dir)
    assert signin.account == "operator@example.com"

