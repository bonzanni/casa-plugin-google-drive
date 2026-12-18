"""The descriptions the tools are served with: whole, the plugin's own words first."""
import inspect
import re

import pytest

import google_args
import server
from helpers import run

OWN_DOCS = {name: getattr(server, name).own_doc
            for name in ("search_files", "read_file_content", "list_recent_files", "update_file", "copy_file",
                         "trash_file")}


def served():
    return {tool.name: tool for tool in run(server.mcp.list_tools)}


def test_every_description_arrives_whole():
    for tool in run(server.mcp.list_tools):
        assert 0 < len(tool.description) <= server.DESCRIPTION_LIMIT == 2_000, tool.name


def test_the_plugins_words_come_first():
    for name in ("search_files", "read_file_content", "list_recent_files", "update_file", "copy_file", "trash_file"):
        own = inspect.cleandoc(OWN_DOCS[name])
        assert own and served()[name].description.startswith(own), name


@pytest.mark.parametrize("name", ["search_files", "list_recent_files", "get_file_metadata"])
def test_lookups_say_how_to_ask_for_content_snippets(name):
    tool = served()[name]
    assert tool.description.startswith(
        "Gives no contentSnippet (a piece of the file's text) unless asked: pass snippetVerbosity, or"
        " excludeContentSnippets false; Google's default in the text below does not apply here.")
    arguments = tool.input_schema["properties"]
    assert arguments["excludeContentSnippets"]["description"] == (
        "Here a content snippet, a piece of the file's text, is left out unless asked for: pass false to get it"
        " at Google's usual length.")
    own = arguments["snippetVerbosity"]["description"]
    assert own == (
        "Asks for a content snippet, a piece of the file's text, which is left out by default here, and says how"
        ' long: "BRIEF" | "MEDIUM" | "DETAILED" | "MAX_ALLOWED". Not together with excludeContentSnippets true.')
    # The lengths are Google's own, all but the one that means "not said".
    googles = google_args.ARGUMENTS[name]["snippetVerbosity"].partition("Takes: ")[2]
    assert re.findall(r'"(\w+)"', googles) == ["UNSPECIFIED", *re.findall(r'"(\w+)"', own)]


def test_what_google_says_beyond_the_limit_is_with_the_argument_it_is_about():
    schema = served()["search_files"].input_schema["properties"]["query"]["description"]
    assert google_args.DESCRIPTIONS["search_files"] in schema
    schema = served()["read_file_content"].input_schema["properties"]["fileId"]["description"]
    assert google_args.DESCRIPTIONS["read_file_content"] in schema
    # and the plugin's own words say where it is
    assert inspect.cleandoc(OWN_DOCS["search_files"]).endswith("all of it is in query's description.")
    assert inspect.cleandoc(OWN_DOCS["read_file_content"]).endswith(
        "All of Google's text about this tool is in fileId's description.")


def test_search_files_says_the_query_syntax_in_short():
    assert served()["search_files"].description.startswith(inspect.cleandoc(OWN_DOCS["search_files"]))
    assert inspect.cleandoc(OWN_DOCS["search_files"]).endswith(
        "Query syntax in short: title contains 'x', fullText contains 'x', mimeType = '...', parentId = 'id', "
        "'id' in ancestors, modifiedTime > '2026-01-31T00:00:00Z', joined with and, or, not; all of it is in "
        "query's description.")


def test_googles_text_is_cut_after_a_full_sentence():
    description = served()["search_files"].description
    google = description[len(inspect.cleandoc(OWN_DOCS["search_files"])) + 1:]
    assert google and google.endswith(".") and google_args.DESCRIPTIONS["search_files"].startswith(google)
    assert len(google) < len(google_args.DESCRIPTIONS["search_files"])


def test_a_description_over_the_limit_with_nowhere_for_the_rest_is_refused():
    def search_files(query: str = "") -> str:
        """Own words."""
    with pytest.raises(AssertionError, match="search_files"):
        server._google_described(search_files)
