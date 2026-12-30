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


# Google's answer for two comments made on these passages (test account, 2026-12-29, issue #42): the passage it
# quotes comes written for HTML, each sign once; a post's text comes as written.
WRITTEN_FOR_HTML = [
    ("Tekens: R&D, a < b, c > d, \"dubbel\", 'enkel' [e1]",
     "Tekens: R&amp;D, a &lt; b, c &gt; d, &quot;dubbel&quot;, &#39;enkel&#39; [e1]",
     "Opmerking met R&D, a < b, c > d, \"dubbel\", 'enkel'."),
    ("Letterlijk &lt; en &gt; en &amp; en &quot; en &#39; [e2]",
     "Letterlijk &amp;lt; en &amp;gt; en &amp;amp; en &amp;quot; en &amp;#39; [e2]",
     "Opmerking met letterlijk &lt; en &amp;.")]


@pytest.mark.parametrize("in_the_document, quoted, post", WRITTEN_FOR_HTML)
def test_the_passage_of_a_comment_reads_as_the_document_does_and_a_post_as_it_was_written(in_the_document, quoted, post):
    thread = {"commentId": "c", "status": "OPEN", "plainTextQuote": quoted, "headPost": {"postId": "c", "content": post}}
    assert shown({"comments": [thread]})["comments"] == [
        {"commentId": "c", "on": in_the_document, "posts": [{"postId": "c", "text": post}]}]


def test_the_description_of_a_suggestion_is_given_as_google_gives_it():
    """Measured with the passages above: `summaryText` comes with the signs as they are in the document."""
    described = "Add: “R&D, a < b, c > d, \"dubbel\", 'enkel', &lt;”"
    assert shown({"suggestions": [dict(SUGGESTION, summaryText=described)]})["suggestions"][0]["what"] == described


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


def what(*tabs, **suggestion):
    return shown({"suggestions": [{**SUGGESTION, **suggestion}]}, *tabs)["suggestions"][0]["what"]


def test_googles_own_words_for_a_suggestion_are_given_as_they_are():
    bullet = paragraph("e")
    bullet["paragraph"]["suggestedBulletChanges"] = {"s.style": {}}
    assert what(tab("t.0", "One", bullet)) == "Format: style"


def test_a_suggestion_google_gives_no_words_for_says_what_the_document_marks_it_as():
    """An uploaded Word file's change to a list number's look came with no summaryText (measured 2026-12-26)."""
    bullet = paragraph("e")
    bullet["paragraph"]["suggestedBulletChanges"] = {"s.style": {"bullet": {"textStyle": {"underline": False}}}}
    for no_words in ({"summaryText": ""}, {"summaryText": None}):
        assert what(tab("t.0", "One", bullet), **no_words) == (
            "Google gives no description of this one. The document marks it as: a list item's bullet or number.")
    without = {key: value for key, value in SUGGESTION.items() if key != "summaryText"}
    assert shown({"suggestions": [without]}, tab("t.0", "One", bullet))["suggestions"][0] == {
        "suggestionId": "s.style", "lines": [1],
        "what": doc_threads.NO_WORDS_BUT.format(marks="a list item's bullet or number")}


def test_the_marks_of_a_suggestion_without_words_come_in_one_order_and_an_unknown_one_by_googles_name():
    inserted = paragraph(text("a", inserted="s.style"), text("b", deleted="s.style"))
    styled = paragraph(text("c", style_change={"bold": True}))
    changed, other = paragraph("d"), paragraph("e")
    changed["paragraph"]["suggestedParagraphStyleChanges"] = {"s.style": {}}
    changed["paragraph"]["suggestedBulletChanges"] = {"s.style": {}}
    other["paragraph"]["suggestedPositionedObjectIds"] = {"kix.box": ["s.style"]}
    assert what(tab("t.0", "One", other, changed, styled, inserted, "s.style"), summaryText="") == (
        "Google gives no description of this one. The document marks it as: something added, something deleted, the"
        " look or the link of text, a paragraph's style, a list item's bullet or number, suggestedPositionedObjectIds.")


