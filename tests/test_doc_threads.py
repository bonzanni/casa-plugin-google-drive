"""Threads from Google's recorded reads and their lines in made documents."""
import copy
import json

import pytest

import doc_edits
import doc_model
import doc_threads
from doc_threads import (CUT, DETAILS_LEFT_OUT, ONLY_IDS, POSTS_LEFT_OUT, POSTS_LEFT_OUT_TEXTS_CUT, RESOLVED_LEFT_OUT,
                         TEXTS_SHORTENED, THREADS_LIMIT, listed)
from docs_made import contents, made, paragraph, tab, table, text
from test_server_writes import recorded

THREADS = recorded("docs_threads.json")
PENDING = THREADS["pending"]
SUGGESTION = {"suggestionId": "s.style", "status": "OPEN", "summaryText": "Format: style"}


def shown(threads, *tabs):
    answer = made(*tabs) if tabs else made(tab("t.0", "One", "Body"))
    answer["content"].update(threads)
    return listed(answer, doc_model.read(answer))


def test_a_thread_is_its_id_the_words_it_is_on_and_its_posts():
    assert shown(PENDING)["comments"][0] == {
        "commentId": "doco.YL77yLppJsHdtSv_mKk6Ag", "on": "Line 3 has",
        "posts": [{"postId": "doco.YL77yLppJsHdtSv_mKk6Ag", "by": "Jo Example", "me": True,
                   "at": "2026-12-22T11:38:56.167Z", "text": "Note 3."},
                  {"postId": "doco.93G1IOhdT5JRj_cMupEsog", "by": "Jo Example", "me": True,
                   "at": "2026-12-22T11:39:00.699Z", "text": "A reply in a mixed call."}]}


def test_open_threads_come_first_then_resolved_ones():
    comments = shown(PENDING)["comments"]
    assert [c["commentId"] for c in comments] == [
        c["commentId"] for status in ("OPEN", "RESOLVED") for c in PENDING["comments"] if c["status"] == status]
    assert comments[-1]["resolved"] is True and all("resolved" not in c for c in comments[:-1])


def test_a_post_that_only_resolved_reads_resolved():
    replies = [{"postId": "1", "commentAction": "RESOLVE"}, {"postId": "2", "commentAction": "REOPEN"},
               {"postId": "3", "commentAction": "RESOLVE", "content": "Done."}]
    comment = dict(PENDING["comments"][0], replies=replies)
    posts = shown({"comments": [comment]})["comments"][0]["posts"]
    assert [post["text"] for post in posts[1:]] == ["(resolved)", "(reopened)", "Done. (resolved)"]


def test_a_thread_without_its_first_post_or_a_post_without_its_id_is_listed_with_what_there_is():
    reply = {"author": {"displayName": "Jo Example"}, "content": "Why?"}
    thread = {"commentId": "c", "status": "OPEN", "replies": [reply]}
    assert shown({"comments": [thread]})["comments"] == [
        {"commentId": "c", "posts": [{"by": "Jo Example", "text": "Why?"}]}]


def test_a_thread_with_no_post_at_all_is_listed_by_its_id_even_past_the_budget():
    bare = {"commentId": "bare", "status": "OPEN", "plainTextQuote": "Line"}
    assert shown({"comments": [bare]})["comments"] == [{"commentId": "bare", "on": "Line"}]
    got = shown({"comments": [bare, *recorded_shape(100)]})
    assert got["comments"][0] == {"commentId": "bare", "on": "Line"} and len(got["comments"]) == 101


def test_me_is_given_only_where_google_gives_it():
    reply = {"postId": "r", "author": {"displayName": "Jo Example"}, "content": "Why?"}
    suggestion = dict(SUGGESTION, headPost=PENDING["comments"][0]["headPost"], replies=[reply])
    assert shown({"suggestions": [suggestion]})["suggestions"] == [
        {"suggestionId": "s.style", "what": "Format: style", "by": "Jo Example", "me": True,
         "at": "2026-12-22T11:38:56.167Z", "replies": [{"postId": "r", "by": "Jo Example", "text": "Why?"}]}]


def test_only_open_suggestions_are_listed_and_the_rest_counted():
    got = shown(THREADS["settled"])
    assert got["suggestions"] == [] and got["settled"] == 5
    assert [s["suggestionId"] for s in shown(PENDING)["suggestions"]] == [
        s["suggestionId"] for s in PENDING["suggestions"]]


def lines(*tabs):
    return shown({"suggestions": [SUGGESTION]}, *tabs)["suggestions"][0]["lines"]


