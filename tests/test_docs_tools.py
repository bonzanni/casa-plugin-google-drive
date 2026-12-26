"""Google Docs' seven tools (Docs design 2 to 6a): read_doc, replace_in_doc, add_to_doc, add_image_to_doc behind the
tap, update_doc, comment_on_doc and settle_doc_suggestions.

Google's Docs server is `fakes["docs"]`; Drive is `Drive` (tests/test_server_writes.py), which answers the details
and the permissions by file ID, behind the real sign-in (`served`). What is checked is where a call leaves the plugin:
the calls each of Google's servers received, with their arguments and their answer to Google's prompt, and the text
the agent gets. The documents are Google's recorded answers (tests/fixtures/docs_*.json); the requests each tool
sends are its plan's (`doc_edits`, tested on its own), made from the same read.
"""
import copy
import inspect
import json
from datetime import datetime, timezone

import anyio
import pytest
from mcp import Client
from casa_google_signin import ConfirmationRequired, GoogleSignInNeeded, GoogleToolError, GoogleUnavailable

import doc_edits
import doc_model
import doc_threads
import docs_tools
import google_args
import raw_edits
import server
from docs_made import made, paragraph, tab, text
from drive_shape import GOOGLE_DOC
from helpers import run
from outcomes import CHECK, NotConfirmed, NotDone
from test_server_writes import (DOC, EVERYONE, MD, NO_ANSWER, PERSON, SHARED_OUTSIDE, Drive, asked, details_call,
                                people_call, plain, recorded)

READ = recorded("docs_read_footer_table.json")          # "stage3-plan", revision rev-1, one tab
WORD = recorded("docs_read_word.json")                  # a Word file read_doc reads
TWO_TABS = recorded("docs_read_two_tabs.json")
CLAUSES = recorded("docs_recorded_edits.json")["279"]   # headings numbered by a list, then a last paragraph
DONE = recorded("docs_update_done.json")
REFUSED = recorded("docs_update_refused.json")          # a refused batch as an ordinary answer (raw 049)
DOC_ID, WORD_ID = READ["content"]["documentId"], WORD["content"]["documentId"]
TITLE, REVISION, AFTER = READ["content"]["title"], READ["content"]["revisionId"], "rev-after"
DOCX = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
URL = "https://example.org/images/logo.png"
IMAGE_ID = "kix.ef7lz2kmc0au"
FOOTER = "kix.nc1jp4r8aedl"                             # the footer's ID, as read_doc lists it
CARD = 'Put an image in "{current_title}", as a new one or in the place of another: {image_url}'
# Google's words for a write planned on an older revision (raw 036), with the revision replaced.
STALE = f"The required revision ID '{REVISION}' does not match the latest revision."
LOOK = "read the document: read_doc"
TWICE = " Read the document first: sent again, the change could land twice."
TAB = "t.0"

assert (DOC_ID, TITLE, REVISION) == ("1doc", "stage3-plan", "rev-1") and AFTER != REVISION
assert DONE["writeControl"]["requiredRevisionId"] and REFUSED["replies"][0]["errors"]


def doc_of(answer: dict) -> doc_model.Doc:
    return doc_model.read(answer)


# Each write: its tool, its arguments, the plan it sends (from the document it reads) and what it says it was
# doing. update_doc reads nothing: its requests are the call's own.
INSERT = {"insertText": {"location": {"index": 1, "tabId": TAB}, "text": "Hello "}}
BOLD = {"updateTextStyle": {"range": {"startIndex": 1, "endIndex": 6, "tabId": TAB}, "textStyle": {"bold": True},
                            "fields": "bold"}}
CASES = {
    "replace_in_doc": ("replace_in_doc",
                       dict(documentId=DOC_ID, replacements=[{"old_text": "Body after.", "new_text": "Body later."}]),
                       lambda doc: doc_edits.plan_replacements(doc, [{"old_text": "Body after.",
                                                                      "new_text": "Body later."}]),
                       "Changing the text"),
    "replace_in_doc, every place": ("replace_in_doc",
                                    dict(documentId=DOC_ID, replacements=[{"old_text": "o", "new_text": "0",
                                                                           "all": True}], tabId=TAB),
                                    lambda doc: doc_edits.plan_replacements(
                                        doc, [{"old_text": "o", "new_text": "0", "all": True}], tab=TAB),
                                    "Changing the text"),
    "add_to_doc": ("add_to_doc",
                   dict(documentId=DOC_ID, paragraphs=[{"text": "New one", "style": "body"},
                                                       {"text": "A point", "style": "bullet"}],
                        after_text="Body after."),
                   lambda doc: doc_edits.plan_paragraphs(doc, [{"text": "New one", "style": "body"},
                                                               {"text": "A point", "style": "bullet"}],
                                                         after_text="Body after."),
                   "Adding the text"),
    "add_image_to_doc": ("add_image_to_doc",
                         dict(documentId=DOC_ID, image_url=URL, current_title=TITLE, at_end=True, width=120.0),
                         lambda doc: doc_edits.plan_image(doc, URL, at_end=True, width=120),
                         "Adding the image"),
    "add_image_to_doc, into an empty paragraph": (
        "add_image_to_doc", dict(documentId=DOC_ID, image_url=URL, current_title=TITLE, at_index=30, revision=REVISION),
        lambda doc: doc_edits.plan_image(doc, URL, at_index=30), "Adding the image"),
    "add_image_to_doc, after a footer's paragraph": (
        "add_image_to_doc", dict(documentId=DOC_ID, image_url=URL, current_title=TITLE, at_index=0, segment=FOOTER,
                                 revision=REVISION, height=20.0),
        lambda doc: doc_edits.plan_image(doc, URL, at_index=0, segment=FOOTER, height=20), "Adding the image"),
    "add_image_to_doc, replacing": ("add_image_to_doc",
                                    dict(documentId=DOC_ID, image_url=URL, current_title=TITLE, replaces=IMAGE_ID),
                                    lambda doc: doc_edits.plan_image_swap(doc, URL, IMAGE_ID),
                                    "Replacing the image"),
    "update_doc": ("update_doc", dict(documentId=DOC_ID, requests=[INSERT, BOLD], revision=REVISION), None,
                   "Editing the document"),
}
PLANNED = [case for case in CASES if CASES[case][2]]
IMAGES = [case for case in CASES if CASES[case][0] == "add_image_to_doc"]
WHAT_IS_SENT = {case: CASES[case][0] for case in CASES}


@pytest.fixture
def fake():
    """Google's Drive, holding the documents' details: nobody outside can open them."""
    drive = Drive()
    for answer in (READ, WORD, TWO_TABS, CLAUSES):
        held = plain(DOC, id=answer["content"]["documentId"], title=answer["content"]["title"])
        drive.files[held["id"]] = held
        drive.people[held["id"]] = PERSON
    drive.files[WORD_ID]["mimeType"] = DOCX
    return drive


def called(tool: str, arguments: dict):
    """The tool's result as Claude Code gets it, through the server and the SDK's handling of arguments."""
    async def call():
        async with Client(server.mcp, mode="legacy") as client:
            return await client.call_tool(tool, arguments)
    return anyio.run(call)


def sdk(tool: str, arguments: dict) -> str:
    result = called(tool, arguments)
    assert not result.is_error, result.content
    return result.content[0].text


def sdk_error(tool: str, arguments: dict) -> str:
    result = called(tool, arguments)
    opening = f"Error executing tool {tool}: "
    assert result.is_error and result.content[0].text.startswith(opening), result.content
    return result.content[0].text.removeprefix(opening)


def no_calls(fakes) -> bool:
    return all(f.calls == [] for f in fakes.values())


def done(count: int) -> dict:
    """Google's recorded receipt for a batch of `count` requests, with a new revision of its own."""
    receipt = copy.deepcopy(DONE)
    receipt["replies"][0]["api_replies"] = [{} for _ in range(count)]
    receipt["writeControl"]["requiredRevisionId"] = AFTER
    return receipt


def plan_of(case: str, answer: dict = READ) -> doc_edits.Plan | None:
    plan = CASES[case][2]
    return plan(doc_of(answer)) if plan else None


def requests_of(case: str) -> list:
    plan = plan_of(case)
    return plan.requests if plan else CASES[case][1]["requests"]


def write_call(case: str, revision: str = REVISION) -> tuple:
    """The one write Google's Docs server gets: the requests, tied to the revision read, its prompt answered once."""
    return ("update_doc", {"documentId": DOC_ID, "requests": requests_of(case),
                           "writeControl": {"requiredRevisionId": revision}}, "once")


READ_CALL = ("read_doc", {"documentId": DOC_ID}, "none")


def set_answers(fakes, case: str, receipt=None, read=READ):
    fakes["docs"].answers["read_doc"] = copy.deepcopy(read)
    fakes["docs"].answers["update_doc"] = receipt if receipt is not None else done(len(requests_of(case)))


def docs_calls_of(case: str, *writes) -> list:
    return ([READ_CALL] if CASES[case][2] else []) + list(writes)