def test_a_suggestion_without_words_that_the_body_does_not_mark_says_only_that():
    in_header = paragraph(text("a", inserted="s.style"))
    assert what(tab("t.0", "One", "Body", headers={"h": [in_header]}), summaryText="") == doc_threads.NO_WORDS


def test_a_suggestion_without_words_keeps_its_id_past_the_budget():
    bullet = paragraph("e")
    bullet["paragraph"]["suggestedBulletChanges"] = {"s.style": {}}
    threads = {"suggestions": [dict(SUGGESTION, summaryText="")], "comments": recorded_shape(400)}
    assert shown(threads, tab("t.0", "One", bullet))["suggestions"] == [{"suggestionId": "s.style"}]


# ── A comment that came in with an uploaded file: Google gives no passage, its text rendering marks it ──────────

FROM_FILE = {"commentId": "doco.c-1_A", "anchorId": "kix.cmt0", "status": "OPEN",
             "headPost": {"postId": "doco.c-1_A", "author": {"displayName": "Jo Example"}, "content": "Why twelve?",
                          "fromImportedDocument": True}}
RENDERING = ("# **<comment_start id=doco.title>An agreement<comment_end id=doco.title>**\n"
             "    1.  <comment_start id=doco.c-1_A>The cap is twelve months of fees.<comment_end id=doco.c-1_A>\n"
             "    2.  Disputes go <comment_start id=doco.outer>to <comment_start id=doco.inner>the court"
             "<comment_end id=doco.inner> of the place<comment_end id=doco.outer> where it sits.\n"
             "| <comment_start id=doco.cell>Name: A. Example<comment_end id=doco.cell> | Name: B. Example |\n"
             "<comment_start id=doco.two>the end of one line\n    3.  and the start of the next<comment_end id=doco.two>\n"
             "<comment_start id=doco.open>never closed\n<comment_start id=doco.empty><comment_end id=doco.empty>")


def test_a_passage_is_the_renderings_text_between_the_comments_start_and_end():
    ids = ["doco.title", "doco.c-1_A", "doco.outer", "doco.inner", "doco.cell", "doco.two"]
    assert doc_threads.passages(RENDERING, ids) == {
        "doco.title": "An agreement", "doco.c-1_A": "The cap is twelve months of fees.",
        "doco.outer": "to the court of the place", "doco.inner": "the court", "doco.cell": "Name: A. Example",
        "doco.two": "the end of one line 3.  and the start of the next"}


def test_only_the_comments_asked_for_are_looked_up_and_one_without_a_whole_passage_has_none():
    assert doc_threads.passages(RENDERING, ["doco.inner", "doco.open", "doco.empty", "doco.absent", "doco.c"]) == {
        "doco.inner": "the court"}


@pytest.mark.parametrize("rendering", [None, "", {"text": "x"}, 7])
def test_a_rendering_that_is_no_text_gives_no_passage(rendering):
    assert doc_threads.passages(rendering, ["doco.c-1_A"]) == {}


def test_the_comments_a_listing_shows_without_a_passage_are_named():
    quoted = PENDING["comments"][0]
    answer = made(tab("t.0", "One", "Body"))
    assert doc_threads.unquoted(listed(answer, doc_model.read(answer))) == []
    answer["content"]["comments"] = [quoted, FROM_FILE, dict(FROM_FILE, commentId="doco.other", plainTextQuote="")]
    assert doc_threads.unquoted(listed(answer, doc_model.read(answer))) == ["doco.c-1_A", "doco.other"]


