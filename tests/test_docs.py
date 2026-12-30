"""The skill and the README, checked for facts that drift, not for their sentences."""
import re
from pathlib import Path

import doc_model
import doc_threads
import docs_tools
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
                "handoff_path", "shared_places", "redirect_uri", "redirect_uri_mismatch", "threads_note"}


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


def doc_threads_part(skill: str) -> str:
    """The skill's part on a Google Doc's comments and suggestions, whitespace joined."""
    return skill.split("**Comments and suggestions.**")[1].split("**From a Doc to a PDF.**")[0]


def test_the_skills_comments_name_the_comment_tools_and_no_tap():
    """The comment tools ask no tap, so the skill tells of no card for them and of no asking first."""
    skill = " ".join(SKILL.read_text().split())
    comments = skill.split("- **Comments**")[1].split("## ")[0]
    for tool in ("add_comment_reply", "resolve_comment_thread", "add_sheet_comment", "comment_on_doc"):
        assert tool in comments, tool
    threads = doc_threads_part(skill)
    for tool in ("read_doc", "comment_on_doc", "settle_doc_suggestions", "replace_in_doc", "add_to_doc", "update_doc"):
        assert f"`{tool}`" in threads, tool
    # Measured 2026-12-22: a reply with text alone reopens a resolved thread.
    assert skill.count("A reply on a resolved thread reopens it; to answer and keep it resolved, send the reply with"
                       " action `resolve`.") == 1
    assert "reopens it" in threads.split("- **`comment_on_doc`**")[1].split(" - **")[0]
    # Which tools Sheets and Slides use is said once, under Comments, not again for a Google Doc.
    for tool in ("add_comment_reply", "resolve_comment_thread", "add_sheet_comment"):
        assert tool not in threads, tool
    for part in (comments, threads):
        assert "card" not in part and "tap" not in part and "ask the user" not in part
    # The operator's rule (design 3): the agent edits, comments and settles without asking first.
    assert "without asking first" in threads and "`suggest: true`" in threads and "`threads: true`" in threads


# What the texts said before comments and suggestions could be made in a Google Doc; none of it holds now.
THREADS_BEFORE = ("cannot be made", "Google does not accept them", "Google refuses them", "do not see comments",
                  "cannot see comments", "No new comment except", "no suggestions (tracked changes)",
                  "what a PDF shows while suggestions are pending", "need no tap", "the user's to settle")


def test_the_skill_and_the_readme_tell_comments_and_suggestions_as_they_are():
    skill, readme = (" ".join(path.read_text().split()) for path in (SKILL, README))
    for text in (skill, readme):
        for before in THREADS_BEFORE:
            assert before not in text, before
    threads = doc_threads_part(skill)
    # What a raw edit does to a pending suggestion, and what the text tools refuse (design 5).
    assert "One change can be several suggestions" in threads
    assert "deleting text that carries a suggestion rejects it" in threads
    assert "text put inside a suggested insertion becomes part of it" in threads
    # No deleting (Google's block), with what to do instead; the three measured facts (design 9).
    assert "Google lets no agent delete a comment, a reply or a suggestion" in threads
    assert "has no comments, no suggestions and the text as it was before them" in threads
    assert "shows the old and the new words side by side" in threads and "before you export" in threads
    assert "ends in the app's name" in threads and "cannot be told apart by name" in threads
    assert "`me` alone does not tell your posts from the user's" in threads
    # Said once, under Comments, for every kind of file.
    assert skill.count("Google may mail") == 1 and "Google may mail" in skill.split("- **Comments**")[1].split("## ")[0]
    # A suggestion is not accepted to get past a refusal (the refusal's own words are pinned in test_doc_edits).
    assert "is not accepted to get past this" in threads and "in one suggested call" in threads
    assert "`edits`: a post in a comment's thread" in threads
    # The README: no tap on the comment tools, the new arguments in the Docs rows, the measurements of 2026-12-22.
    rows = {line.split("|")[1].strip(): line for line in README.read_text().splitlines() if line.startswith("| `")}
    for cell, row in rows.items():
        if any(f"`{tool}`" in cell for tool in ("comment_on_doc", "settle_doc_suggestions", "add_comment_reply",
                                                 "resolve_comment_thread", "add_sheet_comment")):
            assert "⚠️" not in row, cell
    assert "`threads`" in rows["`read_doc`"] and "`suggest`" in rows["`replace_in_doc`, `add_to_doc`, `update_doc`"]
    measured = readme.split("- **Comments and suggestions in a Google Doc**")[1].split("**Not measured**")[0]
    assert "2026-12-22" in measured and "under every sharing state" in measured
    unmeasured = readme.split("**Not measured**")[1].split("## ")[0]
    for gap in ("a document the account may only comment on", "a suggestion typed by hand",
                "whether Google mails anybody", "a post typed by hand",
                "which kinds of request Google takes as suggestions through `update_doc`",
                "on a Workspace account, several comments in one call and a comment tied to the revision"):
        assert gap in unmeasured, gap
    # Measured on 2026-12-22 since: a suggestion tied to an old revision, a kind that cannot be a suggestion, a line
    # end or a paragraph before one with a suggested style or list, a suggested replacement inside a link.
    assert "a suggestion tied to a revision" not in unmeasured and "what it does with one it does not" not in unmeasured
    assert "a suggestion tied to the revision before refused as a direct write is" in measured
    assert "(a named range) sent through `update_doc` as one refused with nothing done" in measured
    assert "got that style or list for real while the suggestion stayed on the old part" in measured
    assert "a change of the link to itself" in measured
    # Which account measured what, and that Google asks before every write on a document readable by link.
    assert "On the personal account only: reopening a thread" in measured
    assert "On the personal account, while suggestions were open, a copy had no comments" in measured
    assert "(personal account)" not in measured
    # The personal test account is a consumer @gmail.com one: the README names what was run on it, and only
    # that is taken out of the gaps.
    assert "A consumer @gmail.com account is **untested**" not in readme
    assert "- **A consumer @gmail.com account** is served by Google's Drive, Sheets and Docs servers" in readme
    assert "The limits in this list were not measured again on it." in readme
    assert "on a consumer @gmail.com account, everything the line about it above does not name" in unmeasured
    gaps = " ".join(README.read_text().split("- **Docs gaps, accepted**")[1].split("\n- ")[0].split())
    assert "Google asks before no change in a Doc" not in readme
    assert "it asks before a comment, a suggestion and an edit alike, and the plugin answers yes once" in gaps
    security = readme.split("## Security")[1].split("## ")[0]
    assert "cannot be deleted by the agent" in security and "may be mailed by Google" in security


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
    # The threads come on top, within their own budget; only writes that place by position send a revision.
    assert f"{doc_threads.THREADS_LIMIT:,} characters" in limits
    assert "which the list of every open ID can pass" in limits
    assert "Each write is tied to" not in limits and "and `comment_on_doc` when it makes new comments" in limits
    assert "not edited in the wrong place, whether the write is direct or a suggestion" in limits
    assert "settling suggestions name their thread or suggestion by ID and send no revision" in limits
    # What a result does not promise: every changed paragraph; the card does not say which image.
    assert "each changed paragraph" not in docs and "counts the rest" in docs
    assert "with `suggest`, as they would read once accepted" in docs
    assert "read the threads too (`threads: true`" in docs.split("- **The text tools first**")[0]
    assert "which one it replaces" in docs.split("- **An image**")[1]
    # Google asks before a change on a document readable by link (measured 2026-12-22), and nowhere else.
    deleting = docs.split("- **Deleting**")[1].split(" - **")[0]
    assert "Google asks nobody" not in docs
    assert "anybody with the link can read, Google asks before any change and the plugin answers once" in deleting
    assert "on a private document nobody is asked" in deleting and "otherwise nobody is asked" not in docs


