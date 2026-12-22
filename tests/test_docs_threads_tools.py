"""Commenting through the served Docs tool, with Google's recorded receipts."""
import copy
import json

import pytest
from casa_google_signin import ConfirmationRequired, GoogleToolError

import docs_tools
import server
from test_doc_threads import REFUSALS
from test_docs_tools import (AFTER, DOC_ID, EVERYONE, GOOGLE_DOC, READ, READ_CALL, REVISION, SHARED_OUTSIDE, STALE,
                             descriptions, done, fake, no_calls, recorded, sdk, sdk_error)
from test_manifest import _manifest, _protected

RECEIPTS = recorded("docs_thread_receipts.json")
NEW, ANSWER, RESOLVE, EDIT = [copy.deepcopy(RECEIPTS[k]["replies"][0]["api_replies"][0])
                              for k in ("comments", "reply", "resolve", "edit")]
NEW["insertComment"]["commentThread"]["commentId"] = "doco.new1"
REOPENED = copy.deepcopy(ANSWER)        # Google's receipt repeats the action asked
REOPENED["addCommentReply"]["post"]["commentAction"] = "REOPEN"
COMMENT = dict(on_text="Body after.", comment="Why?")
REPLY = dict(commentId="a", reply="Yes")
CHANGE = dict(commentId="b", postId="p", text="New")
INSERT = {"insertComment": {"content": "Why?", "range": {"startIndex": 39, "endIndex": 50, "tabId": "t.0"}}}
ADD = {"addCommentReply": {"commentId": "a", "post": {"content": "Yes"}}}
UPDATE = {"updateCommentPost": {"commentId": "b", "postId": "p", "content": "New"}}
TOOL = "comment_on_doc"


def receipt(*api_replies):
    frame = copy.deepcopy(RECEIPTS["edit"])
    frame["replies"][0]["api_replies"] = list(api_replies)
    frame["writeControl"]["requiredRevisionId"] = AFTER
    return frame


def answer(fakes, response):
    fakes["docs"].answers.update(read_doc=copy.deepcopy(READ), update_doc=response)


def test_comments_read_once_then_write_once_tied_to_that_revision(served, fakes):
    answer(fakes, receipt(NEW))
    got = json.loads(sdk(TOOL, dict(documentId=DOC_ID, comments=[COMMENT])))
    assert fakes["docs"].calls == [READ_CALL, ("update_doc", {
        "documentId": DOC_ID, "requests": [INSERT], "writeControl": {"requiredRevisionId": REVISION}}, "once")]
    assert got == {"content_origin": server.THIRD_PARTY, "status": "done",
                   "comments": [{"commentId": "doco.new1", "on": "Body after."}],
                   "replies": 0, "resolved": 0, "reopened": 0, "edited": 0, "note": docs_tools.STALE_AFTER}


def test_replies_and_edits_alone_read_nothing_and_send_no_revision(served, fakes):
    answer(fakes, receipt(ANSWER, EDIT))
    got = json.loads(sdk(TOOL, dict(documentId=DOC_ID, replies=[REPLY], edits=[CHANGE])))
    assert fakes["docs"].calls == [("update_doc", {"documentId": DOC_ID, "requests": [ADD, UPDATE]}, "once")]
    assert got["note"] == docs_tools.STALE_AFTER and got["comments"] == []


def test_a_mixed_call_is_one_write_and_counts_each(served, fakes):
    answer(fakes, receipt(NEW, RESOLVE, REOPENED, EDIT))
    replies = [dict(commentId="a", action="resolve"), dict(REPLY, action="reopen")]
    got = json.loads(sdk(TOOL, dict(documentId=DOC_ID, comments=[COMMENT], replies=replies, edits=[CHANGE])))
    assert [name for name, _, _ in fakes["docs"].calls] == ["read_doc", "update_doc"]
    assert [got[k] for k in ("replies", "resolved", "reopened", "edited")] == [1, 1, 1, 1]
    assert got["comments"] == [{"commentId": "doco.new1", "on": "Body after."}]


def test_a_plain_reply_that_reopened_a_resolved_thread_is_counted_as_reopened(served, fakes):
    """Measured 2026-12-22: Google's receipt of a reply with text alone on a resolved thread holds REOPEN."""
    answer(fakes, receipt(REOPENED))
    got = json.loads(sdk(TOOL, dict(documentId=DOC_ID, replies=[REPLY])))
    assert fakes["docs"].calls == [("update_doc", {"documentId": DOC_ID, "requests": [ADD]}, "once")]
    assert [got[k] for k in ("replies", "resolved", "reopened", "edited")] == [1, 0, 1, 0]


def test_a_document_changed_since_the_read_is_googles_refusal_sent_once(served, fakes):
    answer(fakes, GoogleToolError(STALE))
    error = sdk_error(TOOL, dict(documentId=DOC_ID, comments=[COMMENT]))
    assert error.startswith("Not confirmed: Commenting on the document.") and STALE in error
    assert [name for name, _, _ in fakes["docs"].calls] == ["read_doc", "update_doc"]