def test_a_comment_the_budget_leaves_out_or_shows_by_its_id_alone_is_not_looked_up():
    """A passage that would not be shown is not worth a read."""
    answer = made(tab("t.0", "One", "Body"))
    long_post = {"postId": "p", "author": {"displayName": "Jo Example"}, "content": "w" * 290}
    quoted = [{"commentId": f"doco.q{n}", "plainTextQuote": "Body", "status": "OPEN", "headPost": long_post,
               "replies": [long_post] * 3} for n in range(12)]
    answer["content"]["comments"] = [*quoted, dict(FROM_FILE, status="RESOLVED")]
    left_out = listed(answer, doc_model.read(answer))
    assert "resolved comment threads are not shown" in left_out["threads_note"]
    assert doc_threads.unquoted(left_out) == []
    answer["content"]["comments"] = [dict(FROM_FILE, commentId=f"doco.f{n}", replies=[long_post] * 3)
                                     for n in range(600)]
    ids_only = listed(answer, doc_model.read(answer))
    assert doc_threads.ONLY_IDS in ids_only["threads_note"] and doc_threads.unquoted(ids_only) == []
    answer["content"]["comments"] = answer["content"]["comments"][:60]
    posts_left_out = listed(answer, doc_model.read(answer))
    assert doc_threads.POSTS_LEFT_OUT in posts_left_out["threads_note"]
    assert len(doc_threads.unquoted(posts_left_out)) == 60


def test_the_spaces_within_a_line_of_a_passage_stay_and_a_line_end_becomes_one_space():
    """Astra, round 2: "a  b" is not "a b", which the document can hold too."""
    rendering = 'Replace "a b" with <comment_start id=doco.c>"a  b",   \n    4.  then\tgo  on <comment_end id=doco.c>.'
    assert doc_threads.passages(rendering, ["doco.c"]) == {"doco.c": '"a  b", 4.  then\tgo  on '}


def test_the_spaces_at_the_ends_of_a_passage_stay_and_a_passage_of_spaces_alone_is_none():
    """Astra and Terra, round 3: in "A = B and C=D" the passage " = " is one place, "=" two."""
    rendering = "A<comment_start id=doco.c> = <comment_end id=doco.c>B and C=D<comment_start id=doco.s>  \n <comment_end id=doco.s>"
    assert doc_threads.passages(rendering, ["doco.c", "doco.s"]) == {"doco.c": " = "}


def test_a_sign_the_rendering_escaped_is_given_as_the_document_has_it():
    """Measured 2026-12-26: text typed in a document that looks like a mark comes escaped, so it is never one."""
    rendering = ("<comment_start id=doco.c>Literal \\<comment\\_start id=abc\\>text\\<comment\\_end id=abc\\> and"
                 " \\`\\<comment\\_start id=doco.c\\>\\` here, a\\\\b.<comment_end id=doco.c>")
    assert doc_threads.passages(rendering, ["doco.c", "abc"]) == {
        "doco.c": "Literal <comment_start id=abc>text<comment_end id=abc> and `<comment_start id=doco.c>` here, a\\b."}


def test_a_comment_without_googles_passage_takes_the_one_given_and_googles_own_wins():
    answer = made(tab("t.0", "One", "Body"))
    quoted = PENDING["comments"][0]
    answer["content"]["comments"] = [quoted, FROM_FILE]
    given = {"doco.c-1_A": "The cap is twelve months of fees.", quoted["commentId"]: "something else"}
    got = listed(answer, doc_model.read(answer), given)["comments"]
    assert [c.get("on") for c in got] == ["Line 3 has", "The cap is twelve months of fees."]
    assert "on" not in listed(answer, doc_model.read(answer))["comments"][1]


def test_a_long_passage_from_the_rendering_is_whole_while_the_listing_fits_and_cut_like_googles_past_it():
    answer = made(tab("t.0", "One", "Body"))
    answer["content"]["comments"] = [FROM_FILE]
    assert listed(answer, doc_model.read(answer), {"doco.c-1_A": "w" * 400})["comments"][0]["on"] == "w" * 400
    answer["content"]["comments"] = [FROM_FILE, dict(comments(1)[0], plainTextQuote="x" * 13_000)]
    got = listed(answer, doc_model.read(answer), {"doco.c-1_A": "w" * 9000})
    passage, quote = (comment["on"] for comment in got["comments"])
    assert passage == "w" * (len(quote) - len(CUT)) + CUT and quote == "x" * (len(quote) - len(CUT)) + CUT
    assert got["threads_note"] == f"{DETAILS_LEFT_OUT} {TEXTS_SHORTENED}" and got["passages_note"]


