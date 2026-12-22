"""Threads from Google's recorded reads and their lines in made documents."""
import copy
import json

import doc_model
from doc_threads import CUT, RESOLVED_LEFT_OUT, TEXTS_SHORTENED, THREADS_LIMIT, listed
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
    assert size(got) <= THREADS_LIMIT and got["threads_note"] == TEXTS_SHORTENED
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
    assert size(got) > THREADS_LIMIT and got["threads_note"] == TEXTS_SHORTENED
    assert got["comments"] == [{"commentId": str(i)} for i in range(600)]