def drive_before(case: str) -> list:
    """What Drive is asked before the write: the image tools check the title on the card."""
    return [details_call(DOC_ID)] if case in IMAGES else []


def failing(case: str) -> NotConfirmed | NotDone:
    tool, arguments, *_ = CASES[case]
    with pytest.raises((NotConfirmed, NotDone)) as raised:
        run(getattr(docs_tools, tool), **arguments)
    return raised.value


# ── The writes, as Google gets them ────────────────────────────────────────────────────────────

@pytest.mark.parametrize("case", list(CASES))
def test_each_write_reads_once_then_writes_once_tied_to_that_revision(served, fakes, case):
    tool, arguments, _, _ = CASES[case]
    set_answers(fakes, case)
    got = json.loads(sdk(tool, arguments))
    assert fakes["docs"].calls == docs_calls_of(case, write_call(case))
    assert fakes["sheets"].calls == []
    # Drive: the title on the card before an image, then who can open the document; never answering Google.
    assert fakes["drive"].calls == drive_before(case) + [details_call(DOC_ID)]
    plan = plan_of(case)
    if plan:
        assert got == {"content_origin": server.THIRD_PARTY, "status": "done", **plan.result}
    else:
        assert got == {"content_origin": server.THIRD_PARTY, "status": "done",
                       "replies": done(2)["replies"][0]["api_replies"]}


@pytest.mark.parametrize("case", list(CASES))
def test_no_result_but_read_docs_holds_a_revision(served, fakes, case):
    tool, arguments, _, _ = CASES[case]
    set_answers(fakes, case)
    text = sdk(tool, arguments)
    assert REVISION not in text and AFTER not in text
    fakes["docs"].answers["read_doc"] = copy.deepcopy(READ)
    assert REVISION in sdk("read_doc", dict(documentId=DOC_ID))


def test_a_note_of_the_plan_reaches_the_agent_as_it_is(served, fakes):
    """A clause added after the last numbered heading has no number, and the result says so."""
    paragraphs = [{"text": "Notices", "style": "heading 2"}, {"text": "Text.", "style": "body"}]
    plan = doc_edits.plan_paragraphs(doc_of(CLAUSES), paragraphs, after_text="Last para.")
    assert "has no number" in plan.result["note"]
    fakes["docs"].answers["read_doc"] = copy.deepcopy(CLAUSES)
    fakes["docs"].answers["update_doc"] = done(len(plan.requests))
    document = CLAUSES["content"]["documentId"]
    got = json.loads(sdk("add_to_doc", dict(documentId=document, paragraphs=paragraphs, after_text="Last para.")))
    assert got["note"] == plan.result["note"]
    assert fakes["docs"].calls[1] == ("update_doc", {
        "documentId": document, "requests": plan.requests,
        "writeControl": {"requiredRevisionId": CLAUSES["content"]["revisionId"]}}, "once")


SUGGESTING = ["replace_in_doc", "add_to_doc", "update_doc"]            # keys of CASES


@pytest.mark.parametrize("case", SUGGESTING)
def test_a_suggested_write_is_the_same_requests_in_suggest_mode_tied_to_the_read(served, fakes, case):
    tool, arguments, _, _ = CASES[case]
    set_answers(fakes, case)
    got = json.loads(sdk(tool, {**arguments, "suggest": True}))
    assert fakes["docs"].calls[-1] == ("update_doc", {
        "documentId": DOC_ID, "requests": requests_of(case),
        "writeControl": {"requiredRevisionId": REVISION, "writeMode": "SUGGEST"}}, "once")
    assert got["status"] == "done" and got["suggested"] is True
    assert not {"places_changed", "changed", "added"} & set(got)       # nothing reads as a change made
    plan = plan_of(case)
    if plan:        # the plan's own result, under the names of SUGGESTED_KEYS
        assert {docs_tools.SUGGESTED_KEYS.get(key, key): value for key, value in plan.result.items()
                if key != "note"}.items() <= got.items()
    assert got["note"].startswith(docs_tools.SUGGESTED_NOTE + (
        docs_tools.LAST_PARAGRAPH_NOTE if tool == "add_to_doc" else ""))


def test_a_suggested_write_is_done_on_googles_recorded_receipt(served, fakes):
    set_answers(fakes, "update_doc", receipt=recorded("docs_thread_receipts.json")["suggest"])
    got = json.loads(sdk("update_doc", dict(documentId=DOC_ID, requests=[INSERT] * 11, revision=REVISION,
                                            suggest=True)))
    assert got["status"] == "done" and got["suggested"] is True


def test_the_suggestion_note_leads_and_a_plans_own_note_follows(served, fakes):
    paragraphs = [{"text": "Notices", "style": "heading 2"}, {"text": "Text.", "style": "body"}]
    plan = doc_edits.plan_paragraphs(doc_of(CLAUSES), paragraphs, after_text="Last para.")
    set_answers(fakes, "add_to_doc", receipt=done(len(plan.requests)), read=CLAUSES)
    got = json.loads(sdk("add_to_doc", dict(documentId=CLAUSES["content"]["documentId"], paragraphs=paragraphs,
                                            after_text="Last para.", suggest=True)))
    assert got["note"] == (docs_tools.SUGGESTED_NOTE + docs_tools.LAST_PARAGRAPH_NOTE
                           + " Once accepted: " + plan.result["note"])


def test_a_link_a_suggested_replacement_would_make_is_said_of_the_accepted_document(served, fakes):
    read = made(tab(TAB, "Tab 1", paragraph("See ", text("Section 1", link={"url": "https://a.example/1"}), ".")))
    replacements = [{"old_text": "Section 1", "new_text": "Section 78"}]
    plan = doc_edits.plan_replacements(doc_of(read), replacements)
    set_answers(fakes, "replace_in_doc", receipt=done(len(plan.requests)), read=read)
    got = json.loads(sdk("replace_in_doc", dict(documentId=DOC_ID, replacements=replacements, suggest=True)))
    assert got["note"] == docs_tools.SUGGESTED_NOTE + ' Once accepted: "Section 78" now links to https://a.example/1'


def test_a_suggested_replace_all_counts_places_suggested_not_changed(served, fakes):
    receipt = done(1)
    receipt["replies"][0]["api_replies"] = [{"replaceAllText": {"occurrencesChanged": 3}}]
    set_answers(fakes, "update_doc", receipt=receipt)
    got = json.loads(sdk("update_doc", dict(documentId=DOC_ID, requests=[carrying("replaceAllText", "y")],
                                            revision=REVISION, suggest=True)))
    assert got["notes"] == ["Request 1 (replaceAllText): 3 places suggested."]


@pytest.mark.parametrize("nothing", [{"replaceAllText": {}}, {"replaceAllText": {"occurrencesChanged": 0}}, {}])
def test_a_suggested_replace_all_that_matched_nothing_says_no_suggestion_was_made(served, fakes, nothing):
    receipt = done(2)
    receipt["replies"][0]["api_replies"] = [nothing, nothing]
    set_answers(fakes, "update_doc", receipt=receipt)
    requests = [carrying("replaceAllText", "y")] * 2
    got = json.loads(sdk("update_doc", dict(documentId=DOC_ID, requests=requests, revision=REVISION, suggest=True)))
    assert got == {"content_origin": server.THIRD_PARTY, "status": "done", "replies": [nothing, nothing],
                   "notes": ["Request 1 (replaceAllText): nothing matched.",
                             "Request 2 (replaceAllText): nothing matched."],
                   "note": "Nothing matched, so no suggestion was made."}


def test_a_suggested_batch_with_one_replace_all_that_matched_is_a_suggestion(served, fakes):
    receipt = done(2)
    receipt["replies"][0]["api_replies"] = [{"replaceAllText": {}}, {"replaceAllText": {"occurrencesChanged": 1}}]
    set_answers(fakes, "update_doc", receipt=receipt)
    got = json.loads(sdk("update_doc", dict(documentId=DOC_ID, requests=[carrying("replaceAllText", "y")] * 2,
                                            revision=REVISION, suggest=True)))
    assert got["suggested"] is True and got["note"] == docs_tools.SUGGESTED_NOTE


def test_without_suggest_the_result_has_no_suggested_key(served, fakes):
    set_answers(fakes, "replace_in_doc")
    assert "suggested" not in json.loads(sdk("replace_in_doc", CASES["replace_in_doc"][1]))


def test_an_image_takes_no_suggest(served, fakes):
    assert "suggest" in sdk_error("add_image_to_doc", {**CASES["add_image_to_doc"][1], "suggest": True})
    assert no_calls(fakes)


PENDING = made(tab(TAB, "Tab 1", paragraph("Keep ", text("new", inserted="s.1"), " words here.")))


def test_a_suggestion_inside_a_pending_suggestion_is_refused_and_nothing_is_written(served, fakes):
    set_answers(fakes, "replace_in_doc", read=PENDING)
    replacements = [{"old_text": "new", "new_text": "other"}]
    said = sdk_error("replace_in_doc", dict(documentId=DOC_ID, replacements=replacements, suggest=True))
    assert "it is in a suggestion somebody still has to accept or reject" in said
    assert fakes["docs"].calls == [READ_CALL]