def test_a_document_without_threads_gives_empty_lists():
    assert shown({}) == {"comments": [], "suggestions": [], "settled": 0}


def comments(count):
    return [{"commentId": str(i), "status": "OPEN", "headPost": {"postId": str(i), "content": "é" * 2000}}
            for i in range(count)]


def test_long_texts_in_a_listing_that_fits_its_budget_are_whole_and_nothing_is_said():
    """Issue #46: a post of 416 characters came cut at 300 with room to spare, and no word of where the rest was."""
    note = "LEFT OPEN FOR Y " + "x" * 400
    threads = [dict(comments(1)[0], plainTextQuote="q" * 2000),
               {"commentId": "n", "status": "OPEN", "headPost": {"postId": "n", "content": note}}]
    got = shown({"comments": threads, "suggestions": [dict(SUGGESTION, summaryText="é" * 3000)]})
    assert [post["text"] for comment in got["comments"] for post in comment["posts"]] == ["é" * 2000, note]
    assert got["comments"][0]["on"] == "q" * 2000 and got["suggestions"][0]["what"] == "é" * 3000
    assert sorted(got) == ["comments", "settled", "suggestions"]


def size(result):
    return len(json.dumps(result, ensure_ascii=False))


def test_past_the_budget_resolved_threads_go_first_and_are_counted_and_the_texts_stay_whole():
    threads = comments(14)
    for thread in threads[4:]:
        thread["status"] = "RESOLVED"
    got = shown({"comments": threads})
    kept = len(got["comments"])
    assert 4 < kept < 14 and size(got) <= THREADS_LIMIT
    assert [c["commentId"] for c in got["comments"]] == [str(i) for i in range(kept)]
    assert got["threads_note"] == RESOLVED_LEFT_OUT.format(count=14 - kept)
    assert all(comment["posts"][0]["text"] == "é" * 2000 for comment in got["comments"])


@pytest.mark.parametrize("count", [3, 8, 16, 30, 60, 140])
def test_past_the_budget_the_texts_are_cut_to_the_longest_length_that_fits_and_the_note_says_where_they_are_whole(count):
    """Not to a fixed length: every text no longer than the cut is whole, and one character more would not fit."""
    lengths = [25, 200, 450, 900, 1500] + [5000] * count
    threads = [{"commentId": str(i), "status": "OPEN", "headPost": {"postId": str(i), "content": "é" * length}}
               for i, length in enumerate(lengths)]
    got = shown({"comments": threads, "suggestions": [dict(SUGGESTION, summaryText="w" * 5000)]})
    posts = [comment["posts"][0]["text"] for comment in got["comments"]]
    cut = len(got["suggestions"][0]["what"])
    assert got["suggestions"][0]["what"] == "w" * (cut - len(CUT)) + CUT and 30 <= cut < 5000
    assert posts == ["é" * length if length <= cut else "é" * (cut - len(CUT)) + CUT for length in lengths]
    assert size(got) <= THREADS_LIMIT < size(got) + sum(length > cut for length in [*lengths, 5000])
    assert got["threads_note"] == f"{DETAILS_LEFT_OUT} {TEXTS_SHORTENED}" == (
        "To fit, the posts' times are left out, and a first post's postId where it is its thread's commentId. The texts"
        " are cut short to fit; read_file_content with includeComments gives the comments whole.")


