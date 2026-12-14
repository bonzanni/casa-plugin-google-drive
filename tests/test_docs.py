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
# Casa's own settings that the README names.
CASA_SETTINGS = {"public_url"}
# Words of a result or a status that the skill quotes; they are not tools.
RESULT_WORDS = {"auth_url", "casa_delivery", "file_transfer", "content_origin", "needs_permission",
                "handoff_path", "shared_places", "redirect_uri", "redirect_uri_mismatch"}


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


def named_in(path: Path) -> set[str]:
    """Every backticked name of the shape of a tool's in the text."""
    return set(re.findall(r"`([a-z]+(?:_[a-z]+)+)`", path.read_text()))


def served_names() -> tuple[set[str], set[str]]:
    """The served tools' names, and the names of their arguments."""
    tools = run(server.mcp.list_tools)
    return {tool.name for tool in tools}, {name for tool in tools for name in tool.input_schema.get("properties", {})}


def test_every_tool_the_skill_names_exists():
    served, arguments = served_names()
    named = named_in(SKILL)
    assert named - served - arguments - RESULT_WORDS - ELSEWHERE == set()
    assert "allow_reading" in named
    # Each word set aside here is one the skill quotes: a word it does not quote would let a misnamed tool through.
    assert RESULT_WORDS <= named and ELSEWHERE <= named


def test_every_tool_the_readme_names_exists():
    served, arguments = served_names()
    named = named_in(README)
    assert named - served - arguments - RESULT_WORDS - ELSEWHERE - CASA_SETTINGS == set()
    assert CASA_SETTINGS <= named
    assert len(named & served) == 25