def test_a_suggestion_beside_a_pending_suggestion_is_written(served, fakes):
    replacements = [{"old_text": "words", "new_text": "terms"}]
    plan = doc_edits.plan_replacements(doc_of(PENDING), replacements)
    set_answers(fakes, "replace_in_doc", receipt=done(len(plan.requests)), read=PENDING)
    sdk("replace_in_doc", dict(documentId=DOC_ID, replacements=replacements, suggest=True))
    assert fakes["docs"].calls == [READ_CALL, ("update_doc", {
        "documentId": DOC_ID, "requests": plan.requests,
        "writeControl": {"requiredRevisionId": REVISION, "writeMode": "SUGGEST"}}, "once")]


TOUCHES = "Beside a pending insertion or deletion Google makes one suggestion of the two"


def test_a_suggestion_that_touches_a_pending_suggestion_is_refused_and_nothing_is_written(served, fakes):
    """Issue #35: Google gives it the pending one's ID, so the two can only be settled together."""
    set_answers(fakes, "replace_in_doc", read=PENDING)
    replacements = [{"old_text": " words", "new_text": ""}]
    said = sdk_error("replace_in_doc", dict(documentId=DOC_ID, replacements=replacements, suggest=True))
    assert said.startswith('Not done: Replacement 1: " words": as a suggestion it would stand') and TOUCHES in said
    assert fakes["docs"].calls == [READ_CALL]


def test_the_same_change_made_directly_is_written(served, fakes):
    replacements = [{"old_text": " words", "new_text": ""}]
    plan = doc_edits.plan_replacements(doc_of(PENDING), replacements)
    set_answers(fakes, "replace_in_doc", receipt=done(len(plan.requests)), read=PENDING)
    sdk("replace_in_doc", dict(documentId=DOC_ID, replacements=replacements))
    assert [tool for tool, _, _ in fakes["docs"].calls] == ["read_doc", "update_doc"]


ENDS_IN_ONE = made(tab(TAB, "Tab 1", paragraph("Keep", text(" new", inserted="s.1"))))


def test_suggested_paragraphs_that_would_touch_a_pending_suggestion_are_refused_and_not_written(served, fakes):
    set_answers(fakes, "add_to_doc", read=ENDS_IN_ONE)
    said = sdk_error("add_to_doc", dict(documentId=DOC_ID, paragraphs=[{"text": "Mine", "style": "body"}],
                                        after_text="Keep", suggest=True))
    assert said.startswith("Not done: As a suggestion the new paragraphs would stand") and TOUCHES in said
    assert fakes["docs"].calls == [READ_CALL]


@pytest.mark.parametrize("key", ["suggestedParagraphStyleChanges", "suggestedBulletChanges"])
@pytest.mark.parametrize("suggest", [False, True])
def test_splitting_a_paragraph_with_a_suggested_style_or_list_is_refused_and_not_written(served, fakes, key,
                                                                                         suggest):
    line = paragraph("First")
    line["paragraph"][key] = {"s.9": {}}
    set_answers(fakes, "replace_in_doc", read=made(tab(TAB, "Tab 1", line, paragraph("Next."))))
    replacements = [{"old_text": "First", "new_text": "First\nMine"}]
    said = sdk_error("replace_in_doc", dict(documentId=DOC_ID, replacements=replacements, suggest=suggest))
    assert "it is in a suggestion somebody still has to accept or reject" in said
    assert fakes["docs"].calls == [READ_CALL]


LINKED_DOC = made(tab(TAB, "Tab 1", paragraph("See ", text("linked word", underline=True,
                                                           link={"url": "https://example.com/"}), " here.")))


@pytest.mark.parametrize("suggest", [False, True])
def test_a_replacement_inside_linked_words_sets_their_link_only_when_direct(served, fakes, suggest):
    """A suggestion's link set on text inside linked words is a suggestion of its own (measured 2026-12-22)."""
    replacements = [{"old_text": "linked word", "new_text": "linked term"}]
    plan = doc_edits.plan_replacements(doc_of(LINKED_DOC), replacements, suggest=suggest)
    set_answers(fakes, "replace_in_doc", receipt=done(len(plan.requests)), read=LINKED_DOC)
    sdk("replace_in_doc", dict(documentId=DOC_ID, replacements=replacements, suggest=suggest))
    (_, sent, _), = fakes["docs"].calls[1:]
    assert sent["requests"] == plan.requests
    assert ('"link"' in json.dumps(sent["requests"])) is not suggest


@pytest.mark.parametrize("suggest", [False, True])
def test_paragraphs_added_after_linked_words_are_planned_alike_in_both_modes(served, fakes, suggest):
    """add_to_doc puts no text inside linked words: a new paragraph's look leaves the link out."""
    paragraphs = [{"text": "Mine", "style": "body"}]
    plan = doc_edits.plan_paragraphs(doc_of(LINKED_DOC), paragraphs, after_text="here.")
    set_answers(fakes, "add_to_doc", receipt=done(len(plan.requests)), read=LINKED_DOC)
    sdk("add_to_doc", dict(documentId=DOC_ID, paragraphs=paragraphs, after_text="here.", suggest=suggest))
    (_, sent, _), = fakes["docs"].calls[1:]
    assert sent["requests"] == plan.requests


ONE_INSERTION = made(tab(TAB, "Tab 1", paragraph(text("First\n", inserted="s.1")),
                         paragraph(text("Second", inserted="s.1"))))


@pytest.mark.parametrize("suggest", [False, True])
def test_an_addition_inside_a_suggested_insertion_of_several_paragraphs_is_refused_and_not_written(served, fakes,
                                                                                                   suggest):
    set_answers(fakes, "add_to_doc", read=ONE_INSERTION)
    said = sdk_error("add_to_doc", dict(documentId=DOC_ID, paragraphs=[{"text": "Mine", "style": "body"}],
                                        before_text="Second", suggest=suggest))
    shown = f'"{doc_model.INSERTED}First{doc_model.END_OF_SUGGESTION}"'
    assert said == "Not done: " + doc_edits.END_SUGGESTED.format(text=shown)
    assert fakes["docs"].calls == [READ_CALL]


def test_words_of_several_looks_replaced_are_named_in_the_note(served, fakes):
    replacements = [{"old_text": "very bold word", "new_text": "term"}]
    plan = doc_edits.plan_replacements(doc_of(READ), replacements)
    fakes["docs"].answers["read_doc"] = copy.deepcopy(READ)
    fakes["docs"].answers["update_doc"] = done(len(plan.requests))
    got = json.loads(sdk("replace_in_doc", dict(documentId=DOC_ID, replacements=replacements)))
    assert got == {"content_origin": server.THIRD_PARTY, "status": "done", **plan.result}
    assert got["note"].startswith(doc_edits.MIXED)


@pytest.mark.parametrize("case", [case for case in CASES if case not in IMAGES])
def test_a_document_shared_outside_names_its_people(served, fakes, case):
    tool, arguments, _, _ = CASES[case]
    fakes["drive"].files[DOC_ID] = dict(SHARED_OUTSIDE, id=DOC_ID, mimeType=GOOGLE_DOC)
    set_answers(fakes, case)
    got = json.loads(sdk(tool, arguments))
    assert got["outside"] == server.OUTSIDE_SHARED.format(who=EVERYONE)
    assert fakes["drive"].calls == [details_call(DOC_ID), people_call(DOC_ID)]


def test_an_image_in_a_document_shared_outside_names_its_people(served, fakes):
    fakes["drive"].files[DOC_ID] = [plain(DOC, id=DOC_ID, title=TITLE),
                                    dict(SHARED_OUTSIDE, id=DOC_ID, title=TITLE, mimeType=GOOGLE_DOC)]
    set_answers(fakes, "add_image_to_doc")
    got = json.loads(sdk("add_image_to_doc", CASES["add_image_to_doc"][1]))
    assert got["outside"] == server.OUTSIDE_SHARED.format(who=EVERYONE)


# ── A write Google did not confirm, or never took ──────────────────────────────────────────────

def not_confirmed(case: str, words: str) -> str:
    _, _, plan, what = CASES[case]
    return f"Not confirmed: {what}.{words} {CHECK.format(look=LOOK)}" + (TWICE if plan else "")


@pytest.mark.parametrize("case", list(CASES))
def test_a_stale_revision_is_not_confirmed_in_googles_words_and_sent_once(served, fakes, case):
    set_answers(fakes, case, receipt=GoogleToolError(STALE))
    assert str(failing(case)) == not_confirmed(case, f" Google said: {STALE}")
    assert fakes["docs"].calls == docs_calls_of(case, write_call(case))
    assert fakes["drive"].calls == drive_before(case)


@pytest.mark.parametrize("case", list(CASES))
def test_a_batch_refused_in_an_ordinary_answer_is_not_confirmed_in_googles_words(served, fakes, case):
    set_answers(fakes, case, receipt=copy.deepcopy(REFUSED))
    words = " ".join(REFUSED["replies"][0]["errors"])
    assert str(failing(case)) == not_confirmed(case, f" Google said: {words}")
    assert fakes["docs"].calls == docs_calls_of(case, write_call(case))