def test_a_post_shorter_than_the_cut_the_others_need_stays_whole():
    """Astra, round 1: with cuts to fixed lengths, a note of 200 characters came cut to 100 beside posts of 300."""
    lengths = [200, 1000] + [300] * 31
    threads = [{"commentId": f"c{i}", "status": "OPEN", "plainTextQuote": "q" * (101 if i < 2 else 1),
                "headPost": {"postId": f"c{i}", "createTime": "2026-12-30T06:00:00Z", "content": "n" * length}}
               for i, length in enumerate(lengths)]
    got = shown({"comments": threads})
    posts = [comment["posts"][0]["text"] for comment in got["comments"]]
    assert posts[0] == "n" * 200 and 200 < len(posts[1]) < 300 and posts[1].endswith(CUT)
    assert got["threads_note"] == f"{DETAILS_LEFT_OUT} {TEXTS_SHORTENED}" and size(got) <= THREADS_LIMIT


def one_at_a_time(threads):
    """How many resolved threads are left out when they go one by one, the last first, until the listing fits."""
    answer = made(tab("t.0", "One", "Body"))
    count = 0
    while True:
        shown_ = [t for t in threads if t["status"] == "OPEN"] + [t for t in threads if t["status"] != "OPEN"]
        result = {"comments": [doc_threads._comment(t, {}) for t in shown_[:len(shown_) - count]], "suggestions": [], "settled": 0}
        if count:
            result["threads_note"] = RESOLVED_LEFT_OUT.format(count=count)
        if size(result) <= THREADS_LIMIT or count == sum(t["status"] != "OPEN" for t in threads):
            return count
        count += 1


@pytest.mark.parametrize("opened, resolved, length", [
    (0, 1, 13_000), (0, 9, 2000), (1, 1, 11_800), (2, 30, 700), (4, 10, 2000), (5, 12, 1100), (0, 300, 90), (3, 150, 150),
    (6, 2, 1990), (7, 3, 1700), (1, 11, 1085), (1, 99, 5), (0, 400, 1), (20, 5, 2000)])
def test_as_few_resolved_threads_are_left_out_as_when_they_went_one_at_a_time(opened, resolved, length):
    threads = [{"commentId": f"c{i}", "status": "OPEN" if i < opened else "RESOLVED",
                "headPost": {"postId": f"p{i}", "content": "n" * (length + i % 7)}} for i in range(opened + resolved)]
    got = shown({"comments": copy.deepcopy(threads)})
    count = one_at_a_time(threads)
    assert [c["commentId"] for c in got["comments"]] == [f"c{i}" for i in range(opened + resolved - count)]
    note = got.get("threads_note", "")
    assert note.startswith(RESOLVED_LEFT_OUT.format(count=count)) if count else "resolved" not in note


def test_a_listing_of_many_long_threads_takes_its_size_a_few_times_not_once_for_each_thread(monkeypatch):
    """Astra, round 2: 720 resolved threads with whole posts of 1,700 characters, the size taken for each, took 3 seconds."""
    threads = [{"commentId": f"c{i}", "status": "OPEN" if i < 130 else "RESOLVED", "plainTextQuote": "q" * 40,
                "headPost": {"postId": f"c{i}", "content": 'a"\\\n' * 425 + "😀"}} for i in range(850)]
    taken = []
    measure = doc_threads._size
    monkeypatch.setattr(doc_threads, "_size", lambda result: taken.append(1) or measure(result))
    got = shown({"comments": threads})
    assert len(got["comments"]) == 130 and RESOLVED_LEFT_OUT.format(count=720) in got["threads_note"]
    assert size(got) <= THREADS_LIMIT and len(taken) < 40


def test_resolved_threads_are_all_left_out_before_a_text_of_an_open_one_is_cut():
    threads = comments(40)
    for thread in threads[20:]:
        thread["status"] = "RESOLVED"
    got = shown({"comments": threads})
    assert [c["commentId"] for c in got["comments"]] == [str(i) for i in range(20)] and size(got) <= THREADS_LIMIT
    assert got["threads_note"] == f"{RESOLVED_LEFT_OUT.format(count=20)} {DETAILS_LEFT_OUT} {TEXTS_SHORTENED}"
    cut = len(got["comments"][0]["posts"][0]["text"])
    assert 300 < cut < 2000 and all(comment["posts"][0]["text"] == "é" * (cut - len(CUT)) + CUT for comment in got["comments"])