def test_a_suggestion_names_its_lines_from_runs_and_from_the_paragraph():
    inserted = paragraph(text("a", inserted="s.style"), text("b", inserted="s.style"))
    styled = paragraph(text("c", style_change={"bold": True}))
    changed, bullet = paragraph("d"), paragraph("e")
    changed["paragraph"]["suggestedParagraphStyleChanges"] = {"s.style": {}}
    bullet["paragraph"]["suggestedBulletChanges"] = {"s.style": {}}
    assert lines(tab("t.0", "One", inserted, styled, changed, table([bullet]), "s.style",
                     headers={"h": [copy.deepcopy(inserted)]}, footers={"f": [copy.deepcopy(styled)]},
                     footnotes={"n": [copy.deepcopy(bullet)]})) == [1, 4, 6, 11]


def test_lines_name_the_tab_in_a_document_with_several_tabs():
    changed = paragraph(text("a", deleted="s.style"))
    child = tab("t.1", "Two", "0123456789", copy.deepcopy(changed))
    assert lines(tab("t.0", "One", "0123456789", changed, children=[child])) == ["t.0 12", "t.1 12"]


def test_a_suggestion_inside_a_table_of_contents_names_that_line():
    changed = paragraph(text("a", inserted="s.style"))
    assert lines(tab("t.0", "One", contents("First", changed, copy.deepcopy(changed)))) == [1]


def test_a_document_without_threads_gives_empty_lists():
    assert shown({}) == {"comments": [], "suggestions": [], "settled": 0}


def comments(count):
    return [{"commentId": str(i), "status": "OPEN", "headPost": {"postId": str(i), "content": "é" * 2000}}
            for i in range(count)]


def test_a_long_text_is_cut_at_300_characters_and_says_so():
    got = shown({"comments": comments(1), "suggestions": [dict(SUGGESTION, summaryText="é" * 301)]})
    cut = "é" * (300 - len(CUT)) + CUT
    assert got["comments"][0]["posts"][0]["text"] == got["suggestions"][0]["what"] == cut


def size(result):
    return len(json.dumps(result, ensure_ascii=False))


def test_past_the_budget_resolved_threads_go_first_and_are_counted():
    threads = comments(40)
    for thread in threads[20:]:
        thread["status"] = "RESOLVED"
    got = shown({"comments": threads})
    kept = len(got["comments"])
    assert 20 < kept < 40 and size(got) <= THREADS_LIMIT
    assert [c["commentId"] for c in got["comments"]] == [str(i) for i in range(kept)]
    assert got["threads_note"] == RESOLVED_LEFT_OUT.format(count=40 - kept)
    assert len(got["comments"][0]["posts"][0]["text"]) == 300


def test_sixty_open_threads_with_long_posts_keep_every_id_within_the_budget():
    suggestions = [dict(SUGGESTION, suggestionId=f"s.{i}") for i in range(20)]
    got = shown({"comments": comments(60), "suggestions": suggestions})
    assert size(got) <= THREADS_LIMIT and got["threads_note"] == f"{DETAILS_LEFT_OUT} {TEXTS_SHORTENED}"
    assert [c["commentId"] for c in got["comments"]] == [str(i) for i in range(60)]
    assert [s["suggestionId"] for s in got["suggestions"]] == [f"s.{i}" for i in range(20)]


def test_long_quotes_and_many_lines_are_cut_too():
    comment = dict(comments(1)[0], plainTextQuote="x" * 2000)
    changed = [paragraph(text("a", inserted="s.style")) for _ in range(40)]
    got = shown({"comments": [comment], "suggestions": [SUGGESTION]}, tab("t.0", "One", *changed))
    assert got["comments"][0]["on"] == "x" * (300 - len(CUT)) + CUT
    assert got["suggestions"][0]["lines"] == list(range(1, 21, 2))


def test_ids_alone_past_the_budget_are_all_given():
    got = shown({"comments": comments(600)})
    assert size(got) > THREADS_LIMIT and got["threads_note"] == ONLY_IDS
    assert got["comments"] == [{"commentId": str(i)} for i in range(600)]


def recorded_shape(count, status="OPEN"):
    """Threads as Google lists them: a comment of 85 characters on a quote of 29, and one reply of 30."""
    threads = []
    for i in range(count):
        thread = copy.deepcopy(PENDING["comments"][0])
        thread.update(commentId=f"doco.{status[0]}{i:021d}", plainTextQuote="q" * 29, status=status)
        thread["headPost"].update(postId=thread["commentId"], content="c" * 85)
        thread["replies"][0].update(postId=f"doco.r{status[0]}{i:020d}", content="r" * 30)
        threads.append(thread)
    return threads


