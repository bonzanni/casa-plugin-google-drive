"""The summaries Casa's approval cards are written from (the manifest's protectedTools, Task 17), and which
served tools say they are behind the tap."""
import string

import server
from helpers import run

# The protected tools this server serves itself, one set per stage; the two erase tools are the sign-in library's.
DRIVE_TAPPED = {"share_file", "share_file_by_link", "allow_reading", "add_comment_reply", "resolve_comment_thread"}
SHEETS_TAPPED = {"add_sheet_comment"}
DOCS_TAPPED = {"add_image_to_doc"}
TAPPED = DRIVE_TAPPED | SHEETS_TAPPED | DOCS_TAPPED
# Each stage's cards, as the server writes them.
SHEETS_CARDS = {"add_sheet_comment": 'Comment on {tab} {cell} in "{current_title}": {content}'}
DOCS_CARDS = {"add_image_to_doc": 'Put an image in "{current_title}", as a new one or in the place of another:'
                                     ' {image_url}'}
# What a protected tool's description says; the word alone is no sign: kinds such as addProtectedRange hold it.
PROTECTED = "Protected: requires the user's tap-approval."


def served() -> dict:
    return {tool.name: tool for tool in run(server.mcp.list_tools)}


def placeholders(summary: str) -> set[str]:
    return {name for _, name, _, _ in string.Formatter().parse(summary) if name is not None}


def test_the_summaries_are_the_fixed_ones():
    assert server.CARD_SUMMARIES == {
        "share_file": 'Share the Drive file "{current_title}" in "{current_folder}" as {role}',
        "share_file_by_link": 'Anyone with the link can open the Drive file "{current_title}" in "{current_folder}"'
                              ' as {role}',
        "allow_reading": "Let the assistant read a Drive file from outside your organisation ({tool})",
        "add_comment_reply": 'Reply to a comment on "{current_title}": {replyContent}',
        "resolve_comment_thread": '{operation} a comment thread on "{current_title}"',
        **SHEETS_CARDS, **DOCS_CARDS,
    }


def test_each_summary_names_only_arguments_the_tool_takes():
    """Every slot of a card is an argument of that tool which every call gives: a slot naming anything else
    would stay empty, or show what the call does not do."""
    tools = served()
    for name, summary in server.CARD_SUMMARIES.items():
        schema = tools[name].input_schema
        assert placeholders(summary), name
        assert placeholders(summary) <= set(schema["properties"]), name
        assert placeholders(summary) <= set(schema["required"]), name


def test_exactly_the_tapped_tools_say_they_are_protected():
    """Guard 1 on the server's side: the tools with a card are the tapped ones, each says so, and no other
    tool claims a tap it does not get."""
    assert set(server.CARD_SUMMARIES) == TAPPED
    protected = {name for name, tool in served().items() if PROTECTED in tool.description}
    assert protected == TAPPED