# Answers that are no receipt of the batch: (the answer, from the receipt the batch would get).
NO_RECEIPTS = {
    "nothing": lambda receipt: {},
    "text": lambda receipt: {"text": "not data"},
    "no revision": lambda receipt: {"replies": receipt["replies"]},
    "an empty revision": lambda receipt: {**receipt, "writeControl": {"requiredRevisionId": ""}},
    "a reply too few": lambda receipt: {**receipt, "replies": [{
        **receipt["replies"][0], "api_replies": receipt["replies"][0]["api_replies"][1:]}]},
    "no errors list": lambda receipt: {**receipt, "replies": [{"api_replies": receipt["replies"][0]["api_replies"]}]},
}


@pytest.mark.parametrize("answer", list(NO_RECEIPTS))
@pytest.mark.parametrize("case", list(CASES))
def test_an_answer_that_is_no_receipt_is_not_confirmed_and_sent_once(served, fakes, case, answer):
    set_answers(fakes, case, receipt=NO_RECEIPTS[answer](done(len(requests_of(case)))))
    assert str(failing(case)) == not_confirmed(case, NO_ANSWER)
    assert fakes["docs"].calls == docs_calls_of(case, write_call(case))
    assert fakes["drive"].calls == drive_before(case)


@pytest.mark.parametrize("case", list(CASES))
def test_a_write_google_never_took_is_not_done(served, fakes, case):
    set_answers(fakes, case, receipt=GoogleUnavailable("Google did not answer."))
    assert str(failing(case)) == f"Not done: {CASES[case][3]}. Google did not answer."
    assert fakes["docs"].calls == docs_calls_of(case, write_call(case))


# ── What the plugin does not send ───────────────────────────────────────────────────────────────

def update_doc_calls(fakes) -> list:
    return [call for call in fakes["docs"].calls if call[0] == "update_doc"]


# A write that stops before it is sent: (the case, the arguments changed, the refusal after "Not done: ").
PLAN_REFUSALS = {
    "a passage not there": ("replace_in_doc", dict(replacements=[{"old_text": "Nowhere", "new_text": "x"}]),
                            "Replacement 1: " + doc_edits.NOT_FOUND.format(text='"Nowhere"') + doc_edits.NOTHING),
    "a passage in several places": ("replace_in_doc", dict(replacements=[{"old_text": "o", "new_text": "0"}]), None),
    "a style there is not": ("add_to_doc", dict(paragraphs=[{"text": "x", "style": "quote"}]),
                             "Paragraph 1: " + doc_edits.NO_SUCH_STYLE.format(style="quote",
                                                                              styles=", ".join(doc_edits.STYLES))),
    "no place": ("add_to_doc", dict(after_text=None, at_end=False), doc_edits.SAY_WHERE),
    "an address that is not https": ("add_image_to_doc", dict(image_url="http://example.org/a.png"),
                                     doc_edits.OPEN_ADDRESS),
    "a segment without a position": ("add_image_to_doc", dict(segment=FOOTER), doc_edits.SEGMENT_ALONE),
    "a position no paragraph starts at": ("add_image_to_doc, into an empty paragraph", dict(at_index=29),
                                          doc_edits.NOT_A_START.format(part="the body", index=29)),
    "an image there is not": ("add_image_to_doc, replacing", dict(replaces="kix.nope"),
                              doc_edits.NO_SUCH_IMAGE.format(image="kix.nope", images=IMAGE_ID)),
}


@pytest.mark.parametrize("refusal", list(PLAN_REFUSALS))
def test_a_plan_refused_sends_no_write(served, fakes, refusal):
    case, changed, said = PLAN_REFUSALS[refusal]
    tool, arguments, _, _ = CASES[case]
    set_answers(fakes, case)
    text = sdk_error(tool, {**arguments, **changed})
    assert text.startswith("Not done: ")
    if said:
        assert text == f"Not done: {said}"
    assert update_doc_calls(fakes) == [] and fakes["docs"].calls == [READ_CALL]


def test_the_sentences_of_a_document_that_is_not_the_one_approved():
    assert server.TITLE_CHANGED == ('the file is now "{title}", not what was approved, so {nothing}.'
                                    ' Read it again and ask again.')
    assert server.IN_THE_BIN == "the file is in the bin, so {nothing}."


# An image that is not the one approved: (Drive's details changed, the call's arguments changed, the refusal after
# "Not done: ").
NOT_APPROVED = {
    "renamed since": ({"title": "stage3-final"}, {},
                      server.TITLE_CHANGED.format(title="stage3-final", nothing="nothing was added")),
    "in the bin": ({"trashed": True}, {}, server.IN_THE_BIN.format(nothing="nothing was added")),
    "an empty title on the card": ({}, {"current_title": ""},
                                   server.TITLE_CHANGED.format(title=TITLE, nothing="nothing was added")),
    # The title is compared exactly: another case, a space more or an extension is another title.
    "the title in another case": ({}, {"current_title": TITLE.upper()},
                                  server.TITLE_CHANGED.format(title=TITLE, nothing="nothing was added")),
    "the title with a space more": ({}, {"current_title": TITLE + " "},
                                    server.TITLE_CHANGED.format(title=TITLE, nothing="nothing was added")),
    "the title with an extension": ({}, {"current_title": TITLE + ".docx"},
                                    server.TITLE_CHANGED.format(title=TITLE, nothing="nothing was added")),
    # The bin is looked at before the title.
    "in the bin, renamed since": ({"trashed": True, "title": "Old"}, {},
                                  server.IN_THE_BIN.format(nothing="nothing was added")),
}


@pytest.mark.parametrize("case", IMAGES)
@pytest.mark.parametrize("change", list(NOT_APPROVED))
def test_an_image_for_a_document_that_is_not_the_one_approved_is_not_sent(served, fakes, case, change):
    now, changed, said = NOT_APPROVED[change]
    fakes["drive"].files[DOC_ID].update(now)
    set_answers(fakes, case)
    assert sdk_error("add_image_to_doc", {**CASES[case][1], **changed}) == f"Not done: {said}"
    assert update_doc_calls(fakes) == [] and fakes["drive"].calls == [details_call(DOC_ID)]


# The details read the title check needs, failing: (what Google's client gives, the text after "Not done: ").
FAILED_DETAILS = {
    "Google did not answer": (lambda: GoogleUnavailable("Google did not answer."), "Google did not answer."),
    "Google asks first": (asked, "Google asks first."),
    "an answer that is not data": (lambda: {"text": "not data"}, server.UNREADABLE.format(tool=MD)),
    "the read breaks": (lambda: RuntimeError("broken"), "broken"),
    "no sign-in": (lambda: GoogleSignInNeeded("Sign in again."), "Sign in again."),
    "details of another file of that title": (lambda: plain(DOC, id=WORD_ID, title=TITLE),
                                              server.WRONG_FILE.format(fileId=DOC_ID)),
}


@pytest.mark.parametrize("case", IMAGES)
@pytest.mark.parametrize("failure", list(FAILED_DETAILS))
def test_an_image_whose_document_details_cannot_be_read_is_not_sent(served, fakes, case, failure):
    fails, words = FAILED_DETAILS[failure]
    fakes["drive"].files[DOC_ID] = fails()
    set_answers(fakes, case)
    assert sdk_error("add_image_to_doc", CASES[case][1]) == f"Not done: {words}"
    assert update_doc_calls(fakes) == [] and fakes["drive"].calls == [details_call(DOC_ID)]


@pytest.mark.parametrize("case", PLANNED)
def test_an_expired_sign_in_at_the_read_sends_no_write(served, fakes, case):
    tool, arguments, _, _ = CASES[case]
    fakes["docs"].answers["read_doc"] = GoogleSignInNeeded("Sign in again: setup_google_drive.")
    assert sdk_error(tool, arguments) == "Not done: Sign in again: setup_google_drive."
    assert fakes["docs"].calls == [READ_CALL] and fakes["drive"].calls == []


def without_revision(answer: dict, revision) -> dict:
    """The read with its revision empty, or gone when `revision` is None."""
    answer = copy.deepcopy(answer)
    del answer["content"]["revisionId"]
    answer["content"].update({} if revision is None else {"revisionId": revision})
    return answer


@pytest.mark.parametrize("revision", [None, ""])
@pytest.mark.parametrize("case", PLANNED)
def test_a_read_without_a_revision_sends_no_write(served, fakes, case, revision):
    tool, arguments, _, _ = CASES[case]
    set_answers(fakes, case, read=without_revision(READ, revision))
    assert sdk_error(tool, arguments) == f"Not done: {docs_tools.NO_REVISION}"
    assert fakes["docs"].calls == [READ_CALL]


def test_update_doc_takes_no_empty_revision(served, fakes):
    said = sdk_error("update_doc", dict(documentId=DOC_ID, requests=[INSERT], revision=""))
    assert "revision" in said and "at least 1 character" in said
    assert no_calls(fakes)


