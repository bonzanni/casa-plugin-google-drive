"""The skill and the README, checked for facts that drift, not for their sentences."""
import re
from pathlib import Path

import server
from cli_builds import SOURCES
from drive_config import CONFIG
from helpers import run

ROOT = Path(__file__).resolve().parents[1]
SKILL = ROOT / "skills" / "google-drive" / "SKILL.md"
README = ROOT / "README.md"

PROTECTED = ("share_file", "share_file_by_link", "allow_reading", "erase_google_drive", "erase_google_drive_data")
# Tools of Casa and of other plugins that the skill names in its chains.
ELSEWHERE = {"download_attachment", "open_pdf", "sign_pdf", "share_inbound_file"}
# Words of a result or a status that the skill quotes; they are not tools.
RESULT_WORDS = {"auth_url", "casa_delivery", "file_transfer", "content_origin", "needs_permission",
                "handoff_path", "shared_places", "why_incomplete", "already_connected", "reauthorization_needed",
                "permissions_update_needed", "missing_permissions", "link_not_handed_over", "configuration_error",
                "retry_later", "redirect_uri", "redirect_uri_mismatch", "left_out", "why_zipped"}


def test_readme_names_the_settings_the_protected_tools_and_the_cli_address():
    text = README.read_text()
    for setting in ("CLIENT_ID", "CLIENT_SECRET", "USER_EMAIL"):
        assert f"{CONFIG.env_prefix}_{setting}" in text
    for tool in PROTECTED:
        assert f"`{tool}`" in text
    for address in SOURCES.values():
        assert address in text


def test_no_address_outside_the_example_domains():
    for path in (SKILL, README):
        domains = re.findall(r"[A-Za-z0-9._%+-]+@([A-Za-z0-9.-]+\.[A-Za-z]{2,})", path.read_text())
        assert [d for d in domains if d not in {"example.com", "example.org", "example.net"}] == []


def test_every_tool_the_skill_names_exists():
    tools = run(server.mcp.list_tools)
    served = {tool.name for tool in tools}
    arguments = {name for tool in tools for name in tool.input_schema.get("properties", {})}
    named = set(re.findall(r"`([a-z]+(?:_[a-z]+)+)`", SKILL.read_text()))
    assert named - served - arguments - RESULT_WORDS - ELSEWHERE == set()
    assert "allow_reading" in named
