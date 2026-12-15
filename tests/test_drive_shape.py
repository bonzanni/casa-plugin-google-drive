"""Google's Drive shapes, on recorded answers."""
import json
import textwrap
from pathlib import Path

import pytest

import drive_shape as ds
import google_args
import google_kinds

FIXTURES = Path(__file__).parent / "fixtures"


def load(name):
    return json.loads((FIXTURES / f"{name}.json").read_text())


def check(kind, **expected):
    raw = load(f"get_file_metadata_{kind}")
    got = ds.facts(raw)
    assert got == ds.FileFacts(
        id=raw["id"], title=raw["title"], mime_type=raw["mimeType"], etag=raw["etag"], link=raw["viewUrl"],
        trashed=raw["trashed"], modified=raw.get("modifiedTime"), **expected)
    return got


def test_facts_of_pdf():
    got = check("pdf", size=20751, parent_id="1k9yoKdqmuvHieT76ED-MPgha9zVViIAQ", externality="NOT_EXTERNAL",
                owner="Operator Example")
    assert got.title == "Report.pdf" and got.mime_type == "application/pdf" and got.trashed is False


def test_facts_of_text():
    check("text", size=43, parent_id="1k9yoKdqmuvHieT76ED-MPgha9zVViIAQ", externality="NOT_EXTERNAL",
          owner="Operator Example")


def test_facts_of_folder():
    got = check("folder", size=None, parent_id="1k9yoKdqmuvHieT76ED-MPgha9zVViIAQ", externality="NOT_EXTERNAL",
                owner="Operator Example")
    assert ds.is_folder(got.mime_type)


def test_facts_of_at_top_of_my_drive():
    check("at_top_of_my_drive", size=None, parent_id="0ABlJ5EWkEHzBGr1OLA", externality="NOT_EXTERNAL",
          owner="Operator Example")


def test_facts_of_google_doc():
    got = check("google_doc", size=1230, parent_id="1wov_PwY4cOt48PqoBgx7GCra30AAmRLQ", externality="NOT_EXTERNAL",
                owner="Operator Example")
    assert got.mime_type == ds.GOOGLE_DOC


def test_facts_of_google_sheet():
    got = check("google_sheet", size=8844, parent_id=None, externality="OWNED_EXTERNALLY", owner="sam")
    assert got.mime_type == ds.GOOGLE_SHEET


def test_facts_of_shared_outside():
    check("shared_outside", size=72, parent_id="12sq-zcqvkSnuC0VXmY2jQpoDgrHMauvT", externality="SHARED_EXTERNALLY",
          owner="Operator Example")


def test_facts_of_shared_by_link():
    check("shared_by_link", size=89, parent_id="1k9yoKdqmuvHieT76ED-MPgha9zVViIAQ", externality="SHARED_EXTERNALLY",
          owner="Operator Example")


def test_facts_of_folder_shared_outside():
    check("folder_shared_outside", size=None, parent_id="1k9yoKdqmuvHieT76ED-MPgha9zVViIAQ",
          externality="SHARED_EXTERNALLY", owner="Operator Example")


def test_facts_of_owned_outside():
    got = check("owned_outside", size=8844, parent_id=None, externality="OWNED_EXTERNALLY", owner="sam")
    assert got.parent_id is None


def test_facts_when_google_leaves_things_out():
    """A search entry has no owner's name and no externality state."""
    entry = ds.files_of(load("search_files"))[0]
    got = ds.facts(entry)
    assert got.externality is None and got.owner == "" and got.size == 35 and got.title == "Draft.md"


def test_search_pages():
    page = load("search_files")
    assert [f["title"] for f in ds.files_of(page)] == ["Draft.md", "Ideas.md"]
    assert ds.next_page(page) == page["nextPageToken"] != ""
    assert ds.next_page(load("search_files_last_page")) == ""


def test_an_empty_search_has_no_files():
    assert ds.files_of(load("search_files_empty")) == []
    assert ds.next_page(load("search_files_empty")) == ""