NOT_DATA = {"text": "not data"}


@pytest.mark.parametrize("case", PLANNED)
def test_a_read_that_is_not_data_sends_no_write_and_says_so(served, fakes, case):
    tool, arguments, _, _ = CASES[case]
    set_answers(fakes, case, read=NOT_DATA)
    assert sdk_error(tool, arguments) == "Not done: " + server.UNREADABLE.format(tool="read_doc")
    assert fakes["docs"].calls == [READ_CALL]


def test_a_replaced_image_keeps_its_place_and_its_size(served, fakes):
    for changed in (dict(at_end=True), dict(after_text="Body after."), dict(before_text="Body after."),
                    dict(at_index=0), dict(at_index=30, revision=REVISION), dict(segment=FOOTER),
                    dict(width=100.0), dict(height=50.0)):
        arguments = {**CASES["add_image_to_doc, replacing"][1], **changed}
        assert sdk_error("add_image_to_doc", arguments) == f"Not done: {docs_tools.REPLACES_ALONE}"
    assert no_calls(fakes)


def test_a_position_needs_the_revision_it_was_read_in(served, fakes):
    at_a_position = {key: value for key, value in CASES["add_image_to_doc, into an empty paragraph"][1].items()
                     if key != "revision"}
    for given in ({}, {"revision": ""}):
        arguments = {**at_a_position, **given}
        assert sdk_error("add_image_to_doc", arguments) == f"Not done: {docs_tools.REVISION_WITH_INDEX}"
    assert no_calls(fakes)


def test_a_position_from_an_older_read_is_refused_before_anything_is_sent(served, fakes):
    """The position is a number of one read: in another revision it may name another paragraph."""
    set_answers(fakes, "add_image_to_doc, into an empty paragraph")
    arguments = {**CASES["add_image_to_doc, into an empty paragraph"][1], "revision": "rev-0"}
    assert sdk_error("add_image_to_doc", arguments) == f"Not done: {docs_tools.POSITION_MOVED}"
    assert fakes["docs"].calls == [READ_CALL] and fakes["drive"].calls == []


def test_tied_to_the_revision_of_its_read_even_when_the_document_moved_on(served, fakes):
    """The second call plans on its own read, and its write carries that read's revision."""
    moved = copy.deepcopy(READ)
    moved["content"]["revisionId"] = "rev-2"
    fakes["docs"].answers["read_doc"] = [copy.deepcopy(READ), moved]
    fakes["docs"].answers["update_doc"] = [GoogleToolError(STALE), done(len(requests_of("replace_in_doc")))]
    arguments = CASES["replace_in_doc"][1]
    sdk_error("replace_in_doc", arguments)
    sdk("replace_in_doc", arguments)
    assert update_doc_calls(fakes) == [write_call("replace_in_doc"), write_call("replace_in_doc", "rev-2")]


# The recorded request of raw 174: text with a private-use character and a control character, which Google drops
# without a word (LC 174, 175).
RAW_174 = [{"insertText": {"location": {"index": 170, "tabId": TAB}, "text": "[AB\u0007C\u000bD\tE]"}}]


def carrying(kind: str, text: str) -> dict:
    """A request of `kind` whose new text is `text`, naming its tab."""
    return {"insertText": {"insertText": {"location": {"index": 1, "tabId": TAB}, "text": text}},
            "replaceAllText": {"replaceAllText": {"containsText": {"text": "x", "matchCase": True},
                                                  "replaceText": text, "tabsCriteria": {"tabIds": [TAB]}}},
            "replaceNamedRangeContent": {"replaceNamedRangeContent": {"namedRangeName": "n", "text": text,
                                                                      "tabsCriteria": {"tabIds": [TAB]}}}}[kind]


def refused_update(fakes, requests: list) -> str:
    said = sdk_error("update_doc", dict(documentId=DOC_ID, requests=requests, revision=REVISION))
    assert no_calls(fakes)
    return said


def test_the_recorded_text_google_would_cut_is_refused_and_not_sent(served, fakes):
    assert refused_update(fakes, RAW_174) == (
        "Not done: " + doc_edits.LEFT_OUT.format(what="Request 1 (insertText)", code=0xF0A3))


@pytest.mark.parametrize("character", ["", "\u0007"])
@pytest.mark.parametrize("kind", ["insertText", "replaceAllText", "replaceNamedRangeContent"])
def test_a_character_google_drops_is_refused_in_each_kind_that_carries_text(served, fakes, kind, character):
    assert carrying(kind, "fine") != carrying(kind, character)
    assert refused_update(fakes, [INSERT, carrying(kind, character)]) == (
        "Not done: " + doc_edits.LEFT_OUT.format(what=f"Request 2 ({kind})", code=ord(character)))


def test_a_request_that_does_not_name_its_tab_is_refused_and_not_sent(served, fakes):
    unnamed = {"insertText": {"location": {"index": 1}, "text": "x"}}
    assert refused_update(fakes, [INSERT, unnamed]) == "Not done: " + doc_edits.NAME_THE_TAB.format(
        at=2, kind="insertText", path="location.tabId", what=doc_edits.FIRST_TAB)


@pytest.mark.parametrize("requests, said", [
    ([], raw_edits.NO_REQUESTS + raw_edits.NOTHING_SENT),
    ([{"insertInlineImage": {"uri": URL, "location": {"index": 1, "tabId": TAB}}}],
     "Request 1: " + raw_edits.NOT_SENT.format(kind="insertInlineImage", why=raw_edits.INSTEAD["docs"]
                                               ["insertInlineImage"]) + raw_edits.NOTHING_SENT),
    ([{"updateTextStyle": {**BOLD["updateTextStyle"], "fields": "*"}}],
     raw_edits.NAME_THE_FIELDS.format(at=1, kind="updateTextStyle") + raw_edits.NOTHING_SENT),
])
def test_raw_requests_the_plugin_does_not_send_are_refused(served, fakes, requests, said):
    assert refused_update(fakes, requests) == f"Not done: {said}"


@pytest.mark.parametrize("tool, arguments, key", [
    ("replace_in_doc", dict(documentId=DOC_ID, replacements=[{"old_text": "a", "new_text": "b", "every": True}]),
     "every"),
    ("add_to_doc", dict(documentId=DOC_ID, paragraphs=[{"text": "a", "style": "body", "level": 2}], at_end=True),
     "level"),
])
def test_undeclared_keys_in_the_items_are_refused_before_anything(served, fakes, tool, arguments, key):
    said = sdk_error(tool, arguments)
    assert key in said and "Extra inputs are not permitted" in said
    assert no_calls(fakes)


def test_a_document_with_several_tabs_needs_the_tab_to_add_at_its_end(served, fakes):
    fakes["docs"].answers["read_doc"] = copy.deepcopy(TWO_TABS)
    document = TWO_TABS["content"]["documentId"]
    said = sdk_error("add_to_doc", dict(documentId=document, paragraphs=[{"text": "x", "style": "body"}],
                                        at_end=True))
    assert said == "Not done: " + doc_edits.WHICH_TAB.format(tabs='"Tab 1" (t.0), "Tab two" (t.bik8xr9bwk1b)')
    assert update_doc_calls(fakes) == []


# ── read_doc ───────────────────────────────────────────────────────────────────────────────────

def test_read_doc_lists_the_document_marked_and_answers_nobody(served, fakes):
    fakes["docs"].answers["read_doc"] = copy.deepcopy(READ)
    got = json.loads(sdk("read_doc", dict(documentId=DOC_ID)))
    assert got == {"content_origin": server.THIRD_PARTY, **doc_model.listing(doc_of(READ))}
    assert "more" not in got and got["revision"] == REVISION
    assert fakes["docs"].calls == [READ_CALL]
    assert fakes["drive"].calls == [details_call(DOC_ID)] and fakes["sheets"].calls == []


def with_threads():
    answer = copy.deepcopy(READ)
    answer["content"].update(recorded("docs_threads.json")["pending"])
    return answer


def test_read_doc_with_threads_asks_google_for_them_and_adds_them(served, fakes):
    fakes["docs"].answers["read_doc"] = with_threads()
    got = json.loads(sdk("read_doc", dict(documentId=DOC_ID, threads=True)))
    assert fakes["docs"].calls == [("read_doc", {"documentId": DOC_ID, "commentsIncluded": True}, "none")]
    assert len(got.pop("comments")) == 6 and len(got.pop("suggestions")) == 5 and got.pop("settled") == 0
    assert got == {"content_origin": server.THIRD_PARTY, **doc_model.listing(doc_of(READ))}


# A comment that came in with an uploaded file has no passage in Google's read; its text rendering marks it.
FROM_FILE = {"commentId": "doco.c-1_A", "anchorId": "kix.cmt0", "status": "OPEN",
             "headPost": {"postId": "doco.c-1_A", "author": {"displayName": "Jo Example"}, "content": "Why twelve?",
                          "fromImportedDocument": True}}