def test_thirty_open_threads_of_the_recorded_shape_keep_their_posts_texts():
    got = shown({"comments": recorded_shape(30) + recorded_shape(5, "RESOLVED")})
    assert size(got) <= THREADS_LIMIT and len(got["comments"]) == 30
    assert got["threads_note"] == f"{RESOLVED_LEFT_OUT.format(count=5)} {DETAILS_LEFT_OUT}"
    for thread, comment in zip(recorded_shape(30), got["comments"]):
        reply = thread["replies"][0]
        assert comment == {"commentId": thread["commentId"], "on": "q" * 29, "posts": [
            {"by": "Jo Example", "me": True, "text": "c" * 85},
            {"postId": reply["postId"], "by": "Jo Example", "me": True, "text": "r" * 30}]}


def test_suggestions_lose_their_times_with_the_posts():
    thread = PENDING["comments"][0]
    suggestion = dict(SUGGESTION, headPost=thread["headPost"], replies=thread["replies"])
    got = shown({"comments": recorded_shape(30), "suggestions": [suggestion]})
    assert got["threads_note"] == DETAILS_LEFT_OUT
    assert "at" not in got["suggestions"][0] and all("at" not in post for post in got["suggestions"][0]["replies"])


def test_when_the_posts_do_not_fit_they_are_left_out_and_said_to_be():
    got = shown({"comments": recorded_shape(100), "suggestions": [SUGGESTION]})
    assert size(got) <= THREADS_LIMIT and got["threads_note"] == POSTS_LEFT_OUT
    assert got["comments"] == [{"commentId": f"doco.O{i:021d}", "on": "q" * 29} for i in range(100)]
    assert got["suggestions"] == [{"suggestionId": "s.style", "what": "Format: style"}]
    assert got["threads_note"] == ("The posts are left out to fit; read_file_content with includeComments gives the"
                                   " comments whole.")


def test_when_the_posts_are_left_out_and_quotes_were_cut_the_note_says_both():
    threads = recorded_shape(100)
    threads[7]["plainTextQuote"] = "q" * 60
    got = shown({"comments": threads})
    assert got["comments"][7]["on"] == "q" * (30 - len(CUT)) + CUT
    assert got["threads_note"] == POSTS_LEFT_OUT_TEXTS_CUT == (
        "The posts are left out and the other texts cut short to fit; read_file_content with includeComments gives"
        " the comments whole.")


def planned(*body, quotes, **segments):
    doc = doc_model.read(made(tab("t.0", "One", *body, **segments)))
    return doc_threads.plan(doc, [{"on_text": quote, "comment": "Why?"} for quote in quotes], [], [])


def test_a_comment_is_googles_request_with_the_passages_range():
    plan = planned("A “word” here", quotes=['"word"'])
    assert plan.on == ["“word”"]
    assert plan.requests == [{"insertComment": {"content": "Why?",
                                               "range": {"startIndex": 3, "endIndex": 9, "tabId": "t.0"}}}]


def test_a_passage_in_a_header_and_in_a_table_cell_names_its_segment_and_positions():
    plan = planned(table(["Cell"]), headers={"h": ["Title"]}, quotes=["Title", "Cell"])
    assert [r["insertComment"]["range"] for r in plan.requests] == [
        {"startIndex": 0, "endIndex": 5, "tabId": "t.0", "segmentId": "h"},
        {"startIndex": 4, "endIndex": 8, "tabId": "t.0"}]


def test_a_passage_after_joined_emoji_is_placed_in_utf16_units():
    plan = planned("👍🏽🇳🇱 the words here", quotes=["the words"])
    start = 1
    assert plan.requests[0]["insertComment"]["range"] == {
        "startIndex": start + 9, "endIndex": start + 18, "tabId": "t.0"}


def test_a_passage_that_occurs_twice_is_refused_with_its_places():
    with pytest.raises(doc_edits.DocRefused) as refused:
        planned("One here", "Two here", quotes=["here"])
    words = doc_edits.SEVERAL.format(text='"here"', count=2, places='- "One here"\n- "Two here"',
                                     advice="Give more of the words around it, or name the tab with tabId.")
    assert str(refused.value) == f"Comment 1: {words} Nothing was sent."


def test_a_quote_of_marks_alone_is_refused_for_it_holds_no_text():
    with pytest.raises(doc_edits.DocRefused) as refused:
        planned("Before.", paragraph("Some ", text("words", inserted="s.1"), text(" more", inserted="s.1", bold=True)),
                quotes=["Before.", "⟦end of suggestion⟧⟦suggested insertion⟧"])
    assert str(refused.value) == ("Comment 2: the words quoted hold no text of the document, only marks: quote the"
                                  " words the comment is on. Nothing was sent.")