def test_the_readme_names_googles_daily_request_limit():
    readme = " ".join(README.read_text().split())
    limits, unmeasured = readme.split("## Measured limits")[1].split("**Not measured**")
    assert "**Google's request limits**" in limits and "5,000 requests a day" in limits
    assert "midnight Pacific Time" in limits and "the plugin does not wait and try again" in limits
    assert "Google's limit per minute" in unmeasured.split("## ")[0]
    # What the README says the refusal tells is what it tells.
    for text in (CONFIG.texts.mcp_quota, CONFIG.texts.mcp_quota_said):
        assert "A limit per minute lifts within a minute." in text
        assert "A limit per day lifts at midnight Pacific Time" in text


def test_the_skill_and_the_readme_say_that_googles_text_of_an_uploaded_file_comes_late():
    """Issue #33: what the skill and the README say the results tell is what they tell, and no more."""
    readme = " ".join(README.read_text().split())
    limits, unmeasured = readme.split("## Measured limits")[1].split("**Not measured**")
    late = limits.split("- **Google's text of an uploaded file comes late.**")[1].split(" - **")[0]
    assert f"is less than {server.LAG_MINUTES} minutes before the read" in late
    assert "the text may be of the version before" in late and "has most likely not read this version yet" in late
    assert "that is not one of Google's own kinds" in late and "in the first part of a Word file's listing" in late
    assert "The note is a help, not a guarantee" in late and "a read without it can still be late" in late
    assert "read without `includeComments`" in late and "does not wait and read again" in late
    assert "within their size limits" in late and "`textFormattingNotSupported`, not seen in a measurement" in late
    assert "how long Google can take to make its text of a changed file" in unmeasured.split("## ")[0]
    skill = " ".join(SKILL.read_text().split())
    told = skill.split("- **A file just uploaded or replaced.**")[1].split(" - **")[0]
    assert f"changed in the last {server.LAG_MINUTES} minutes" in told and "`get_file_checksums`" in told
    assert "when they are UTF-8 and you do not ask for comments" in told and "a later read may have" in told
    assert "how long it can take is not known" in told and "a read without the note is no proof either" in told
    assert "Measured with Word, Excel and PDF files" in told and "(within their size limits)" in told
    for sentence in (server.JUST_CHANGED, server.NOT_READ_YET):
        assert "(seconds when measured; how long it can take is not known)" in sentence
    for sentence in (server.JUST_CHANGED, server.NOT_READ_YET, docs_tools.WORD_JUST_CHANGED):
        assert sentence.endswith(server.BYTES_NOW) and server.BYTES_NOW.endswith("within its size limit.")
    assert "the text of the version before" in server.JUST_CHANGED
    assert "most likely not read this version yet" in server.NOT_READ_YET
    assert "may still be the version before" in docs_tools.WORD_JUST_CHANGED


def test_the_chain_to_a_signed_pdf_stands_once():
    """From a Doc to a signed PDF filed in Drive: one chain in the skill, every step of it named once."""
    skill = SKILL.read_text()
    for step in ("open_pdf", "sign_pdf", "send_pdf_to_chat"):
        assert skill.count(f"`{step}`") == 1, step