def test_people_with_access_lists_everyone_google_lists():
    assert ds.people_with_access(load("get_file_permissions_person")) == [
        "jo jo@example.org (reader)", "operator operator@example.com (owner)"]
    assert ds.people_with_access(load("get_file_permissions_link")) == [
        "anyone with the link (reader)", "operator operator@example.com (owner)"]
    assert ds.ANYONE_WITH_LINK == load("get_file_permissions_link")["permissions"][0]["id"]


def test_people_with_access_uses_whichever_name_it_has():
    got = ds.people_with_access({"permissions": [
        {"emailAddress": "a@example.org", "role": "writer", "type": "user"},
        {"displayName": "Group", "role": "reader", "type": "group"}]})
    assert got == ["a@example.org (writer)", "Group (reader)"]
    assert ds.people_with_access({}) == []


def test_text_and_google_kinds():
    assert ds.is_text("text/markdown") and ds.is_text("text/plain") and ds.is_text("application/json")
    assert not ds.is_text("application/pdf") and not ds.is_text(ds.GOOGLE_DOC)
    assert ds.is_google_file(ds.GOOGLE_DOC) and ds.is_google_file(ds.FOLDER) and not ds.is_google_file("text/plain")
    assert ds.is_folder(ds.FOLDER) and not ds.is_folder(ds.GOOGLE_DOC)
    assert ds.EXPORTS[ds.GOOGLE_DOC] == {
        "application/pdf": ".pdf",
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document": ".docx",
        "text/plain": ".txt"}
    assert ds.EXPORTS[ds.GOOGLE_SHEET] == {
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet": ".xlsx",
        "application/pdf": ".pdf", "text/csv": ".csv"}
    assert ds.DEFAULT_EXPORT[ds.GOOGLE_DOC] == "application/pdf"
    assert ds.DEFAULT_EXPORT[ds.GOOGLE_SHEET].endswith("spreadsheetml.sheet")
    assert ds.METADATA_ARGS == {"includeRichMetadata": True, "includeExternalityState": True}


def made_by(module, monkeypatch):
    """What the code in `module`'s docstring makes, run from the repo's root."""
    monkeypatch.chdir(Path(__file__).parents[1])
    made = {}
    exec(textwrap.dedent(module.__doc__.split(":\n\n", 1)[1]), made)
    return made


def test_every_google_tool_has_descriptions(monkeypatch):
    """google_args.py is what its docstring's code makes of the recorded tools/lists: Drive's, Sheets' and Docs'."""
    made = made_by(google_args, monkeypatch)
    names = [t["name"] for name in ("tools_list", "sheets_tools_list", "docs_tools_list") for t in load(name)["tools"]]
    assert len(names) == len(set(names)) == 18 + 9 + 2
    assert set(google_args.ARGUMENTS) == set(google_args.DESCRIPTIONS) == set(names)
    assert google_args.ARGUMENTS == made["arguments"] and google_args.DESCRIPTIONS == made["descriptions"]
    assert google_args.DESCRIPTIONS["update_spreadsheet"] == "Applies one or more updates to the spreadsheet."
    assert google_args.DESCRIPTIONS["update_doc"] == (
        "Updates a document using batch update requests. It accepts a `documents.batchUpdate` request (as JSON).")


def test_the_kinds_are_what_the_docstring_makes_of_the_catalogues(monkeypatch):
    made = made_by(google_kinds, monkeypatch)
    assert google_kinds.KINDS == made["kinds"]
    assert len(google_kinds.KINDS["sheets"]) == 74 and len(google_kinds.KINDS["docs"]) == 48
    assert list(google_kinds.KINDS["sheets"])[0] == "updateSpreadsheetProperties"
    assert google_kinds.KINDS["docs"]["deleteTab"].startswith("Deletes a document tab.")
    assert google_kinds.KINDS["docs"]["deleteSuggestion"].endswith("ID of the suggestion to delete.")
    assert "Escaping" not in google_kinds.KINDS["docs"]["deleteSuggestion"]