def test_texts_too_many_to_fit_even_cut_to_the_shortest_are_cut_to_it_where_they_stay_and_the_posts_left_out():
    threads = [{"commentId": f"c{i}", "status": "OPEN", "plainTextQuote": "q" * (31 if i == 7 else 30),
                "headPost": {"postId": f"p{i}", "content": "n" * 40}} for i in range(170)]
    got = shown({"comments": threads})
    assert got["comments"][7] == {"commentId": "c7", "on": "q" * (30 - len(CUT)) + CUT}
    assert got["comments"][8] == {"commentId": "c8", "on": "q" * 30} and got["threads_note"] == POSTS_LEFT_OUT_TEXTS_CUT


def texts(listing):
    for comment in listing["comments"]:
        yield comment.get("on", "")
        yield from (post["text"] for post in comment.get("posts", []))
    for suggestion in listing["suggestions"]:
        yield suggestion.get("what", "")
        yield from (post["text"] for post in suggestion.get("replies", []))


@pytest.mark.parametrize("count", [1, 2, 5, 9, 12, 20, 40, 60, 100, 250, 600])
@pytest.mark.parametrize("length", [29, 200, 416, 1199, 1201, 2000, 13_000])
@pytest.mark.parametrize("resolved", [0, 3])
def test_a_listing_with_a_cut_text_or_a_text_left_out_always_says_where_the_whole_texts_are(count, length, resolved):
    """Whatever the listing holds: without a note it is as Google gave it, and with a text cut or the posts left out
    the note names read_file_content."""
    threads = [{"commentId": f"c{i}", "status": "RESOLVED" if i >= count - resolved else "OPEN", "plainTextQuote": "q" * length,
                "headPost": {"postId": f"c{i}", "content": "é" * length}, "replies": [{"postId": f"r{i}", "content": "r" * length}]}
               for i in range(count)]
    suggestions = [dict(SUGGESTION, summaryText="w" * length, replies=[{"postId": "sr", "content": "s" * length}])]
    got = shown({"comments": copy.deepcopy(threads), "suggestions": suggestions})
    whole = {"q" * length, "é" * length, "r" * length, "w" * length, "s" * length}
    posts_left_out = any("posts" not in comment for comment in got["comments"])
    if "threads_note" not in got:
        assert len(got["comments"]) == count and set(texts(got)) == whole and not posts_left_out
    if posts_left_out or set(texts(got)) - whole - {""}:
        assert "read_file_content with includeComments gives the comments whole." in got["threads_note"]
        assert all(text in whole or text.endswith(CUT) for text in texts(got) if text)
    assert size(got) <= THREADS_LIMIT or got["threads_note"].endswith(ONLY_IDS)


def test_sixty_open_threads_with_long_posts_keep_every_id_within_the_budget():
    suggestions = [dict(SUGGESTION, suggestionId=f"s.{i}") for i in range(20)]
    got = shown({"comments": comments(60), "suggestions": suggestions})
    assert size(got) <= THREADS_LIMIT and got["threads_note"] == f"{DETAILS_LEFT_OUT} {TEXTS_SHORTENED}"
    assert [c["commentId"] for c in got["comments"]] == [str(i) for i in range(60)]
    assert [s["suggestionId"] for s in got["suggestions"]] == [f"s.{i}" for i in range(20)]


def test_long_quotes_are_cut_with_the_posts_and_a_suggestion_shows_its_first_ten_lines():
    comment = dict(comments(1)[0], plainTextQuote="x" * 13_000)
    changed = [paragraph(text("a", inserted="s.style")) for _ in range(40)]
    got = shown({"comments": [comment], "suggestions": [SUGGESTION]}, tab("t.0", "One", *changed))
    cut = len(got["comments"][0]["on"])
    assert got["comments"][0]["on"] == "x" * (cut - len(CUT)) + CUT and 2000 < cut < 13_000
    assert got["comments"][0]["posts"][0]["text"] == "é" * 2000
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