def test_a_call_that_is_not_confirmed_says_to_read_the_threads_first(served, fakes):
    answer(fakes, GoogleToolError("No answer"))
    error = sdk_error(TOOL, dict(documentId=DOC_ID, replies=[REPLY]))
    assert docs_tools.LOOK_AT_THREADS in error and error.endswith(docs_tools.TWICE_THREADS)


def test_a_receipt_that_names_no_new_thread_is_not_confirmed(served, fakes):
    answer(fakes, done(1))
    error = sdk_error(TOOL, dict(documentId=DOC_ID, comments=[COMMENT]))
    assert error.startswith("Not confirmed:") and error.endswith(docs_tools.TWICE_THREADS)


def test_an_unknown_thread_id_is_explained(served, fakes):
    answer(fakes, GoogleToolError("Document not found: 1doc"))
    error = sdk_error(TOOL, dict(documentId=DOC_ID, replies=[REPLY]))
    assert "Document not found: 1doc" in error and docs_tools.UNKNOWN_THREAD in error


@pytest.mark.parametrize("comments,replies,edits,words", REFUSALS)
def test_a_refusal_before_the_write_sends_nothing(served, fakes, comments, replies, edits, words):
    error = sdk_error(TOOL, dict(documentId=DOC_ID, comments=comments, replies=replies, edits=edits))
    assert error == f"Not done: {words} Nothing was sent."
    assert no_calls(fakes)


def test_a_read_google_asks_about_is_not_answered(served, fakes):
    fakes["docs"].answers["read_doc"] = ConfirmationRequired("read_doc", READ_CALL[1], ["ALLOW_ONCE"], "Ask.")
    assert sdk_error(TOOL, dict(documentId=DOC_ID, comments=[COMMENT])).startswith("Not done:")
    assert fakes["docs"].calls == [READ_CALL]


def test_a_read_without_a_revision_stops_the_write(served, fakes):
    answer(fakes, receipt(NEW))
    del fakes["docs"].answers["read_doc"]["content"]["revisionId"]
    assert sdk_error(TOOL, dict(documentId=DOC_ID, comments=[COMMENT])) == "Not done: " + docs_tools.NO_REVISION
    assert fakes["docs"].calls == [READ_CALL]


def test_a_document_shared_outside_names_its_people(served, fakes):
    fakes["drive"].files[DOC_ID] = dict(SHARED_OUTSIDE, id=DOC_ID, mimeType=GOOGLE_DOC)
    answer(fakes, receipt(NEW))
    got = json.loads(sdk(TOOL, dict(documentId=DOC_ID, comments=[COMMENT])))
    assert got["outside"] == server.OUTSIDE_SHARED.format(who=EVERYONE)


def test_the_tool_is_served_unprotected_in_edit_only():
    profiles = _manifest()["casa"]["profiles"]
    assert TOOL in descriptions() and TOOL in profiles["edit"]
    assert TOOL not in profiles["read"] and TOOL not in _protected()


def test_the_description_fits_and_says_what_cannot_be_deleted():
    description = descriptions()[TOOL].description
    assert len(description) <= 2000 and "delete a comment or a reply" in description
    assert description.count("A reply on a resolved thread reopens it; to answer and keep it resolved, send the"
                             " reply with action resolve.") == 1
    assert "Google may mail" in description and "read_doc with threads" in description


SETTLE = "settle_doc_suggestions"


def test_settling_is_one_write_without_a_read_or_a_revision(served, fakes):
    answer(fakes, RECEIPTS["settle"])
    got = json.loads(sdk(SETTLE, dict(documentId=DOC_ID, accept=["a", "b"], reject=["c"])))
    requests = [{"acceptSuggestion": {"suggestionId": "a"}}, {"acceptSuggestion": {"suggestionId": "b"}},
                {"rejectSuggestion": {"suggestionId": "c"}}]
    assert fakes["docs"].calls == [("update_doc", {"documentId": DOC_ID, "requests": requests}, "once")]
    assert got == {"content_origin": server.THIRD_PARTY, "status": "done", "accepted": 2, "rejected": 1,
                   "note": docs_tools.SETTLED_NOTE}


def test_an_unknown_suggestion_id_is_explained(served, fakes):
    answer(fakes, GoogleToolError("Document not found: 1doc"))
    error = sdk_error(SETTLE, dict(documentId=DOC_ID, reject=["s"]))
    assert "Document not found: 1doc" in error and docs_tools.UNKNOWN_THREAD in error


def test_settling_that_is_not_confirmed_says_where_to_look(served, fakes):
    answer(fakes, GoogleToolError("No answer"))
    error = sdk_error(SETTLE, dict(documentId=DOC_ID, accept=["s"]))
    assert error.startswith("Not confirmed: Settling the suggestions.") and docs_tools.LOOK_AT_THREADS in error


def test_settle_doc_suggestions_is_served_unprotected_in_edit_only():
    profiles = _manifest()["casa"]["profiles"]
    assert SETTLE in descriptions() and SETTLE in profiles["edit"]
    assert SETTLE not in profiles["read"] and SETTLE not in _protected()
