"""The plugin's manifest for Casa, and that it names the tools the server serves.

The expected lists are written out here, not derived from the manifest or the server: a tool that moved
into or out of a list has to be moved here by hand."""
import json
import re
import string
from pathlib import Path

import server
from drive_config import CONFIG
from helpers import run
from test_served_tools import SERVED

ROOT = Path(__file__).resolve().parent.parent
# One set per stage: a stage adds its tools to its own sets.
DRIVE_PROTECTED = {"share_file", "share_file_by_link", "allow_reading", "erase_google_drive", "erase_google_drive_data",
                   "add_comment_reply", "resolve_comment_thread"}
SHEETS_PROTECTED = {"add_sheet_comment"}
DOCS_PROTECTED = {"add_image_to_doc"}
PROTECTED = DRIVE_PROTECTED | SHEETS_PROTECTED | DOCS_PROTECTED
# The tools that only read, allow_reading (design 7.1, 7.5) and describe_edits.
DRIVE_READ = {"search_files", "list_recent_files", "get_file_metadata", "get_file_permissions", "list_file_revisions",
              "list_shared_drives", "get_shared_drive_metadata", "get_folder_tree", "read_file_content",
              "download_file", "get_file_checksums", "send_file_to_chat", "allow_reading", "describe_edits"}
SHEETS_READ = {"get_values", "get_spreadsheet"}
DOCS_READ = {"read_doc"}
READ = DRIVE_READ | SHEETS_READ | DOCS_READ


def _manifest() -> dict:
    return json.loads((ROOT / ".claude-plugin" / "plugin.json").read_text())


def _qualified(tool: str) -> set[str]:
    """`tool` as Casa names it: by the plugin and each MCP server of .mcp.json."""
    servers = json.loads((ROOT / ".mcp.json").read_text())["mcpServers"]
    return {f"mcp__plugin_{_manifest()['name']}_{key}__{tool}" for key in servers}


def _served() -> dict:
    return {tool.name: tool for tool in run(server.mcp.list_tools)}


def _protected() -> list[str]:
    return [entry["name"] for entry in _manifest()["casa"]["protectedTools"]]


def test_the_manifest_is_google_drives():
    manifest = _manifest()
    assert (manifest["name"], manifest["version"]) == ("google-drive", "0.7.0")
    casa = manifest["casa"]
    assert casa["callbacks"] == [{"name": "oauth"}]
    # The names the sign-in library tells the user and Casa about (pinned in test_signin_config_drive.py).
    assert (casa["setupTool"], casa["eraseTool"], casa["eraseDataOnlyTool"]) == (
        CONFIG.tools.setup, CONFIG.tools.erase, CONFIG.tools.erase_data)


def test_the_manifest_and_the_server_name_the_same_tools():
    declared = _manifest()["casa"]["provides_tools"]
    served = set(_served())
    assert served == SERVED
    assert len(declared) == len(set(declared)) == len(SERVED)
    assert set(declared) == {name for tool in served for name in _qualified(tool)}


def test_exactly_the_protected_tools_need_a_tap():
    """Guard 1, both sides: each protected tool is behind the tap, and no other tool is."""
    names = _protected()
    assert len(names) == len(set(names)) == len(PROTECTED)
    assert PROTECTED - set(names) == set(), "would run without the user's tap"
    assert set(names) - PROTECTED == set(), "asks for a tap it should not"
    # A setup tool behind a tap could never be run by Casa on its own.
    assert "setup_google_drive" not in names and "google_drive_auth_collect" not in names


def test_the_read_profile_is_the_reading_tools():
    profiles = _manifest()["casa"]["profiles"]
    assert len(profiles["read"]) == len(set(profiles["read"])) == len(READ)
    assert set(profiles["read"]) == READ <= set(_served())


def test_the_edit_profile_is_everything_but_set_up_and_erase():
    profiles = _manifest()["casa"]["profiles"]
    assert set(profiles) == {"read", "edit"}
    assert set(profiles["edit"]) == SERVED - {"setup_google_drive", "google_drive_auth_collect",
                                              "erase_google_drive", "erase_google_drive_data"}
    assert len(profiles["edit"]) == len(set(profiles["edit"]))
    assert set(profiles["read"]) < set(profiles["edit"])


def test_every_tool_has_a_result_contract():
    """Casa refuses a served tool the contract does not list."""
    contract = _manifest()["casa"]["resultContract"]
    assert set(contract) == {"version", "tools"} and contract["version"] == 1
    tools = dict(contract["tools"])
    assert set(tools) == set(_served())
    # The sign-in link and a file for the chat are the two things Casa delivers.
    assert tools.pop("setup_google_drive") == {
        "result": "capability", "provides": ["auth_url"], "delivers": {"auth_url": "operator_link"}}
    assert tools.pop("send_file_to_chat") == {
        "result": "capability", "provides": [server.FILE_SLOT], "delivers": {server.FILE_SLOT: "operator_file"},
        "filename": True}
    assert all(entry == {"result": "safe"} for entry in tools.values()), tools


def test_each_card_is_one_casa_can_fill():
    """The tools this server taps carry the server's own summaries; every summary fits Casa's 200
    characters and names only arguments every call gives."""
    summaries = {entry["name"]: entry["summary"] for entry in _manifest()["casa"]["protectedTools"]}
    assert {name: summaries[name] for name in server.CARD_SUMMARIES} == server.CARD_SUMMARIES
    served = _served()
    for name, summary in summaries.items():
        assert summary and len(summary) <= 200 and re.fullmatch(r"[^\n\r]+", summary), name
        fields = {field for _, field, _, _ in string.Formatter().parse(summary) if field is not None}
        assert fields <= set(served[name].input_schema.get("required", [])), name