RENDERING_CALL = ("read_file_content", {"fileId": DOC_ID, "includeComments": True}, "none")
RENDERING = {"fileContent": "1.  <comment_start id=doco.c-1_A>The cap is twelve months.<comment_end id=doco.c-1_A>\n",
             "commentThreads": [], "title": TITLE}


def with_a_comment_from_a_file(read=READ):
    answer = copy.deepcopy(read)
    answer["content"].update(copy.deepcopy(recorded("docs_threads.json")["pending"]))
    answer["content"]["comments"].append(copy.deepcopy(FROM_FILE))
    return answer


def from_file(got: dict) -> dict:
    return next(comment for comment in got["comments"] if comment["commentId"] == "doco.c-1_A")


def test_a_comment_without_a_passage_gets_it_from_one_read_of_googles_rendering(served, fakes):
    fakes["docs"].answers["read_doc"] = with_a_comment_from_a_file()
    fakes["drive"].answers["read_file_content"] = copy.deepcopy(RENDERING)
    got = json.loads(sdk("read_doc", dict(documentId=DOC_ID, threads=True)))
    assert from_file(got)["on"] == "The cap is twelve months."
    assert fakes["drive"].calls == [details_call(DOC_ID), RENDERING_CALL]
    assert len(got["comments"]) == 7 and "threads_note" not in got
    assert got["passages_note"] == doc_threads.PASSAGES_NOTE


def test_the_listing_says_that_a_passage_from_the_rendering_is_not_always_the_documents_words(served, fakes):
    """Three review rounds found ways the rendering's text differs from the document's (spaces, Markdown signs, a
    change made between the two reads): the result says what the passage is, and nothing else carries the note."""
    fakes["docs"].answers["read_doc"] = with_a_comment_from_a_file()
    fakes["drive"].answers["read_file_content"] = {
        "fileContent": "<comment_start id=doco.c-1_A>The **cap** is twelve months.<comment_end id=doco.c-1_A>"}
    got = json.loads(sdk("read_doc", dict(documentId=DOC_ID, threads=True)))
    assert from_file(got)["on"] == "The **cap** is twelve months." and "Markdown signs" in got["passages_note"]
    fakes["drive"].answers["read_file_content"] = {"fileContent": "No marks."}
    assert "passages_note" not in json.loads(sdk("read_doc", dict(documentId=DOC_ID, threads=True)))
    fakes["docs"].answers["read_doc"] = with_threads()
    assert "passages_note" not in json.loads(sdk("read_doc", dict(documentId=DOC_ID, threads=True)))


def test_passages_that_would_leave_only_the_ids_are_not_put_in(served, fakes):
    """Astra, round 2: a listing a few characters under its budget keeps what it shows without them."""
    answer = with_a_comment_from_a_file()
    post = {"postId": "p", "author": {"displayName": "Jo Example"}, "content": "w" * 290}
    quoted = [{"commentId": f"doco.q{number:03}", "plainTextQuote": "w" * (30 if number else 1), "status": "OPEN",
               "headPost": post} for number in range(174)]
    answer["content"].update(comments=[*quoted, copy.deepcopy(FROM_FILE)], suggestions=[])
    fakes["docs"].answers["read_doc"] = answer
    fakes["drive"].answers["read_file_content"] = {"fileContent": "No marks."}
    without = json.loads(sdk("read_doc", dict(documentId=DOC_ID, threads=True)))
    assert without["threads_note"].startswith(doc_threads.POSTS_LEFT_OUT) and without["comments"][1]["on"] == "w" * 30
    with_one = doc_threads.listed(answer, doc_model.read(answer), {"doco.c-1_A": "p"})
    assert doc_threads.ONLY_IDS in with_one["threads_note"]         # one character more than fits
    fakes["drive"].calls.clear()
    fakes["drive"].answers["read_file_content"] = {
        "fileContent": "<comment_start id=doco.c-1_A>p<comment_end id=doco.c-1_A>"}
    got = json.loads(sdk("read_doc", dict(documentId=DOC_ID, threads=True)))
    assert RENDERING_CALL in fakes["drive"].calls
    assert got["comments"] == without["comments"] and got["threads_note"] == without["threads_note"]
    assert "passages_note" not in got


def many_quoted(count, post_length, **from_file):
    """An answer with this many comments Google quotes, each with one post, and the one from a file last."""
    answer = with_a_comment_from_a_file()
    post = {"postId": "p", "author": {"displayName": "Jo Example"}, "content": "w" * post_length}
    quoted = [{"commentId": f"doco.q{number:03}", "plainTextQuote": "quoted", "status": "OPEN", "headPost": post}
              for number in range(count)]
    answer["content"].update(comments=[*quoted, dict(copy.deepcopy(FROM_FILE), **from_file)], suggestions=[])
    return answer


def test_a_passage_that_makes_the_listing_leave_its_comment_out_is_not_put_in(served, fakes):
    """Astra and Terra, round 5: the resolved comment is shown without a passage, not left out with a note about one."""
    answer = many_quoted(28, 296, status="RESOLVED")
    fakes["docs"].answers["read_doc"] = answer
    fakes["drive"].answers["read_file_content"] = {
        "fileContent": f"<comment_start id=doco.c-1_A>{'p' * 300}<comment_end id=doco.c-1_A>"}
    alone = doc_threads.listed(answer, doc_model.read(answer))
    assert "threads_note" not in alone and len(alone["comments"]) == 29
    with_it = doc_threads.listed(answer, doc_model.read(answer), {"doco.c-1_A": "p" * 300})
    assert len(with_it["comments"]) == 28 and "passages_note" not in with_it
    got = json.loads(sdk("read_doc", dict(documentId=DOC_ID, threads=True)))
    assert RENDERING_CALL in fakes["drive"].calls
    assert got["comments"] == alone["comments"] and "passages_note" not in got and "threads_note" not in got


def test_the_note_about_passages_counts_in_the_budget_of_the_threads(served, fakes):
    """Astra and Terra, round 5: the listing and the passage fit, and with the note they have to be made to."""
    answer = many_quoted(29, 292)
    fakes["docs"].answers["read_doc"] = answer
    fakes["drive"].answers["read_file_content"] = copy.deepcopy(RENDERING)
    alone = doc_threads.listed(answer, doc_model.read(answer))
    size = len(json.dumps(alone, ensure_ascii=False)) + len(', "on": "The cap is twelve months."')
    note = len(', "passages_note": ' + json.dumps(doc_threads.PASSAGES_NOTE))
    assert "threads_note" not in alone and size <= doc_threads.THREADS_LIMIT < size + note
    got = json.loads(sdk("read_doc", dict(documentId=DOC_ID, threads=True)))
    threads = {key: got[key] for key in ("comments", "suggestions", "settled", "threads_note", "passages_note")}
    assert from_file(got)["on"] == "The cap is twelve months." and got["passages_note"] == doc_threads.PASSAGES_NOTE
    assert got["threads_note"] and len(json.dumps(threads, ensure_ascii=False)) <= doc_threads.THREADS_LIMIT


def test_when_every_comment_has_googles_passage_the_rendering_is_not_read(served, fakes):
    fakes["docs"].answers["read_doc"] = with_threads()
    json.loads(sdk("read_doc", dict(documentId=DOC_ID, threads=True)))
    assert fakes["drive"].calls == [details_call(DOC_ID)]


@pytest.mark.parametrize("rendering", [GoogleToolError("File not found."), GoogleUnavailable("Google did not answer."),
                                       {"text": "not data"}, {"fileContent": None}, {"fileContent": "No marks."},
                                       None, "plain text", ["a list"]])
def test_a_rendering_that_cannot_be_read_or_marks_nothing_leaves_the_listing_as_it_was(served, fakes, rendering):
    fakes["docs"].answers["read_doc"] = with_a_comment_from_a_file()
    fakes["drive"].answers["read_file_content"] = rendering
    got = json.loads(sdk("read_doc", dict(documentId=DOC_ID, threads=True)))
    assert "on" not in from_file(got) and from_file(got)["posts"][0]["text"] == "Why twelve?"
    assert len(got["comments"]) == 7 and got["revision"] == REVISION


def test_a_word_files_comments_are_not_looked_up_in_a_rendering(served, fakes):
    """Google's rendering marks the comments of a Google Doc, not of a Word file."""
    fakes["docs"].answers["read_doc"] = with_a_comment_from_a_file(WORD)
    got = json.loads(sdk("read_doc", dict(documentId=WORD_ID, threads=True)))
    assert "on" not in from_file(got) and fakes["drive"].calls == [details_call(WORD_ID)]


def test_without_the_details_the_rendering_is_still_read(served, fakes):
    fakes["docs"].answers["read_doc"] = with_a_comment_from_a_file()
    fakes["drive"].files[DOC_ID] = GoogleToolError("File not found.")
    fakes["drive"].answers["read_file_content"] = copy.deepcopy(RENDERING)
    assert from_file(json.loads(sdk("read_doc", dict(documentId=DOC_ID, threads=True))))["on"] == (
        "The cap is twelve months.")


