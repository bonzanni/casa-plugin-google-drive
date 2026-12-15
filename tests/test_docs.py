"""The skill and the README, checked for facts that drift, not for their sentences."""
import re
from pathlib import Path

import doc_model
import server
import sheets
from cli_builds import SOURCES
from drive_config import CONFIG
from helpers import run
from test_manifest import PROTECTED
from test_served_tools import DOCS_TOOLS, SERVED, SHEETS_TOOLS

ROOT = Path(__file__).resolve().parents[1]
SKILL = ROOT / "skills" / "google-drive" / "SKILL.md"
README = ROOT / "README.md"

# Tools of Casa and of other plugins that the skill names in its chains.
ELSEWHERE = {"download_attachment", "open_pdf", "sign_pdf", "send_pdf_to_chat", "share_inbound_file"}
# Casa's own settings that the README names.
CASA_SETTINGS = {"public_url"}
# Words of a result or a status that the skill quotes; they are not tools.
# The APIs the Google Cloud project needs switched on.
APIS = ("drive.googleapis.com", "drivemcp.googleapis.com", "sheets.googleapis.com", "sheetsmcp.googleapis.com",
        "docs.googleapis.com", "docsmcp.googleapis.com")
# Words that would tie the plugin to one agent or one job; it is generic.
ROLE_WORDS = ("Ellen", "resident", "finance")
RESULT_WORDS = {"auth_url", "casa_delivery", "file_transfer", "content_origin", "needs_permission",
                "handoff_path", "shared_places", "redirect_uri", "redirect_uri_mismatch"}


def test_readme_names_the_settings_the_protected_tools_and_the_cli_address():
    text = README.read_text()
    for setting in ("CLIENT_ID", "CLIENT_SECRET", "USER_EMAIL"):
        assert f"{CONFIG.env_prefix}_{setting}" in text
    for tool in sorted(PROTECTED):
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
    assert named & served == SERVED


def served_texts() -> list[str]:
    """Every description the server serves: of each tool, and of each of its arguments."""
    texts = []
    for tool in run(server.mcp.list_tools):
        texts.append(tool.description)
        texts += [argument.get("description", "") for argument in tool.input_schema.get("properties", {}).values()]
    return texts


def test_nothing_shipped_names_a_role():
    manifest = ROOT / ".claude-plugin" / "plugin.json"
    for text in (SKILL.read_text(), README.read_text(), manifest.read_text(), *served_texts()):
        for word in ROLE_WORDS:
            assert word.lower() not in text.lower(), (word, text[:80])


def test_the_readme_and_set_up_name_the_six_apis():
    readme = README.read_text()
    setup = next(tool for tool in run(server.mcp.list_tools) if tool.name == "setup_google_drive").description
    for api in APIS:
        assert f"`{api}`" in readme and api in setup, api


def test_the_skill_and_the_readme_say_where_comments_can_be_read():
    for path in (SKILL, README):
        text = " ".join(path.read_text().split())
        assert "Google Docs, Sheets and Slides" in text and "comment on any file" not in text, path.name


# What the texts said before Google Sheets could be edited; none of it holds now.
SHEETS_BEFORE = ("No change inside a Google Doc or Sheet", "A Google Sheet reads as a description",
                 "New comments cannot be written", "no new comments",
                 # Only digits alone with a leading zero are refused, not every text that starts with 0.
                 "A text with a leading zero or a leading + is refused", "refuses digits with a leading zero")


def test_the_skill_and_the_readme_tell_sheets_as_they_are():
    skill, readme = (" ".join(path.read_text().split()) for path in (SKILL, README))
    for text in (skill, readme):
        for before in SHEETS_BEFORE:
            assert before not in text, before
    assert SHEETS_TOOLS <= named_in(SKILL)
    assert f"{sheets.LIMIT:,} characters" in skill and f"{sheets.LIMIT:,} characters" in readme
    assert "spreadsheet" in SKILL.read_text().split("---")[1]
    for text in (skill, readme):
        assert "digits alone with a leading zero" in text and '"0.50"' in text


def test_a_comments_card_is_told_apart_by_the_files_link():
    """The card names a file by its title only; the agent puts the file's link in its message before asking."""
    skill, readme = (" ".join(path.read_text().split()) for path in (SKILL, README))
    comments = skill.split("- **Comments**")[1].split("## ")[0]
    for tool in ("add_comment_reply", "resolve_comment_thread", "add_sheet_comment"):
        assert tool in comments, tool
    assert "the file's link" in comments
    assert "two files of one title look the same on it" in readme and "the link in the message" in readme


# What the texts said before Google Docs could be edited; none of it holds now.
DOCS_BEFORE = ("No change inside a Google Doc", "Word files in place")


def test_the_skill_and_the_readme_tell_docs_as_they_are():
    skill_text, readme_text = SKILL.read_text(), README.read_text()
    for text in (skill_text, readme_text):
        for before in DOCS_BEFORE:
            assert before not in " ".join(text.split()), before
    assert DOCS_TOOLS <= named_in(SKILL)
    assert "edited" in skill_text.split("---")[1]
    docs = " ".join(skill_text.split("## Google Docs")[1].split("\n## ")[0].split())
    for word in ("suggestion", "read_file_content", "version history"):
        assert word in docs, word
    limits = " ".join(readme_text.split("- **Google Docs**")[1].split("\n- ")[0].split())
    assert f"{doc_model.LIMIT:,} characters" in limits and "comes whole" in limits
    # What a result does not promise: every changed paragraph; the card does not say which image.
    assert "each changed paragraph" not in docs and "counts the rest" in docs
    assert "which one it replaces" in docs.split("- **An image**")[1]


def test_the_chain_to_a_signed_pdf_stands_once():
    """From a Doc to a signed PDF filed in Drive: one chain in the skill, every step of it named once."""
    skill = SKILL.read_text()
    for step in ("open_pdf", "sign_pdf", "send_pdf_to_chat"):
        assert skill.count(f"`{step}`") == 1, step