def test_a_passage_inside_a_pending_suggestion_is_commented_on():
    plan = planned(paragraph(text("New words", inserted="s.1")), quotes=["words"])
    assert plan.requests[0]["insertComment"]["range"] == {"startIndex": 5, "endIndex": 10, "tabId": "t.0"}


def test_a_reply_a_resolve_and_both_in_one_post():
    replies = [dict(commentId="a", reply="OK"), dict(commentId="b", action="resolve"),
               dict(commentId="c", reply="Wait", action="reopen")]
    assert doc_threads.plan(None, [], replies, []).requests == [
        {"addCommentReply": {"commentId": "a", "post": {"content": "OK"}}},
        {"addCommentReply": {"commentId": "b", "post": {"commentAction": "RESOLVE"}}},
        {"addCommentReply": {"commentId": "c", "post": {"content": "Wait", "commentAction": "REOPEN"}}}]


def test_a_reply_in_a_suggestions_thread_names_the_suggestion():
    plan = doc_threads.plan(None, [], [dict(suggestionId="s", reply="Yes")], [])
    assert plan.requests == [{"addCommentReply": {"suggestionId": "s", "post": {"content": "Yes"}}}]


def test_an_edit_is_googles_updateCommentPost():
    plan = doc_threads.plan(None, [], [], [dict(commentId="a", postId="p", text="New")])
    assert plan.requests == [{"updateCommentPost": {"commentId": "a", "postId": "p", "content": "New"}}]


def test_the_requests_stand_in_the_order_comments_replies_edits():
    doc = doc_model.read(made(tab("a", "One", "Same"), tab("b", "Two", "Same")))
    plan = doc_threads.plan(doc, [dict(on_text="Same", tabId="b", comment="Why?")],
                            [dict(commentId="a", reply="Yes")], [dict(commentId="b", postId="p", text="No")])
    kinds = [next(iter(request)) for request in plan.requests]
    assert kinds == ["insertComment", "addCommentReply", "updateCommentPost"]
    assert plan.requests[0]["insertComment"]["range"]["tabId"] == "b"


LIMIT_MESSAGE = "Give 1 to 50 comments, replies and edits together."
NO_PASSAGE = "on_text is empty: quote the words the comment is on."
THREAD_MESSAGE = "Reply 1: name its thread by commentId or by suggestionId, one of the two."
REFUSALS = [
    ([], [], [], LIMIT_MESSAGE),
    ([dict(on_text="A", comment="B")] * 50, [dict(commentId="a", reply="C")], [], LIMIT_MESSAGE),
    ([dict(on_text="A", comment="")], [], [], "Comment 1: its text is empty."),
    ([dict(on_text="A", comment="B"), dict(on_text="", comment="B")], [], [], "Comment 2: " + NO_PASSAGE),
    ([dict(on_text=" \n", comment="B")], [], [], "Comment 1: " + NO_PASSAGE),
    ([], [dict(commentId="a", suggestionId="s", reply="Yes")], [], THREAD_MESSAGE),
    ([], [dict(reply="Yes")], [], THREAD_MESSAGE),
    ([], [dict(commentId="a")], [], "Reply 1: give reply, action, or both."),
    ([], [dict(commentId="a", reply="", action="resolve")], [], "Reply 1: its text is empty."),
    ([], [dict(suggestionId="s", action="resolve")], [],
     "Reply 1: a suggestion's thread is not resolved or reopened. Accept or reject the suggestion with"
     " settle_doc_suggestions."),
    ([], [], [dict(commentId="a", postId="p", text="")], "Edit 1: its text is empty.")]


@pytest.mark.parametrize("comments,replies,edits,words", REFUSALS)
def test_what_is_refused_before_anything_is_sent(comments, replies, edits, words):
    with pytest.raises(doc_edits.DocRefused) as refused:
        doc_threads.check(comments, replies, edits)
    assert str(refused.value) == words + " Nothing was sent."


def test_two_replies_may_name_the_same_thread():
    replies = [dict(commentId="a", reply=word) for word in ("One", "Two")]
    doc_threads.check([], replies, [])
    assert [r["addCommentReply"]["post"]["content"] for r in doc_threads.plan(None, [], replies, []).requests] == [
        "One", "Two"]