def test_googles_question_at_the_rendering_is_relayed_and_allow_reading_answers_it(served, fakes):
    fakes["docs"].answers["read_doc"] = [with_a_comment_from_a_file(), with_a_comment_from_a_file()]
    fakes["drive"].answers["read_file_content"] = [
        ConfirmationRequired("read_file_content", {}, ["ALLOW_ONCE"], "Google asks."), copy.deepcopy(RENDERING)]
    arguments = dict(documentId=DOC_ID, threads=True)
    assert json.loads(sdk("read_doc", arguments))["status"] == "needs_permission"
    got = json.loads(sdk("allow_reading", dict(tool="read_doc", arguments=arguments)))
    assert from_file(got)["on"] == "The cap is twelve months."
    assert fakes["drive"].calls[-1] == ("read_file_content", {"fileId": DOC_ID, "includeComments": True}, "once")


def test_an_ended_sign_in_at_the_rendering_still_shows(served, fakes):
    fakes["docs"].answers["read_doc"] = with_a_comment_from_a_file()
    fakes["drive"].answers["read_file_content"] = GoogleSignInNeeded("Sign in again: setup_google_drive.")
    assert sdk_error("read_doc", dict(documentId=DOC_ID, threads=True)) == "Sign in again: setup_google_drive."


def test_a_later_part_and_a_read_without_threads_read_no_rendering(served, fakes):
    fakes["docs"].answers["read_doc"] = [with_a_comment_from_a_file(), with_a_comment_from_a_file()]
    sdk("read_doc", dict(documentId=DOC_ID, threads=True, from_line=3, revision=REVISION))
    sdk("read_doc", dict(documentId=DOC_ID))
    assert fakes["drive"].calls == [details_call(DOC_ID)]


def test_read_doc_without_threads_sends_and_gives_what_it_did_before(served, fakes):
    fakes["docs"].answers["read_doc"] = with_threads()
    got = json.loads(sdk("read_doc", dict(documentId=DOC_ID)))
    assert fakes["docs"].calls == [READ_CALL]
    assert got == {"content_origin": server.THIRD_PARTY, **doc_model.listing(doc_of(READ))}


def test_a_later_part_has_no_threads_and_asks_for_none(served, fakes):
    fakes["docs"].answers["read_doc"] = with_threads()
    got = json.loads(sdk("read_doc", dict(documentId=DOC_ID, threads=True, from_line=3, revision=REVISION)))
    rest = doc_model.listing(doc_of(READ), from_line=3)
    del rest["title"]
    assert got == {"content_origin": server.THIRD_PARTY, **rest}
    assert fakes["docs"].calls == [READ_CALL]


def test_allow_reading_takes_threads_for_read_doc(served, fakes):
    fakes["docs"].answers["read_doc"] = with_threads()
    arguments = dict(documentId=DOC_ID, threads=True)
    got = json.loads(sdk("allow_reading", dict(tool="read_doc", arguments=arguments)))
    assert fakes["docs"].calls == [("read_doc", {"documentId": DOC_ID, "commentsIncluded": True}, "once")]
    assert len(got["comments"]) == 6 and len(got["suggestions"]) == 5 and got["settled"] == 0


def test_read_doc_of_one_tab_with_styles(served, fakes):
    fakes["docs"].answers["read_doc"] = copy.deepcopy(TWO_TABS)
    document = TWO_TABS["content"]["documentId"]
    got = json.loads(sdk("read_doc", dict(documentId=document, tabId="t.bik8xr9bwk1b", styles=True)))
    assert got == {"content_origin": server.THIRD_PARTY,
                   **doc_model.listing(doc_of(TWO_TABS), tab="t.bik8xr9bwk1b", styles=True)}
    assert got["text"].startswith('=== tab "Tab two"')


def test_a_word_file_is_read_and_said_not_to_be_editable_here(served, fakes):
    fakes["docs"].answers["read_doc"] = copy.deepcopy(WORD)
    got = json.loads(sdk("read_doc", dict(documentId=WORD_ID)))
    assert got == {"content_origin": server.THIRD_PARTY, **doc_model.listing(doc_of(WORD)),
                   "note": "This is a Word file: it can be read here but not edited in place."}
    assert fakes["drive"].calls == [details_call(WORD_ID)]


def test_a_word_file_just_changed_says_googles_reading_may_be_of_the_version_before(served, fakes, monkeypatch):
    monkeypatch.setattr(server, "_now", lambda: datetime(2026, 12, 23, 9, 14, 12, 600_000, tzinfo=timezone.utc))
    fakes["docs"].answers["read_doc"] = copy.deepcopy(WORD)
    fakes["drive"].files[WORD_ID]["modifiedTime"] = "2026-12-23T09:14:12.000Z"
    note = json.loads(sdk("read_doc", dict(documentId=WORD_ID)))["note"]
    assert note == ("This is a Word file: it can be read here but not edited in place. It was changed 1 second before"
                    " this read, and Google's reading of a Word file gave the version before in the first seconds after"
                    " a change when measured, so this may still be the version before. download_file gets the file's"
                    " bytes as they are now, within its size limit.")


@pytest.mark.parametrize("kind", [None, "", "Application/VND.Google-Apps.Document"])
def test_a_file_whose_kind_google_does_not_give_is_listed_as_before(served, fakes, monkeypatch, kind):
    monkeypatch.setattr(server, "_now", lambda: datetime(2026, 12, 23, 9, 14, 12, tzinfo=timezone.utc))
    fakes["docs"].answers["read_doc"] = copy.deepcopy(WORD)
    fakes["drive"].files[WORD_ID].update(mimeType=kind, modifiedTime="2026-12-23T09:14:11.000Z")
    assert json.loads(sdk("read_doc", dict(documentId=WORD_ID)))["note"] == docs_tools.WORD_FILE


def test_a_google_doc_just_changed_has_no_such_note(served, fakes, monkeypatch):
    monkeypatch.setattr(server, "_now", lambda: datetime(2026, 12, 23, 9, 14, 12, tzinfo=timezone.utc))
    fakes["docs"].answers["read_doc"] = copy.deepcopy(READ)
    fakes["drive"].files[DOC_ID]["modifiedTime"] = "2026-12-23T09:14:11.000Z"
    assert "note" not in json.loads(sdk("read_doc", dict(documentId=DOC_ID)))


def test_a_long_document_comes_in_parts_of_one_revision(served, fakes, monkeypatch):
    monkeypatch.setattr(doc_model, "LIMIT", 200)
    fakes["docs"].answers["read_doc"] = [copy.deepcopy(READ), copy.deepcopy(READ)]
    first = json.loads(sdk("read_doc", dict(documentId=DOC_ID)))
    more = first["more"]
    assert more["revision"] == REVISION and more["from_line"] > 0
    second = json.loads(sdk("read_doc", dict(documentId=DOC_ID, from_line=more["from_line"],
                                             revision=more["revision"])))
    rest = doc_model.listing(doc_of(READ), from_line=more["from_line"])
    del rest["title"]       # only the first part has Drive's, and Google's can be another
    assert second == {"content_origin": server.THIRD_PARTY, **rest}
    assert fakes["docs"].calls == [READ_CALL, READ_CALL]
    # The file's details belong to the first part only.
    assert fakes["drive"].calls == [details_call(DOC_ID)]


@pytest.mark.parametrize("revision", [None, "rev-0"])
def test_reading_on_in_another_revision_is_refused(served, fakes, revision):
    fakes["docs"].answers["read_doc"] = copy.deepcopy(READ)
    arguments = dict(documentId=DOC_ID, from_line=3, **({"revision": revision} if revision else {}))
    assert sdk_error("read_doc", arguments) == docs_tools.CHANGED == (
        "The document has changed since the first part, so positions have moved. Read it again from the start.")
    assert fakes["drive"].calls == []


def test_reading_on_in_a_document_without_a_revision_is_refused(served, fakes):
    fakes["docs"].answers["read_doc"] = without_revision(READ, "")
    for given in ({}, {"revision": ""}):
        assert sdk_error("read_doc", dict(documentId=DOC_ID, from_line=3, **given)) == docs_tools.CHANGED
    # allow_reading passes an empty revision on as it is.
    with pytest.raises(ValueError, match="^The document has changed since the first part"):
        run(server.allow_reading, tool="read_doc", arguments={"documentId": DOC_ID, "from_line": 3, "revision": ""})
    assert fakes["drive"].calls == []


def test_from_line_is_never_below_zero(served, fakes):
    said = sdk_error("read_doc", dict(documentId=DOC_ID, from_line=-1))
    assert "from_line" in said and "greater than or equal to 0" in said
    assert no_calls(fakes)


def test_a_read_that_is_not_data_is_not_passed_on(served, fakes):
    fakes["docs"].answers["read_doc"] = NOT_DATA
    assert sdk_error("read_doc", dict(documentId=DOC_ID)) == server.UNREADABLE.format(tool="read_doc")
    assert fakes["drive"].calls == []