@pytest.mark.parametrize("thread", [{}, {"commentId": ""}, {"commentId": 1}])
def test_a_receipt_without_a_new_threads_id_is_no_receipt(thread):
    judge = doc_threads.judge([{"insertComment": {}}, {"insertComment": {}}])
    replies = [{"insertComment": {"commentThread": t}} for t in ({"commentId": "a"}, thread)]
    assert judge({"replies": [{"errors": [], "api_replies": replies}],
                  "writeControl": {"requiredRevisionId": "after"}}) == ""


RECEIPTS = recorded("docs_thread_receipts.json")
REPLIED, RESOLVED = (RECEIPTS[kind]["replies"][0]["api_replies"][0] for kind in ("reply", "resolve"))


def post(receipt, **changed):
    """A recorded reply's receipt with these fields of its post changed; None leaves one out."""
    made_ = copy.deepcopy(receipt)
    for key, value in changed.items():
        made_["addCommentReply"]["post"].pop(key, None)
        if value is not None:
            made_["addCommentReply"]["post"][key] = value
    return made_


def asked(**post_):
    return {"addCommentReply": {"commentId": "a", "post": post_}}


def judged(requests, *api_replies):
    return doc_threads.judge(requests)({"replies": [{"errors": [], "api_replies": list(api_replies)}],
                                        "writeControl": {"requiredRevisionId": "after"}})


@pytest.mark.parametrize("request_, reply", [
    (asked(content="OK"), REPLIED),
    (asked(commentAction="RESOLVE"), RESOLVED),
    (asked(commentAction="REOPEN"), post(RESOLVED, commentAction="REOPEN")),
    (asked(content="Wait", commentAction="REOPEN"), post(REPLIED, commentAction="REOPEN")),
    (asked(content="Done", commentAction="RESOLVE"), post(REPLIED, commentAction="RESOLVE")),
    ({"addCommentReply": {"suggestionId": "s", "post": {"content": "Yes"}}},
     post(REPLIED, commentAction=None, suggestionAction="NO_SUGGESTION_ACTION_CHANGE")),
    # an action that was not asked is no reason to doubt the receipt (a reply on a resolved thread reopens it)
    (asked(content="OK"), post(REPLIED, commentAction="REOPEN")),
])
def test_a_reply_is_done_on_a_receipt_with_its_post_and_the_action_asked(request_, reply):
    assert judged([request_], reply) is None


@pytest.mark.parametrize("request_, reply", [
    (asked(commentAction="RESOLVE"), REPLIED),
    (asked(commentAction="REOPEN"), RESOLVED),
    (asked(content="Wait", commentAction="REOPEN"), post(REPLIED, commentAction=None)),
    (asked(content="OK"), post(REPLIED, postId=None)),
    (asked(content="OK"), post(REPLIED, postId="")),
    (asked(content="OK"), post(REPLIED, postId=1)),
    (asked(content="OK"), {}),
    # a reply that sent a text is confirmed only by a post that holds one
    (asked(content="OK"), post(RESOLVED, commentAction="NO_COMMENT_ACTION_CHANGE")),
    (asked(content="OK"), post(REPLIED, content="")),
    (asked(content="OK"), post(REPLIED, content=None)),
    (asked(content="OK"), post(REPLIED, content=["OK"])),
    (asked(content="Done", commentAction="RESOLVE"), RESOLVED),
])
def test_a_reply_receipt_without_its_post_or_with_another_action_is_no_receipt(request_, reply):
    assert judged([request_], reply) == ""


def test_accepts_come_before_rejects_each_in_the_order_given():
    assert doc_threads.plan_settling(["s.4", "s.2"], ["s.3", "s.1"]) == [
        {"acceptSuggestion": {"suggestionId": "s.4"}}, {"acceptSuggestion": {"suggestionId": "s.2"}},
        {"rejectSuggestion": {"suggestionId": "s.3"}}, {"rejectSuggestion": {"suggestionId": "s.1"}}]


@pytest.mark.parametrize("accept,reject", [(["s", "s"], []), ([], ["s", "s"]), (["s"], ["s"])])
def test_an_id_named_twice_or_in_both_lists_is_refused(accept, reject):
    with pytest.raises(doc_edits.DocRefused) as refused:
        doc_threads.plan_settling(accept, reject)
    assert str(refused.value) == "s is named twice. Nothing was sent."


@pytest.mark.parametrize("accept,reject", [([], []), ([str(i) for i in range(50)], ["50"])])
def test_no_id_and_fifty_one_ids_are_refused(accept, reject):
    with pytest.raises(doc_edits.DocRefused) as refused:
        doc_threads.plan_settling(accept, reject)
    assert str(refused.value) == "Give 1 to 50 suggestion IDs in accept and reject together. Nothing was sent."