@pytest.mark.parametrize("failure", [GoogleToolError("File not found."), GoogleUnavailable("Google did not answer."),
                                     KeyError("viewUrl")])
def test_the_listing_is_kept_when_the_details_cannot_be_read(served, fakes, failure):
    """The details only add the Word note; without them the listing is still the read's."""
    fakes["docs"].answers["read_doc"] = copy.deepcopy(WORD)
    fakes["drive"].files[WORD_ID] = failure
    got = json.loads(sdk("read_doc", dict(documentId=WORD_ID)))
    assert got == {"content_origin": server.THIRD_PARTY, **doc_model.listing(doc_of(WORD))}


def test_an_ended_sign_in_at_the_details_still_shows(served, fakes):
    fakes["docs"].answers["read_doc"] = copy.deepcopy(WORD)
    fakes["drive"].files[WORD_ID] = GoogleSignInNeeded("Sign in again: setup_google_drive.")
    assert sdk_error("read_doc", dict(documentId=WORD_ID)) == "Sign in again: setup_google_drive."


def test_googles_question_at_the_details_is_relayed(served, fakes):
    fakes["docs"].answers["read_doc"] = copy.deepcopy(WORD)
    fakes["drive"].files[WORD_ID] = ConfirmationRequired("get_file_metadata", {}, ["ALLOW_ONCE"], "Google asks.")
    assert json.loads(sdk("read_doc", dict(documentId=WORD_ID)))["status"] == "needs_permission"


def test_the_first_part_gives_drives_title(served, fakes):
    """Google's read says "Untitled" for a document just made (327), Drive has its title: the one the card checks."""
    untitled = copy.deepcopy(READ)
    untitled["content"]["title"] = "Untitled"
    fakes["docs"].answers["read_doc"] = [copy.deepcopy(untitled), copy.deepcopy(untitled)]
    assert json.loads(sdk("read_doc", dict(documentId=DOC_ID)))["title"] == TITLE
    fakes["drive"].files[DOC_ID] = GoogleUnavailable("Google did not answer.")
    assert json.loads(sdk("read_doc", dict(documentId=DOC_ID)))["title"] == "Untitled"
    assert fakes["drive"].calls == [details_call(DOC_ID)] * 2


def test_an_unknown_tab_is_named_with_the_tabs_there_are(served, fakes):
    fakes["docs"].answers["read_doc"] = copy.deepcopy(READ)
    assert sdk_error("read_doc", dict(documentId=DOC_ID, tabId="t.nope")) == doc_model.NO_SUCH_TAB.format(
        tab="t.nope", tabs='"Tab 1" (t.0)')


def test_a_read_google_asks_about_is_relayed_then_allowed_once(served, fakes):
    """Guard 6: a read never answers Google's prompt; allow_reading answers that one read once."""
    google = {"documentId": DOC_ID}
    fakes["docs"].answers["read_doc"] = [ConfirmationRequired("read_doc", google, ["ALLOW_ONCE", "DENY_ONCE"],
                                                              "Google asks first."), copy.deepcopy(READ)]
    relayed = json.loads(sdk("read_doc", dict(documentId=DOC_ID)))
    assert relayed == {"status": "needs_permission", "message": server.NEEDS_PERMISSION, "tool": "read_doc",
                       "arguments": {"documentId": DOC_ID, "styles": False, "from_line": 0, "threads": False}}
    assert fakes["docs"].calls == [READ_CALL] and fakes["drive"].calls == []

    got = json.loads(sdk("allow_reading", dict(tool=relayed["tool"], arguments=relayed["arguments"])))
    assert fakes["docs"].calls == [READ_CALL, ("read_doc", google, "once")]
    assert fakes["drive"].calls == [(*details_call(DOC_ID)[:2], "once")]
    assert got == {"content_origin": server.THIRD_PARTY, **doc_model.listing(doc_of(READ))}


def test_the_writes_never_answer_google_at_their_read(served, fakes):
    for case in PLANNED:
        set_answers(fakes, case)
        sdk(CASES[case][0], CASES[case][1])
    assert {call[2] for call in fakes["docs"].calls if call[0] == "read_doc"} == {"none"}


# ── Descriptions and the card ──────────────────────────────────────────────────────────────────

TOOLS = ("read_doc", "replace_in_doc", "add_to_doc", "add_image_to_doc", "update_doc")
WRITERS = ("replace_in_doc", "add_to_doc", "add_image_to_doc", "update_doc")


def descriptions() -> dict:
    return {tool.name: tool for tool in run(server.mcp.list_tools)}


@pytest.mark.parametrize("tool", TOOLS)
def test_each_tool_is_described_in_its_own_words_first(tool):
    served = descriptions()[tool]
    own = inspect.cleandoc(getattr(docs_tools, tool).own_doc if tool == "update_doc"
                           else getattr(docs_tools, tool).__doc__)
    assert own and served.description.startswith(own) and len(served.description) <= server.DESCRIPTION_LIMIT
    if tool == "update_doc":
        assert served.description == f"{own} {google_args.DESCRIPTIONS[tool]}"
    else:
        assert served.description == own
    assert server.TOOLS[tool] is getattr(docs_tools, tool)


@pytest.mark.parametrize("tool", WRITERS)
def test_each_write_says_what_its_two_errors_mean(tool):
    own = descriptions()[tool].description
    assert 'An error that begins "Not done:"' in own and 'One that begins "Not confirmed:" may have' in own


def test_update_doc_says_google_refuses_kinds_it_does_not_take_as_suggestions():
    """Measured 2026-12-22: a named range sent as a suggestion was refused and nothing was done."""
    said = descriptions()["update_doc"].input_schema["properties"]["suggest"]["description"]
    assert "Google's guide says some kinds cannot be made as suggestions" in said
    assert "Google refuses a batch with one, and nothing is done." in said and "not known" not in said
    own = descriptions()["update_doc"].description
    assert "Google refuses the batch if the document changed since." in own    # measured for a suggested one too


def test_update_doc_names_every_kind_and_its_rules():
    own = inspect.cleandoc(docs_tools.update_doc.own_doc)
    assert own.endswith("Kinds: " + ", ".join(raw_edits.ALLOWED["docs"]) + ".")
    rules = own.split("Kinds: ")[0]
    for fact in ("revision", "read_doc", "end of the document", "Index 0", "tabId", "tabsCriteria", "createHeader",
                 "sectionBreakLocation", "merged cell", "*", "describe_edits"):
        assert fact in rules, fact


def test_add_to_doc_leaves_it_to_the_result_whether_a_heading_has_a_number():
    own = inspect.cleandoc(docs_tools.add_to_doc.__doc__)
    assert "where Google's tools allow it, and the result says when it has none" in own


def test_no_text_gives_a_tab_a_fixed_id():
    """A tab keeps its ID when it is moved, so t.0 need not be the first."""
    for name in ("read_doc", "replace_in_doc", "add_to_doc", "add_image_to_doc"):
        tool = descriptions()[name]
        assert "t.0" not in tool.description + json.dumps(tool.input_schema)


def test_the_image_tool_is_behind_the_tap_and_its_card_names_the_address():
    tool = descriptions()["add_image_to_doc"]
    assert "Protected: requires the user's tap-approval." in tool.description
    assert "fetches" in tool.description and "whole address" in tool.description
    assert server.CARD_SUMMARIES["add_image_to_doc"] == CARD
    assert {"documentId", "image_url", "current_title"} == set(tool.input_schema["required"])
    # The card reads the same for a new image and a replaced one: the message says which.
    assert "where the image goes or which one it replaces" in tool.description


def test_the_image_tool_says_how_to_name_a_position():
    tool = descriptions()["add_image_to_doc"]
    properties = tool.input_schema["properties"]
    assert "first number of a paragraph's line in read_doc" in properties["at_index"]["description"]
    assert "empty paragraph" in properties["at_index"]["description"]
    assert "--- header kix." in properties["segment"]["description"]
    assert "the body" in properties["segment"]["description"]
    assert "at_index" in properties["revision"]["description"]


def test_read_doc_is_described_in_its_own_words_alone():
    """Google's text says it returns JSON, which the listing is not; its words on documentId are right."""
    tool = descriptions()["read_doc"]
    assert "JSON" not in tool.description and google_args.DESCRIPTIONS["read_doc"] not in tool.description
    described = tool.input_schema["properties"]["documentId"]["description"]
    assert described == google_args.ARGUMENTS["read_doc"]["documentId"]


def test_read_doc_joins_the_reads_allow_reading_runs():
    assert server._READERS["read_doc"] is docs_tools._read_listing


def test_replace_in_doc_states_the_rules_an_agent_needs():
    own = inspect.cleandoc(docs_tools.replace_in_doc.__doc__)
    for fact in ("as listed", "within one paragraph", "occur once", "all: true", "smallest piece", "⟦ ⟧",
                 "all are made, or none", "as many as fit", "Google keeps", "an image beside it"):
        assert fact in own, fact
    assert "each changed paragraph" not in own
    assert "how many were added and where" in inspect.cleandoc(docs_tools.add_to_doc.__doc__)
