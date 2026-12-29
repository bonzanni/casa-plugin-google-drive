"""Planned changes to a Google Doc: what the document reads after Google's rules are applied to the requests."""
import copy
import json
import random
import re
from functools import cache
from itertools import count, groupby, pairwise, takewhile, product
from pathlib import Path

import pytest

import doc_edits as de
import doc_model as dm
import docs_apply
from docs_made import (bullets, cell, checks, contents, date, footnote, image, made, nested, numbered, numbers,
                       paragraph, person, rich_link, section_break, tab, table, text)
from docs_apply import applied
from google_kinds import KINDS
from raw_edits import ALLOWED, RawEditRefused

FIXTURES = Path(__file__).parent / "fixtures"
TS = ("bold,italic,underline,strikethrough,smallCaps,backgroundColor,foregroundColor,fontSize,weightedFontFamily,"
      "baselineOffset,link")
BOLD, ITALIC = {"bold": True}, {"italic": True}
LINKED = {"bold": True, "underline": True, "foregroundColor": {"color": {"rgbColor": {"blue": 0.8}}},
          "link": {"url": "https://a.example/"}}
BREAK = "⟦line break⟧"
PAGE_BREAK = {"pageBreak": {"textStyle": {}}, "_length": 1}
SKIN, FLAG, OTHER_FLAG = "👍🏽", "🇳🇱", "🇩🇪"
BLACK_FLAG = "\U0001F3F4"
ENGLAND = BLACK_FLAG + "".join(chr(0xE0000 + ord(letter)) for letter in "gbeng") + "\U000E007F"


def reference(words):
    """Words with a link of their own, as a clause reference has."""
    return text(words, underline=True, link={"url": f"https://a.example/{words.split()[-1].strip('§')}"})


BOOKMARK = {"bookmark": {"id": "id.x", "tabId": "t.0"}}


def in_link_of(number, words):
    return text(words, underline=True, link={"url": f"https://a.example/{number}"})


def one(*body, **kwargs):
    """A document of one tab."""
    return made(tab("t.0", "Tab 1", *body, **kwargs))


def change(old, new, **more):
    return {"old_text": old, "new_text": new, **more}


def runs(units):
    """Units as (text, look) pairs, neighbours of one look together, a mark by itself."""
    found = []
    for unit in units:
        if found and not unit.mark and not found[-1][2] and found[-1][1] == unit.style:
            found[-1][0] += unit.text
        else:
            found.append([unit.text, unit.style, unit.mark])
    return [(words, look) for words, look, _ in found]


def shape(answer):
    """All of a document that a replacement could harm: each paragraph's place, kind, list, style, text and looks."""
    return [(each.tab, each.segment, each.place, each.start, each.end, each.kind, each.level, each.list_id,
             each.style, runs(each.units)) for each in dm.read(answer).paragraphs]


def checked_plan(answer, *replacements, **kwargs):
    """The plan, its requests held to what every one must have: its tab, and every text field but a link's set
    outright."""
    plan = de.plan_replacements(dm.read(answer), list(replacements), **kwargs)
    for request in plan.requests:
        ((kind, inner),) = request.items()
        assert kind in ("insertText", "deleteContentRange", "updateTextStyle")
        assert (inner.get("range") or inner["location"])["tabId"]
        if kind == "updateTextStyle":       # what is put inside linked words has their link
            assert inner["fields"] in (TS, TS.removesuffix(",link"))
    return plan


def refusal(answer, *replacements, **kwargs):
    with pytest.raises(de.DocRefused) as refused:
        de.plan_replacements(dm.read(answer), list(replacements), **kwargs)
    return str(refused.value)


# --- the model of Google's rules, against what Google did ---

RECORDED = json.loads((FIXTURES / "docs_recorded_edits.json").read_text())


def recorded_shape(answer):
    """`shape`, the IDs that Google makes up left out: the images', the new headings' (281, 324), and each list's,
    numbered as it comes."""
    words = re.sub(r"(image )kix\.[\w-]+", r"\1ID", json.dumps(shape(answer)))
    for made_up in ("h.ot9m3p5w8sxj", "h.5h25ege40y5z"):
        words = words.replace(f'"headingId": "{made_up}", ', "")
    list_ids = dict.fromkeys(each.list_id for each in dm.read(answer).paragraphs if each.list_id)
    for number, list_id in enumerate(list_ids):
        words = words.replace(f'"{list_id}"', f'"list {number}"')
    return json.loads(words)


@pytest.mark.parametrize("before, requests, after", [
    ("177", "179", "180"), ("180", "181", "182"), ("182", "183", "184"), ("184", "185", "186"),
    ("186", "187", "188"), ("188", "189", "190"), ("190", "191", "192"),
    ("204", "205", "206"), ("206", "207", "208"), ("208", "209", "210"),
    ("279", "280", "281"), ("318", "319", "320"), ("320", "321", "322"), ("322", "323", "324"),
    ("329", "330", "331"), ("331", "332", "333"), ("333", "334", "335"), ("335", "336", "337"),
    ("360", "361", "362"), ("362", "363", "364"), ("364", "367", "368")])
def test_the_model_of_googles_rules_does_what_google_did(before, requests, after):
    assert recorded_shape(applied(RECORDED[before], RECORDED[requests])) == recorded_shape(RECORDED[after])
    assert recorded_shape(RECORDED[before]) != recorded_shape(RECORDED[after])


def test_google_took_this_plan_for_two_words_of_one_sentence():
    plan = checked_plan(RECORDED["335"], change("A very bold word here.", "One very bold word there."))
    assert plan.requests == RECORDED["336"]


def test_google_sets_no_link_to_a_bookmark():
    with pytest.raises(docs_apply.Refused, match="Cannot link to an invalid bookmark ID"):
        applied(RECORDED["353"], RECORDED["354"])


def test_new_words_in_a_link_to_a_bookmark_go_where_google_gave_them_the_link():
    """Recordings 360 to 364: before the last character of the link, and after the first when all of it goes."""
    for before, old_text, new_text, requests, after in (
            ("360", "Section 1", "Section 78", "361", "362"), ("362", "Section 2", "Clause 9", "363", "364")):
        plan = checked_plan(RECORDED[before], change(old_text, new_text))
        (style,) = [each["updateTextStyle"] for each in plan.requests if "updateTextStyle" in each]
        assert [each for each in plan.requests if "updateTextStyle" not in each] == RECORDED[requests]
        assert "link" not in style["textStyle"] and style["fields"] == TS.removesuffix(",link")
        assert recorded_shape(applied(RECORDED[before], plan.requests)) == recorded_shape(RECORDED[after])
        assert plan.result["note"].startswith(f'"{new_text}" now links to the bookmark id.')


def test_a_link_to_a_web_address_is_set_too():
    """Google takes it (356), and what text put at the edge of a link gets is not measured: where one character has the
    link, and where another replacement takes away the linked words beside it."""
    for words, replacements, left in (("1", [change("1", "2")], "2"),
                                      ("1 2", [change("1 ", "1 3 "), change("2", "")], "1 3 ")):
        before = one(paragraph("a ", text(words, **LINKED), "."))
        plan = checked_plan(before, *replacements)
        assert plan.requests[-1]["updateTextStyle"]["textStyle"] == LINKED
        assert shape(applied(before, plan.requests)) == shape(one(paragraph("a ", text(left, **LINKED), ".")))


def at(start, end=None, **more):
    """A location, or a range when there is an end."""
    return {"index": start, "tabId": "t.0", **more} if end is None else {
        "startIndex": start, "endIndex": end, "tabId": "t.0", **more}


@pytest.mark.parametrize("fields, look", [(TS, {}), ("bold", {}), ("italic", BOLD), (TS.replace("bold,", ""), BOLD)])
def test_a_field_named_and_not_given_is_cleared_and_one_not_named_stays(fields, look):
    after = applied(one(paragraph(text("bold", bold=True), " plain")), [
        {"insertText": {"location": at(5), "text": "er"}},
        {"updateTextStyle": {"range": at(5, 7), "textStyle": {}, "fields": fields}}])
    units = dm.read(after).paragraphs[0].units
    assert "".join(unit.text for unit in units) == "bolder plain"
    assert [unit.style for unit in units[4:6]] == [look, look]
    assert units[3].style == BOLD


def test_inserted_text_looks_like_what_stands_before_it_and_at_a_paragraphs_start_after_it():
    before = one("x", paragraph(text("bold", bold=True), text("lean", italic=True)))
    for position, look in ((3, BOLD), (7, BOLD), (8, ITALIC)):
        after = applied(before, [{"insertText": {"location": at(position), "text": "Z"}}])
        (unit,) = [unit for unit in dm.read(after).paragraphs[1].units if unit.text == "Z"]
        assert unit.style == look


def test_a_line_end_google_needs_is_not_deleted():
    before = one("before", table(["cell"]), "after", "end")
    doc = dm.read(before)
    stays = [each for each in doc.paragraphs if each.end_must_stay]
    assert [each.text for each in stays] == ["before", "cell", "end"]
    for each in stays:
        with pytest.raises(docs_apply.Refused):
            applied(before, [{"deleteContentRange": {"range": at(each.start, each.end)}}])
    (after,) = [each for each in doc.paragraphs if each.text == "after"]
    kept = applied(before, [{"deleteContentRange": {"range": at(after.start, after.end)}}])
    assert [each.text for each in dm.read(kept).paragraphs] == ["before", "cell", "end"]


# --- what a replacement leaves ---

LISTS = {"kix.list": bullets()}
FIVE = {
    "headers": {}, "footers": {"kix.foot": ["{{name}} foot"]}, "footnotes": {"kix.note": [" see {{name}}"]}}

# name: the document, the replacements, the document they leave (written out, not computed)
CASES = {
    "a word": (
        one("The term is twelve months.", "Twelve."), [change("is twelve months", "is six months")],
        one("The term is six months.", "Twelve.")),
    "new words look like the first word replaced": (
        one(paragraph("A ", text("bold", bold=True), text("-face", italic=True), " word")),
        [change("A bold-face word", "A strong word")],
        one(paragraph("A ", text("strong", bold=True), " word"))),
    "words between two changed ones keep their look": (
        one(paragraph("A ", text("very bold", bold=True), " word here.")),
        [change("A very bold word here.", "One very bold word there.")],
        one(paragraph("One ", text("very bold", bold=True), " word there."))),
    "words changed side by side look like the first of them": (
        one(paragraph(text("Fee:", bold=True), " 100 ", text("euro", italic=True))),
        [change("Fee: 100 euro", "Rate: 200 dollar")],
        one(paragraph(text("Rate:", bold=True), " 200 dollar"))),
    "of two linked references one goes": (
        one(paragraph("See ", reference("Section 1"), " and ", reference("Section 2"), ".")),
        [change("See Section 1 and Section 2.", "See Section 2.")],
        one(paragraph("See ", reference("Section 2"), "."))),
    "of two linked references one goes, without a full stop": (
        one(paragraph("See ", reference("Section 1"), " and ", reference("Section 2"))),
        [change("See Section 1 and Section 2", "See Section 2")],
        one(paragraph("See ", reference("Section 2")))),
    "of three linked references one goes, and the words between change": (
        one(paragraph("See ", reference("Section 1"), " and ", reference("Section 2"), " or ", reference("Section 3"))),
        [change("See Section 1 and Section 2 or Section 3", "See Section 2 and Section 3")],
        one(paragraph("See ", reference("Section 2"), " and ", reference("Section 3")))),
    "a reference put in before a linked one": (
        one(paragraph("See ", reference("Section 2"))), [change("See Section 2", "See Section 1 and Section 2")],
        one(paragraph("See Section 1 and ", reference("Section 2")))),
    "a space inside a link goes and the words before it change": (
        one(paragraph("See ", reference("§ 12"))), [change("See § 12", "Refer to §12")],
        one(paragraph("Refer to ", reference("§12")))),
    "the one linked word of a sentence": (
        one(paragraph("pay the ", reference("rent"), " and the applicable taxes")),
        [change("pay the rent and the applicable taxes", "pay rent plus the taxes")],
        one(paragraph("pay ", reference("rent"), " plus the taxes"))),
    "of two that read the same the linked one stays": (
        one(paragraph("Section 2 and ", reference("Section 2"))), [change("Section 2 and Section 2", "Section 2")],
        one(paragraph(reference("Section 2")))),
    "the end of a word that looks otherwise stays": (
        one(paragraph("the 15", text("th", baselineOffset="SUPERSCRIPT"), " of May")),
        [change("15th", "20th")],
        one(paragraph("the 20", text("th", baselineOffset="SUPERSCRIPT"), " of May"))),
    "the start of a word that is linked stays": (
        one(paragraph("See ", reference("Section 12"), "a.")), [change("Section 12a", "Section 12b")],
        one(paragraph("See ", reference("Section 12"), "b."))),
    "both ends of such a word stay, and one that looks the same all over goes whole": (
        one(paragraph("m", text("2", baselineOffset="SUPERSCRIPT"), "x, ", text("cat", bold=True))),
        [change("m2x, cat", "m3x, cut")],
        one(paragraph("m", text("3", baselineOffset="SUPERSCRIPT"), "x, ", text("cut", bold=True)))),
    "letters put into such a word, whole characters only": (
        one(paragraph("cafe", text("\u0301s", bold=True), ", 1", text("st", italic=True))),
        [change("cafe\u0301s, 1st", "cafes, 21st")],
        one(paragraph("cafe", text("s", bold=True), ", 21", text("st", italic=True)))),
    "a letter is taken for one end only": (
        one(paragraph("1", text("1", bold=True), ", 2", text("2", bold=True), "2")),
        [change("11, 222", "111, 22")],
        one(paragraph("1", text("11", bold=True), ", 2", text("2", bold=True)))),
    "of several words changed side by side the ends are looked at": (
        one(paragraph("12", text("a", bold=True), " or 3", text("b", italic=True))),
        [change("12a or 3b", "12c and 4b")],
        one(paragraph("12", text("c and 4", bold=True), text("b", italic=True)))),
    "a sign before the linked word goes too": (
        one(paragraph("x (", text("here", **LINKED), ") y")), [change("(here", "there")],
        one(paragraph("x ", text("there", **LINKED), ") y"))),
    "a sign in one link before a word in another": (
        one(paragraph("x ", in_link_of(1, "(("), text("here", link=BOOKMARK), " y")), [change("((here", "there")],
        one(paragraph("x ", text("there", link=BOOKMARK), " y"))),
    "a linked sign before a word without the link": (
        one(paragraph("x ", text("((", **LINKED), "here) y")), [change("((here", "there")],
        one(paragraph("x there) y"))),
    "two lines in a link": (
        one(paragraph("see ", text("the plan", **LINKED), " x")), [change("the plan", "a\nb")],
        one(paragraph("see ", text("a", **LINKED)), paragraph(text("b", **LINKED), " x"))),
    "as many references as there were, two of them others: the words stay, each in the link it has": (
        one(paragraph("See ", reference("Section 1"), "; see ", reference("Section 2"), "; see ",
                      reference("Section 3"), ", ", reference("Section 4"), ".")),
        [change("See Section 1; see Section 2; see Section 3, Section 4.",
                "Compare Section 78 or Section 3; see Section 65 or Section 4.")],
        one(paragraph("Compare ", in_link_of(1, "Section 78 or"), " ", in_link_of(2, "Section 3"), "; see ",
                      in_link_of(3, "Section 65 or"), " ", reference("Section 4"), "."))),
    "one linked word that goes to the front: the rest stays": (
        one(paragraph("one ", text("two", bold=True), " three ", reference("four"))),
        [change("one two three four", "four one two three")],
        one(paragraph("four one ", text("two", bold=True), " three"))),
    "a quote that opened and now closes": (
        one("a “b” c"), [change('a "b" c', 'a-"b" c')], one("a-”b” c")),
    "a linked word that also stands without its link": (
        one(paragraph("Pay 1 euro under ", reference("1"))), [change("Pay 1 euro under 1", "Pay 1 euro")],
        one("Pay 1 euro")),
    "words put in, taken out and replaced in one sentence": (
        one(paragraph("The ", text("old", bold=True), " lease of ", text("the plan", **LINKED), " ends in May.")),
        [change("The old lease of the plan ends in May.", "The lease, of the plan, ends early in June.")],
        one(paragraph("The lease, of ", text("the plan", **LINKED), ", ends early in June."))),
    "a word that is there twice": (
        one(paragraph("the cat and ", text("the", bold=True), " dog")),
        [change("the cat and the dog", "a cat and the bird")],
        one(paragraph("a cat and ", text("the", bold=True), " bird"))),
    "a word moved is taken out and put in": (
        one(paragraph(text("one", bold=True), " two three")), [change("one two three", "two three one")],
        one("two three one")),
    "an old symbol between two changes stays": (
        one("a \uf0a3 b"), [change("a \uf0a3 b", "x \uf0a3 y")], one("x \uf0a3 y")),
    "text with a suggested look between two changes stays": (
        one(paragraph("a ", text("word", style_change=BOLD), " b")), [change("a word b", "x word y")],
        one(paragraph("x ", text("word", style_change=BOLD), " y"))),
    "a closing quote where an opening one was": (
        one("“a b"), [change('"a b', 'c" b')], one("c” b")),
    "German quotes nobody changed": (
        one("say „a“ or „b“ now"), [change('say "a" or "b" now', 'say "c" or "d" today')],
        one("say „c“ or „d“ today")),
    "the word that stays keeps its own look": (
        one(paragraph("For ", text("twelve", bold=True), " ", text("two", italic=True), " months")),
        [change("twelve two", "two")],
        one(paragraph("For ", text("two", italic=True), " months"))),
    "plain words after bold ones stay plain": (
        one(paragraph(text("Price: ", bold=True), "10 euro")), [change("10 euro", "20 euro")],
        one(paragraph(text("Price: ", bold=True), "20 euro"))),
    "without a word the first character's look": (
        one(paragraph("a ", text("-", bold=True), text("+", italic=True), " b")), [change("a -+ b", "a * b")],
        one(paragraph("a ", text("*", bold=True), " b"))),
    "all of the look, a link and a size too": (
        one(paragraph("see ", text("here", link={"url": "https://a.example/"}, underline=True,
                                   fontSize={"magnitude": 9, "unit": "PT"}))), [change("see here", "see there")],
        one(paragraph("see ", text("there", link={"url": "https://a.example/"}, underline=True,
                                   fontSize={"magnitude": 9, "unit": "PT"})))),
    "characters of two units and joined ones, before and inside": (
        one(paragraph(f"{SKIN} {FLAG} cafe\u0301 ", text(f"{SKIN} twelve {FLAG}", bold=True), " end"), "next"),
        [change(f"cafe\u0301 {SKIN} twelve {FLAG} end", f"cafe\u0301 {SKIN} zwölf {OTHER_FLAG} end")],
        one(paragraph(f"{SKIN} {FLAG} cafe\u0301 ", text(f"{SKIN} zwölf {OTHER_FLAG}", bold=True), " end"), "next")),
    "an emoji gets another skin, whole": (
        one(f"so {SKIN}!"), [change(f"so {SKIN}!", "so 👍!")], one("so 👍!")),
    "an accent makes another letter, whole": (
        one(paragraph("caf", text("e", bold=True), "!")), [change("cafe!", "cafe\u0301!")],
        one(paragraph("caf", text("e\u0301", bold=True), "!"))),
    "two whole paragraphs, the second before a table": (
        one("Keep", "First", "Second", table(["c"])), [change("First", ""), change("Second", "")],
        one("Keep", "", table(["c"]))),
    "whole paragraphs where a line end must stay": (
        one("a", "b", section_break(), "c", table(["d"], [cell("e", "f")]), "g", contents(paragraph("h")), "i"),
        [change(words, "") for words in "abcdefgi"],
        one("", section_break(), "", table([""], [cell("")]), "", contents(paragraph("h")), "")),
    "part of a paragraph goes, its line end stays": (
        one("a b", "c"), [change("a ", ""), change("b", "")], one("", "c")),
    "a heading that is in the table of contents too": (
        one(contents(paragraph("Scope")), paragraph("Scope", style="HEADING_1"), "Text"),
        [change("Scope", "Purpose")],
        one(contents(paragraph("Scope")), paragraph("Purpose", style="HEADING_1"), "Text")),
    "changes on both sides of a chip": (
        one(paragraph("Meet ", person("Jo"), text(" on Monday", bold=True))),
        [change("Meet ⟦person: Jo⟧ on Monday", "See ⟦person: Jo⟧ on Tuesday")],
        one(paragraph("See ", person("Jo"), text(" on Tuesday", bold=True)))),
    "marks of every kind stay": (
        one(paragraph("a", rich_link("Plan"), "b", date("1 May"), "c", footnote("kix.n", 1), "d", image("kix.i"), "e"),
            footnotes={"kix.n": [" note"]}),
        [change("a⟦link: Plan⟧b⟦date: 1 May⟧c⟦footnote 1⟧d⟦image kix.i⟧e",
                "v⟦link: Plan⟧w⟦date: 1 May⟧x⟦footnote 1⟧y⟦image kix.i⟧z")],
        one(paragraph("v", rich_link("Plan"), "w", date("1 May"), "x", footnote("kix.n", 1), "y", image("kix.i"), "z"),
            footnotes={"kix.n": [" note"]})),
    "a mark with a curly quote in its name": (
        one(paragraph(person("Li’s"), " plan")), [change("⟦person: Li's⟧ plan", "⟦person: Li's⟧ note")],
        one(paragraph(person("Li’s"), " note"))),
    "two marks that look the same": (
        one(paragraph("a ", person("Jo"), " b ", person("Jo"), " c")),
        [change("a ⟦person: Jo⟧ b ⟦person: Jo⟧ c", "a ⟦person: Jo⟧ and ⟦person: Jo⟧")],
        one(paragraph("a ", person("Jo"), " and ", person("Jo")))),
    "curly quotes and fixed spaces nobody changed": (
        one("He said “it’s\u00a0fine” at 10\u202f% now"),
        [change("said \"it's fine\" at 10 % now", "said \"it's fine\" at 10 % today")],
        one("He said “it’s\u00a0fine” at 10\u202f% today")),
    "straight quotes made curly": (
        one('say "x" now'), [change('"x"', "“x”")], one("say “x” now")),
    "curly quotes made straight": (
        one("say “x” now"), [change("“x”", '"x"')], one('say "x" now')),
    "curly quotes written straight stay curly": (
        one("“Hello” said Bob"), [change('"Hello" said Bob', '"Hi" said Rob')], one("“Hi” said Rob")),
    "a low quote is a curly one": (
        one("„Hello said Bob"), [change('"Hello said Bob', '"Hi" said Rob')], one("„Hi” said Rob")),
    "every quote put in: after a space, a bracket and a line break, and inside a word": (
        one("A “b” c"), [change('A "b" c', '"D" ("e") \'f\' it\'s\n"g"')], one("“D” (“e”) ‘f’ it’s", "“g”")),
    "a quote in a quote": (
        one("“a” b"), [change('"a" b', '"a" "\'Hi\'" c')], one("“a” “‘Hi’” c")),
    "an empty pair of quotes": (
        one("“a” b"), [change('"a" b', '"" \'\' "\'\'"')], one("“” ‘’ “‘’”")),
    "a quote that closes an opening one that stays": (
        one("„a“ “b” c"), [change('"a" "b" c', '"" "" c')], one("„“ “” c")),
    "a quote put in right after a low one": (
        one("„a b"), [change('"a b', '"" b')], one("„” b")),
    "a quote after an opening one that stays": (
        one("“a b”"), [change('"a b"', '"\'c\' b"')], one("“‘c’ b”")),
    "a quote after what stays": (
        one("‘a’ (b c"), [change("'a' (b c", "'a' ('d' c")], one("‘a’ (‘d’ c")),
    "a quote after a chip closes": (
        one(paragraph("“a” ", person("Jo"), "b")), [change('"a" ⟦person: Jo⟧b', '"a" ⟦person: Jo⟧" c')],
        one(paragraph("“a” ", person("Jo"), "” c"))),
    "curly quotes given curly, straight ones put in": (
        one("“Hello” said Bob"), [change("“Hello” said Bob", '“Hi" said Rob')], one('“Hi" said Rob')),
    "straight quotes in the document stay straight": (
        one('"Hello" said Bob'), [change('"Hello" said Bob', '"Hi" said \'Rob\'')], one('"Hi" said \'Rob\'')),
    "a kind of quote the document has straight stays so beside a curly one": (
        one('it’s 5" wide'), [change('it\'s 5" wide', 'it\'s 6" tall, isn\'t it')], one('it’s 6" tall, isn’t it')),
    "a kind given curly is as the agent writes it": (
        one("“a” it’s b"), [change("“a” it's b", "“c\" isn't d")], one("“c\" isn’t d")),
    "one that reads as asked already, beside one that does not": (
        one("“x” y", "z"), [change('"x"', "“x”"), change("z", "w")], one("“x” y", "w")),
    "three in one paragraph": (
        one(paragraph("one ", text("two", bold=True), " three four")),
        [change("four", "4"), change("one", "eleven"), change("two", "22222")],
        one(paragraph("eleven ", text("22222", bold=True), " three 4"))),
    "neighbours": (
        one("ab cd"), [change("ab", "ab."), change(" cd", "! cd")], one("ab.! cd")),
    "neighbours, the first one replaced": (
        one(paragraph("ab", text("-", bold=True), "cd")), [change("-cd", "+-cd"), change("ab", "x")],
        one(paragraph("x", text("+-", bold=True), "cd"))),
    "every place: body, cell, footer, footnote": (
        one("{{name}} and {{name}}", table(["x {{name}}"]), **FIVE), [change("{{name}}", "Jo 👍", all=True)],
        one("Jo 👍 and Jo 👍", table(["x Jo 👍"]), footers={"kix.foot": ["Jo 👍 foot"]},
            footnotes={"kix.note": [" see Jo 👍"]})),
    "an addition at the start": (
        one(paragraph("x", text("big dog", bold=True))), [change("big dog", "a big dog")],
        one(paragraph("x", text("a big dog", bold=True)))),
    "an addition in the middle": (
        one(paragraph(text("big ", bold=True), text("dog", italic=True))), [change("big dog", "big old dog")],
        one(paragraph(text("big old ", bold=True), text("dog", italic=True)))),
    "an addition at the end": (
        one(paragraph(text("big dog", bold=True), " x")), [change("big dog", "big dog, old")],
        one(paragraph(text("big dog, old", bold=True), " x"))),
    "an addition between two marks looks like the nearest text": (
        one(paragraph(text("far", italic=True), person("A"), person("B"), person("C"), text("near", bold=True))),
        [change("far⟦person: A⟧⟦person: B⟧⟦person: C⟧near", "far⟦person: A⟧⟦person: B⟧ and ⟦person: C⟧near")],
        one(paragraph(text("far", italic=True), person("A"), person("B"), text(" and ", bold=True), person("C"),
                      text("near", bold=True)))),
    "and like the one before when two are as near": (
        one(paragraph(text("one", italic=True), person("A"), person("B"), text("two", bold=True))),
        [change("one⟦person: A⟧⟦person: B⟧two", "one⟦person: A⟧ and ⟦person: B⟧two")],
        one(paragraph(text("one", italic=True), person("A"), text(" and ", italic=True), person("B"),
                      text("two", bold=True)))),
    "an addition beside an image alone": (
        one(paragraph(image("kix.i"))), [change("⟦image kix.i⟧", "⟦image kix.i⟧ The plan")],
        one(paragraph(image("kix.i"), " The plan"))),
    "an old symbol and a control character that stay": (
        one("\uf0a3 old \x07 end"), [change("\uf0a3 old \x07 end", "\uf0a3 new \x07 end")], one("\uf0a3 new \x07 end")),
    "after a link, the look of the passage's text after it": (
        one(paragraph("see ", text("here", **LINKED), text(" now", italic=True))), [change("here now", "here, now")],
        one(paragraph("see ", text("here", **LINKED), text(", now", italic=True)))),
    "after a link, its look without what makes it a link": (
        one(paragraph("see ", text("here", **LINKED), text(" now", italic=True))), [change("here", "here too")],
        one(paragraph("see ", text("here", **LINKED), text(" too", bold=True), text(" now", italic=True)))),
    "after a link that ends its paragraph": (
        one(paragraph("see ", text("here", **LINKED))), [change("see here", "see here.")],
        one(paragraph("see ", text("here", **LINKED), text(".", bold=True)))),
    "between two links": (
        one(paragraph(text("one.", **LINKED), text("two", **{**LINKED, "link": {"url": "https://b.example/"}}))),
        [change("one.two", "one. Or two")],
        one(paragraph(text("one.", **LINKED), text(" Or ", bold=True),
                      text("two", **{**LINKED, "link": {"url": "https://b.example/"}})))),
    "after a link, before a chip": (
        one(paragraph(text("here", **LINKED), person("Jo"))), [change("here⟦person: Jo⟧", "here: ⟦person: Jo⟧")],
        one(paragraph(text("here", **LINKED), text(": ", bold=True), person("Jo")))),
    "before a link": (
        one(paragraph("see ", text("here", **LINKED))), [change("here", "right here")],
        one(paragraph("see ", text("right ", bold=True), text("here", **LINKED)))),
    "between marks, the nearest text a link": (
        one(paragraph(text("here", **LINKED), person("A"), person("B"))),
        [change("here⟦person: A⟧⟦person: B⟧", "here⟦person: A⟧ and ⟦person: B⟧")],
        one(paragraph(text("here", **LINKED), person("A"), text(" and ", bold=True), person("B")))),
    "inside a link": (
        one(paragraph("see ", text("the plan here", **LINKED))),
        [change("the", "the new"), change("plan here", "plan right here")],
        one(paragraph("see ", text("the new plan right here", **LINKED)))),
    "inside a link, from its second half": (
        one(paragraph("see ", text("the plan", **LINKED))), [change("plan", "new plan")],
        one(paragraph("see ", text("the new plan", **LINKED)))),
    "a soft line break": (
        one("ABC\x0bD"), [change(f"ABC{BREAK}D", f"XYZ{BREAK}E")], one("XYZ\x0bE")),
    "a soft line break left out, another added": (
        one("a\x0bb c"), [change(f"a{BREAK}b c", f"a b{BREAK}c")], one("a b\x0bc")),
    "a line break in a list": (
        one(paragraph(text("one", bold=True), list_id="kix.list", level=1), paragraph("two", list_id="kix.list"),
            lists=LISTS),
        [change("one", "one\nand a half")],
        one(paragraph(text("one", bold=True), list_id="kix.list", level=1),
            paragraph(text("and a half", bold=True), list_id="kix.list", level=1),
            paragraph("two", list_id="kix.list"), lists=LISTS)),
    "England's flag is not the black one": (
        one(f"{ENGLAND} and {BLACK_FLAG}."), [change(BLACK_FLAG, "X")], one(f"{ENGLAND} and X.")),
    "England's flag, whole": (
        one(f"a {ENGLAND}."), [change(f"a {ENGLAND}.", f"a {BLACK_FLAG}.")], one(f"a {BLACK_FLAG}.")),
    "beside a suggestion": (
        one(paragraph("old ", text("new", inserted="s.1"), " end")),
        [change("old ⟦suggested insertion⟧new⟦end of suggestion⟧ end",
                "older ⟦suggested insertion⟧new⟦end of suggestion⟧ ending")],
        one(paragraph("older ", text("new", inserted="s.1"), " ending"))),
}


@pytest.mark.parametrize("name", CASES)
def test_after_the_plan_the_document_reads_and_looks_as_written_here(name):
    before, replacements, after = CASES[name]
    plan = checked_plan(before, *replacements)
    assert shape(applied(before, plan.requests)) == shape(after)


def beside(answer):
    """The images beside each paragraph."""
    return [each["paragraph"].get("positionedObjectIds")
            for each in answer["content"]["tabs"][0]["documentTab"]["body"]["content"] if "paragraph" in each]


def test_a_paragraph_with_an_image_beside_it_is_emptied_and_not_removed():
    before = one("a", paragraph("b", positioned=("kix.p",)), "c", paragraph("d", positioned=("kix.q",)))
    plan = checked_plan(before, change("a", ""), change("b", ""), change("d", ""))
    after = applied(before, plan.requests)
    assert [each.text for each in dm.read(after).paragraphs] == ["", "c", ""]
    assert beside(after) == [["kix.p"], None, ["kix.q"]]
    stays = {"text": "(paragraph emptied; the image beside it stays)"}
    assert plan.result == {"places_changed": 3, "changed": [{"text": "(paragraph removed)"}, stays, stays]}


def test_a_part_of_a_paragraph_with_an_image_beside_it_is_reported_as_it_reads():
    before = one(paragraph("a b", positioned=("kix.p",)), "c")
    assert checked_plan(before, change("a ", "")).result["changed"] == [{"text": "b"}]
    assert checked_plan(before, change("a b", "x")).result["changed"] == [{"text": "x"}]


def test_a_line_break_in_new_text_is_part_of_the_look():
    """The line end that new text makes has the look of the text."""
    before = one(paragraph(text("one", bold=True), " x"))
    after = applied(before, checked_plan(before, change("one", "two\nthree")).requests)
    first = after["content"]["tabs"][0]["documentTab"]["body"]["content"][1]["paragraph"]["elements"]
    assert [(each["textRun"]["content"], each["textRun"]["textStyle"]) for each in first] == [("two\n", BOLD)]


def test_the_requests_of_one_edit():
    plan = checked_plan(one(paragraph("A ", text("👍 bold", bold=True), " word")), change("bold", "strong 👍"))
    assert plan.requests == [
        {"insertText": {"location": {"index": 6, "tabId": "t.0"}, "text": "strong 👍"}},
        {"deleteContentRange": {"range": {"startIndex": 15, "endIndex": 19, "tabId": "t.0"}}},
        {"updateTextStyle": {"range": {"startIndex": 6, "endIndex": 15, "tabId": "t.0"}, "textStyle": BOLD,
                             "fields": TS}}]


def test_changes_of_one_look_with_spaces_between_are_one_edit():
    plan = checked_plan(one("one two\u00a0three, four"), change("one two three, four", "1 2 3, 4"))
    assert [request["insertText"]["text"] for request in plan.requests if "insertText" in request] == [
        "4", "1 2 3"]
    assert len(plan.requests) == 6


def test_in_a_long_paragraph_of_common_words_two_words_are_two_edits():
    words = " the of and the or" * 60
    plan = checked_plan(one(f"start{words} end"), change(f"start{words} end", f"begin{words} stop"))
    assert [request["insertText"]["text"] for request in plan.requests if "insertText" in request] == ["stop", "begin"]


def test_a_footers_requests_name_it_and_a_pure_deletion_is_one_request():
    plan = checked_plan(one("x", footers={"kix.foot": ["old words"]}), change("old words", "words"))
    assert plan.requests == [{"deleteContentRange": {
        "range": {"startIndex": 0, "endIndex": 4, "segmentId": "kix.foot", "tabId": "t.0"}}}]


def test_a_tab_is_named_and_the_others_are_left():
    before = made(tab("t.0", "One", "same here"), tab("t.1", "Two", "same here", children=[tab("t.2", "In", "same")]))
    plan = checked_plan(before, change("same", "other"), tab="t.1")
    after = dm.read(applied(before, plan.requests))
    assert [each.text for each in after.paragraphs] == ["same here", "other here", "same"]
    assert plan.result == {"places_changed": 1, "changed": [{"tab": "Two", "text": "other here"}]}


NO_TAB = 'The document has no tab "t.9". Its tabs: "One" (t.0), "Two" (t.1).'


def test_a_tab_the_document_does_not_have_is_refused_with_the_tabs_there_are():
    before = made(tab("t.0", "One", "same here"), tab("t.1", "Two", "x"))
    with pytest.raises(de.DocRefused) as refused:
        de.find(dm.read(before), "same", tab="t.9")
    assert str(refused.value) == NO_TAB
    assert refusal(before, change("same", "other"), tab="t.9") == f"Replacement 1: {NO_TAB} Nothing was changed."


# --- what is found ---

def spans(doc, words, **kwargs):
    return [(match.first, match.last) for match in de.find(doc, words, **kwargs)]


def test_a_passage_is_found_between_whole_characters_only():
    doc = dm.read(one(f"x {SKIN} cafe\u0301 {FLAG} \U0001F3F3\ufe0f\u200d\U0001F308 {ENGLAND}"))
    for part in ("👍", "🏽", "cafe", "e", "\u0301", "🇳", "🇱", "\U0001F3F3", "\U0001F308", BLACK_FLAG):
        with pytest.raises(de.DocRefused, match="is not in the document"):
            de.find(doc, part)
    assert spans(doc, SKIN) == [(2, 4)]
    assert spans(doc, "cafe\u0301") == [(5, 10)]
    assert spans(doc, FLAG) == [(11, 13)]


def test_a_joiner_takes_what_follows_but_not_a_space():
    doc = dm.read(one("ab\u200dc d\u200d e"))
    with pytest.raises(de.DocRefused):
        de.find(doc, "ab")
    assert spans(doc, "d\u200d") == [(5, 7)]


def test_flags_are_pairs_of_letters_counted_from_the_first():
    doc = dm.read(one("🇳🇱🇩🇪"))
    with pytest.raises(de.DocRefused):
        de.find(doc, "🇱🇩")
    assert spans(doc, "🇩🇪") == [(2, 4)]


def test_every_start_is_counted_overlapping_ones_too():
    before = one("111")
    assert refusal(before, change("11", "2")).startswith('Replacement 1: "11" occurs 2 times:')
    assert "its places overlap; give more of the words around it" in refusal(before, change("11", "2", all=True))
    assert spans(dm.read(one("1111")), "1", every=True) == [(0, 1), (1, 2), (2, 3), (3, 4)]


def test_curly_and_straight_quotes_and_every_space_count_as_the_same():
    document, plain = "„a“ “b” ‘c’ d\u00a0e\u202ff", "\"a\" \"b\" 'c' d e f"
    assert spans(dm.read(one(document)), plain) == [(0, len(plain))]
    assert spans(dm.read(one(plain)), document) == [(0, len(plain))]


def test_text_inside_a_mark_is_no_passage():
    doc = dm.read(one(paragraph("a ", person("Jo"), "\x0bb")))
    for part, mark in (("Jo", "⟦person: Jo⟧"), ("person", "⟦person: Jo⟧"), ("⟦person", "⟦person: Jo⟧"),
                       ("Jo⟧", "⟦person: Jo⟧"), ("a ⟦person: J", "⟦person: Jo⟧"), ("line break", BREAK)):
        with pytest.raises(de.DocRefused) as refused:
            de.find(doc, part)
        assert str(refused.value).startswith(f'"{part}" cuts through {mark}. '), part
    assert spans(doc, f"⟦person: Jo⟧{BREAK}") == [(2, 4)]


def test_a_text_is_counted_where_it_is_the_documents_own():
    """One place in a chip and one in the text are two, though only one of them can be meant."""
    before = one(paragraph("On ", date("Dec 15, 2026")), "Due Dec 15, 2026 today", paragraph("x ", person("Jo")))
    places = ('"Dec 15, 2026" occurs 2 times:\n- "On ⟦date: Dec 15, 2026⟧"\n- "Due Dec 15, 2026 today"\n'
              "Give more of the words around it")
    with pytest.raises(de.DocRefused) as refused:
        de.plan_paragraphs(dm.read(before), new(("a", "body")), after_text="Dec 15, 2026")
    assert str(refused.value).startswith(places)
    assert places in refusal(before, change("Dec 15, 2026", "Dec 16, 2026"))
    addition(before, new(("a", "body")), after_text="⟦person: Jo⟧")


@pytest.mark.parametrize("mark, own", [
    (date("1 May"), "1 May"), (person("Jo"), "Jo"), (person("Jo"), "o"), (rich_link("The plan"), "The plan")])
def test_the_documents_own_text_in_a_mark_counts(mark, own):
    assert f'"{own}" occurs 2 times' in refusal(one(paragraph("- ", mark), f"({own})"), change(own, "new"))


@pytest.mark.parametrize("mark, ours", [
    ("a\x0bb", "line"), ("a\x0bb", "break"), (image("kix.i"), "image"), (image("kix.i"), "kix.i"),
    (image("kix.i"), "i"), (footnote("kix.n", 1), "footnote"), (footnote("kix.n", 1), "1"), (PAGE_BREAK, "page"),
    (date("1 May"), "date"), (person("Jo"), "person"),
    (person("Jo"), "person: J"), (rich_link("The plan"), "link"), (text("new", inserted="s.1"), "suggested"),
    (text("\ue907"), "object")])
def test_our_own_words_in_a_mark_are_not_the_documents(mark, ours):
    before = one(paragraph("- ", mark), f"({ours})")
    plan = checked_plan(before, change(ours, "word"))
    assert plan.result == {"places_changed": 1, "changed": [{"text": "(word)"}]}
    assert checked_plan(before, change(ours, "word", all=True)) == plan


def test_with_all_the_places_inside_marks_are_counted():
    before = one(paragraph("On ", date("1 May")), "Due 1 May", paragraph(person("1 May"), " and ", date("1 May")),
                 paragraph("x ", person("Jo")), paragraph("Jo and ", text("a", bold=True), "b"), "tail")
    assert checked_plan(before, change("1 May", "2 May", all=True)).result == {
        "places_changed": 1, "changed": [{"text": "Due 2 May"}],
        "note": '"1 May": 3 more are inside ⟦date: 1 May⟧, ⟦person: 1 May⟧, left as they are.'}
    both = checked_plan(before, change("Jo", "Al", all=True), change("ab", "c", all=True), change("tail", "end"))
    assert both.result["note"] == (
        f'"Jo": 1 more is inside ⟦person: Jo⟧, left as it is. {de.MIXED} In: "Al and c".')
    twice = checked_plan(one(paragraph(person("Jo Jo"), " Jo")), change("Jo", "Al", all=True)).result
    assert twice["note"] == '"Jo": 2 more are inside ⟦person: Jo Jo⟧, left as they are.'
    marks_alone = one(paragraph(person("Jo"), person("Jo")))
    assert "cuts through ⟦person: Jo⟧" in refusal(marks_alone, change("Jo", "Al", all=True))


def test_the_mark_to_quote_is_the_one_with_the_documents_own_text():
    assert '"Jo" cuts through ⟦person: Jo⟧. ' in refusal(
        one(paragraph(image("kix.Jo"), person("Jo"))), change("Jo", "Al"))


def test_the_marks_named_stop_at_the_limit():
    before = one("Jo", *(paragraph(person(f"Jo {number}")) for number in range(de.PLACES + 2)))
    note = checked_plan(before, change("Jo", "Al", all=True)).result["note"]
    assert note.startswith('"Jo": 12 more are inside ⟦person: Jo 0⟧, ')
    assert note.endswith("⟦person: Jo 9⟧, and 2 more, left as they are.")


def test_a_place_inside_a_mark_is_shown_with_the_whole_mark():
    before = one(paragraph(person("Jo"), " " + "z" * 200), "Jo")
    assert '- "⟦person: Jo⟧ ' + "z" * (de.AROUND - 1) + '…"' in refusal(before, change("Jo", "Al"))


OWN_SIGN = ("This passage has the sign ⟦ in its own text, which read_doc uses for things that are not text."
            " Change it with update_doc.")


@pytest.mark.parametrize("real, shown", [("ABC\x0bD", f"ABC{BREAK}D"), (person("Jo"), "⟦person: Jo⟧")])
def test_what_looks_the_same_in_the_listing_counts_as_the_same(real, shown):
    """Text that only looks like a mark is found as the mark is; alone it is refused, and the mark alone is not."""
    both = one(paragraph(real), shown)
    assert f'"{shown}" occurs 2 times:' in refusal(both, change(shown, shown + "!"))
    assert OWN_SIGN in refusal(both, change(shown, shown + "!", all=True))
    assert refusal(one(shown), change(shown, shown + "!")) == f"Replacement 1: {OWN_SIGN} Nothing was changed."
    checked_plan(one(paragraph(real)), change(shown, shown + "!"))


# --- refusals ---

def marks_say(marks):
    return ("Replacement 1: The marks in ⟦ ⟧ stand for things that are not text. new_text must hold the same ones in"
            f" the same order: {marks}. Nothing was changed.")


SETTLE_FIRST = (" Settle it with settle_doc_suggestions (read_doc with threads gives its ID) only if it is due to be"
                " settled: a suggestion left for somebody to see is not accepted to get past this. Otherwise reject"
                " your own and suggest the whole change again in one call, or leave it and say so")
SUGGESTED = "it is in a suggestion somebody still has to accept or reject." + SETTLE_FIRST
CHIPS = paragraph("a ", person("Jo"), " b ", image("kix.i"), " c")
CHIPS_SHOWN = "a ⟦person: Jo⟧ b ⟦image kix.i⟧ c"
LONG = "word " * 40

A_MARK = ("Quote the mark whole, with ⟦ and ⟧. What it stands for is not text: change that with update_doc."
          " Nothing was changed.")
REFUSALS = {
    "no replacements": (["x"], [], "Give 1 to 50 replacements. Nothing was changed."),
    "too many": (["x"], [change("x", "y")] * 51, "Give 1 to 50 replacements. Nothing was changed."),
    "no old text": (["x"], [change("", "y")], "Replacement 1: old_text is empty. Nothing was changed."),
    "a line break in old text": (
        ["x", "y"], [change("x\ny", "z")],
        "Replacement 1: old_text must be within one paragraph. Nothing was changed."),
    "not found, the second one": (
        ["x"], [change("x", "y"), change("**x**", "y")],
        'Replacement 2: "**x**" is not in the document as read_doc lists it. Text copied from read_file_content can'
        " carry Markdown signs. Nothing was changed."),
    "not found, quoted short": (
        ["x"], [change(LONG, "y")],
        f'Replacement 1: "{LONG[:79]}…" is not in the document as read_doc lists it. Text copied from'
        " read_file_content can carry Markdown signs. Nothing was changed."),
    "the same": (["x y"], [change("x", "x")], "Replacement 1: old_text and new_text: they are the same."
                                              " Nothing was changed."),
    "the document has it already": (
        ["“x” y"], [change('"x"', "“x”")],
        "Replacement 1: old_text and new_text: they are the same. Nothing was changed."),
    "the same, beside a good one": (
        ["x y"], [change("y", "z"), change("x", "x")],
        "Replacement 2: old_text and new_text: they are the same. Nothing was changed."),
    "the document has both already": (
        ["“x” y", "‘z’"], [change('"x"', "“x”"), change("'z'", "‘z’")],
        "Replacement 1: old_text and new_text: they are the same. Nothing was changed."),
    "two that overlap": (
        ["one two three"], [change("one two", "1 2"), change("two three", "2 3")],
        'Replacement 2: "two three" overlaps with replacement 1. Nothing was changed.'),
    "the same place twice": (
        ["one two"], [change("one", "1"), change("one", "2")],
        'Replacement 2: "one" overlaps with replacement 1. Nothing was changed.'),
    "a private-use character": (
        ["x"], [change("x", "y\uf0a3")],
        "Replacement 1: new_text: Google leaves out this character without a word: U+F0A3. Use an ordinary one."
        " Nothing was changed."),
    "text of a mark alone": (
        [paragraph("by ", date("1 May"), " latest")], [change("1 May", "2 May")],
        'Replacement 1: "1 May" cuts through ⟦date: 1 May⟧. ' + A_MARK),
    "text that ends in a mark": (
        [paragraph("by ", date("1 May"), " latest")], [change("by ⟦date", "until ⟦date")],
        'Replacement 1: "by ⟦date" cuts through ⟦date: 1 May⟧. ' + A_MARK),
    "a mark left out": ([CHIPS], [change(CHIPS_SHOWN, "a b ⟦image kix.i⟧ c")],
                        marks_say("⟦person: Jo⟧, ⟦image kix.i⟧")),
    "all marks left out": ([CHIPS], [change(CHIPS_SHOWN, "")], marks_say("⟦person: Jo⟧, ⟦image kix.i⟧")),
    "marks in another order": ([CHIPS], [change(CHIPS_SHOWN, "a ⟦image kix.i⟧ b ⟦person: Jo⟧ c")],
                               marks_say("⟦person: Jo⟧, ⟦image kix.i⟧")),
    "a mark twice": ([CHIPS], [change(CHIPS_SHOWN, "a ⟦person: Jo⟧⟦person: Jo⟧ b ⟦image kix.i⟧ c")],
                     marks_say("⟦person: Jo⟧, ⟦image kix.i⟧")),
    "a mark that was not there": (["x"], [change("x", "x ⟦person: Jo⟧")], marks_say("none")),
    "a change in suggested text": (
        [paragraph("a ", text("new", inserted="s.1"), " b")], [change("new", "newer")],
        f'Replacement 1: "new": {SUGGESTED}. Nothing was changed.'),
    "an addition in text suggested for deletion": (
        [paragraph("a ", text("old text", deleted="s.1"), " b")], [change("old", "old,")],
        f'Replacement 1: "old": {SUGGESTED}. Nothing was changed.'),
    "a change of text with a suggested look": (
        [paragraph("a ", text("word", style_change=BOLD), " b")], [change("a word", "a term")],
        f'Replacement 1: "a word": {SUGGESTED}. Nothing was changed.'),
    "a whole paragraph whose line end is in a suggestion": (
        [paragraph("a", text("\n", style_change=BOLD)), "b"], [change("a", "")],
        f'Replacement 1: "a": {SUGGESTED}. Nothing was changed.'),
}


@pytest.mark.parametrize("name", REFUSALS)
def test_a_refusal_says_which_and_why_and_gives_no_plan(name):
    body, replacements, words = REFUSALS[name]
    assert refusal(one(*body), *replacements) == words


INS, DEL, END = dm.INSERTED, dm.DELETED, dm.END_OF_SUGGESTION
TWO = [text("twelve", deleted="s.1"), text("six", inserted="s.1")]      # the old and the new words of one replacement


@pytest.mark.parametrize("parts_, old, new", [
    (["a ", text("new", inserted="s.1"), " b"], f"{INS}new", f"{INS}x new"),
    (["a ", text("new", inserted="s.1"), " b"], f"new{END}", f"new x{END}"),
    (["a ", text("new\n", inserted="s.1")], f"new{END}", f"new{END} x"),
    (["a", text("\n", inserted="s.1")], f"a{INS}{END}", f"a{INS}x{END}"),
    ([text("big dog", style_change=BOLD)], "big dog", "big old dog"),
    # suggested content right on both sides: one suggestion goes on across runs of other looks, and from the old
    # words of a replacement to its new ones
    ([text("First", inserted="s.1"), text("Second", inserted="s.1", bold=True)], f"{END}{INS}", f"{END} mine {INS}"),
    (TWO, f"{DEL}twelve{END}{INS}six{END}", f"{DEL}twelve{END}, {INS}six{END}"),
    ([text("a ", bold=True), *TWO], f"a {DEL}twelve{END}{INS}six{END}", f"a {DEL}twelve{END}, {INS}six{END}"),
    ([TWO[1], text("b", style_change=BOLD)], f"{INS}six{END}b", f"{INS}six{END}, b"),
    ([text("b", style_change=BOLD), TWO[1]], f"b{INS}six{END}", f"b, {INS}six{END}"),
])
def test_an_addition_within_a_suggestion_is_refused(parts_, old, new):
    assert refusal(one(paragraph(*parts_), "next"), change(old, new)) == (
        f"Replacement 1: {de._quoted(old)}: {SUGGESTED}. Nothing was changed.")


def test_an_addition_at_the_start_of_a_paragraph_inside_a_suggestion_of_several_is_refused():
    """The line end before it is in the suggestion too."""
    before = one(paragraph(text("First\n", inserted="s.1")), paragraph(text("Second", inserted="s.1")))
    assert refusal(before, change(f"{INS}Second", f"Mine {INS}Second")) == (
        f'Replacement 1: "{INS}Second": {SUGGESTED}. Nothing was changed.')
    plan = checked_plan(one("First", paragraph(text("Second", inserted="s.1"))), change(f"{INS}Second",
                                                                                      f"Mine {INS}Second"))
    assert plan.requests[0]["insertText"]["location"]["index"] == 7


@pytest.mark.parametrize("parts_, old, new, left", [
    # between a suggestion and a chip: the look of the nearest text that is in none, or no look at all
    ([text("a ", bold=True), TWO[1], person("Jo")], f"a {INS}six{END}⟦person: Jo⟧",
     f"a {INS}six{END}, ⟦person: Jo⟧", [text("a ", bold=True), TWO[1], text(", ", bold=True), person("Jo")]),
    ([TWO[1], person("Jo")], f"{INS}six{END}⟦person: Jo⟧", f"{INS}six{END}, ⟦person: Jo⟧",
     [TWO[1], ", ", person("Jo")]),
    # beside one
    ([text("a", style_change=BOLD), " b"], "a b", "a, b", [text("a", style_change=BOLD), ", b"]),
    (["a ", text("b", style_change=BOLD)], "a b", "a new b", ["a new ", text("b", style_change=BOLD)]),
    ([TWO[1], "b"], f"{INS}six{END}b", f"{INS}six{END}, b", [TWO[1], ", b"]),
    (["b", TWO[1]], f"b{INS}six{END}", f"b, {INS}six{END}", ["b, ", TWO[1]]),
])
def test_an_addition_beside_a_suggestion_is_made(parts_, old, new, left):
    before = one(paragraph(*parts_), "next")
    after = applied(before, checked_plan(before, change(old, new)).requests)
    assert shape(after) == shape(one(paragraph(*left), "next"))


TOUCHES = (" right beside one somebody still has to accept or reject. Beside a pending insertion or deletion Google"
           " makes one suggestion of the two; a pending look stays a suggestion of its own, but new words right after"
           " it can take it on." + SETTLE_FIRST)
BESIDE = "as a suggestion it would stand" + TOUCHES
# Measured on 2026-12-25 (issue #35): a suggested insertion or deletion that touches a pending one, on either side
# and across a line end, gets that one's ID.
TOUCHING = [
    # a pure insertion at the left and at the right edge of an insertion, and of a deletion
    (["2027", text(" by bank transfer", inserted="s.1"), "."], "2027", "2027 at the latest"),
    ([TWO[1], "b"], f"{INS}six{END}b", f"{INS}six{END}, b"),
    (["b", TWO[0]], f"b{DEL}twelve{END}", f"b, {DEL}twelve{END}"),
    ([TWO[0], "b"], f"{DEL}twelve{END}b", f"{DEL}twelve{END}, b"),
    # the word right before and right after one, replaced or deleted
    (["total amount", text(" net", inserted="s.1"), " due"], "amount", "sum"),
    (["total ", text("net ", inserted="s.1"), "amount due"], "amount", "sum"),
    (["total amount", text(" net", inserted="s.1"), " due"], " amount", ""),
    (["total", text(" net", deleted="s.1"), " amount due"], " amount", ""),
    # beside a suggested look, which new words right after it would take on
    ([text("a", style_change=BOLD), " b"], "a b", "a, b"),
    (["a ", text("b", style_change=BOLD)], "a b", "a new b"),
]


@pytest.mark.parametrize("parts_, old, new", TOUCHING)
def test_a_suggestion_that_touches_a_pending_one_is_refused(parts_, old, new):
    assert refusal(one(paragraph(*parts_), "next"), change(old, new), suggest=True) == (
        f"Replacement 1: {de._quoted(old)}: {BESIDE}. Nothing was changed.")


@pytest.mark.parametrize("parts_, old, new", TOUCHING)
def test_the_same_change_made_directly_is_planned(parts_, old, new):
    """Ordinary text put beside a suggestion stays ordinary."""
    assert checked_plan(one(paragraph(*parts_), "next"), change(old, new)).requests


@pytest.mark.parametrize("body, old, new", [
    # the line end after the place is in a suggestion, and the one before it
    ([paragraph("carrier.", text("\n", inserted="s.1")), paragraph(text("new", inserted="s.1"))], "carrier.",
     "carrier. More"),
    ([paragraph(text("new\n", inserted="s.1")), "carrier."], "carrier.", "Now carrier."),
    # a whole paragraph goes with its line end, which stands right before the next paragraph's first words
    (["Whole line.", paragraph(text("New", inserted="s.1"), " words.")], "Whole line.", ""),
])
def test_a_suggestion_that_touches_a_pending_one_across_a_line_end_is_refused(body, old, new):
    assert refusal(one(*body, "next"), change(old, new), suggest=True) == (
        f"Replacement 1: {de._quoted(old)}: {BESIDE}. Nothing was changed.")
    assert checked_plan(one(*body, "next"), change(old, new)).requests


@pytest.mark.parametrize("old, new", [("a", "the"), ("b", "c"), ("a new", "a, new"), ("new b", "new b, c")])
def test_a_suggestion_one_ordinary_character_from_a_pending_one_is_planned(old, new):
    """Measured: with one ordinary character between them the two keep their own IDs."""
    parts_ = ["a ", text("new", inserted="s.1"), " b"]
    old, new = (words.replace("new", f"{INS}new{dm.END_OF_SUGGESTION}") for words in (old, new))
    before = one(paragraph(*parts_), "next")
    assert checked_plan(before, change(old, new), suggest=True).requests == checked_plan(
        before, change(old, new)).requests


def test_several_places_are_each_listed_with_what_is_around_them():
    before = made(
        tab("t.0", "Main", "x" * 50 + " a term b " + "y" * 50, table(["-", cell("term")]),
            headers={"kix.h": ["the term"]}, footnotes={"kix.n": ["a term"]}),
        tab("t.1", "Annex", paragraph("at ", person("Jo"), " term")))
    assert refusal(before, change("term", "period")) == (
        'Replacement 1: "term" occurs 5 times:\n'
        '- tab "Main": "…' + "x" * 37 + " a term b " + "y" * 37 + '…"\n'
        '- tab "Main", table cell in row 0, column 1: "term"\n'
        '- tab "Main", header: "the term"\n'
        '- tab "Main", footnote: "a term"\n'
        '- tab "Annex": "at ⟦person: Jo⟧ term"\n'
        "Give more of the words around it, or all: true to change every one; where there are no more words, use"
        " update_doc with the position read_doc gives. Nothing was changed.")
    numbered = made(tab("t.0", "Main", paragraph("term", footnote("kix.n", 1)), "term",
                        footnotes={"kix.n": ["a term"]}))
    assert '\n- footnote: "a term"\n' in refusal(numbered, change("term", "period"))


def test_without_every_the_advice_is_to_give_more_words():
    with pytest.raises(de.DocRefused) as refused:
        de.find(dm.read(one("a term", "term")), "term")
    assert str(refused.value) == ('"term" occurs 2 times:\n- "a term"\n- "term"\n'
                                  "Give more of the words around it; where there are no more words, use update_doc"
                                  " with the position read_doc gives.")


def test_at_most_ten_places_are_listed():
    words = refusal(one(*["term"] * 12), change("term", "period"))
    assert words.count('\n- "term"') == 10
    assert "occurs 12 times:" in words and "\n- and 2 more\n" in words


@pytest.mark.parametrize("character", ["\x00", "\x07", "\x08", "\x0c", "\r", "\x1f", "\x7f", "\x85", "\x9f", "\ue000",
                                       "\uf0a3", "\uf8ff", "\U000F0000", "\U0010FFFD"])
def test_a_character_google_drops_is_refused_by_its_number(character):
    with pytest.raises(de.DocRefused) as refused:
        de.check_text(f"a{character}b", "Request 2")
    assert str(refused.value) == ("Request 2: Google leaves out this character without a word:"
                                  f" U+{ord(character):04X}. Use an ordinary one.")


def test_characters_google_keeps_are_let_through():
    de.check_text(f"tab\t line\n soft\x0b {SKIN} {FLAG} {ENGLAND} é \u00a0 \u200d \u00ad", "new_text")


# --- what the result says ---

def test_the_result_counts_the_places_and_gives_each_changed_paragraph_once():
    before = one("one two one", "nothing", "away", "soft\x0bone", footers={"kix.f": ["one"]})
    plan = checked_plan(before, change("away", ""), change("one", f"1{BREAK}2", all=True))
    assert plan.result == {"places_changed": 5, "changed": [
        {"text": f"1{BREAK}2 two 1{BREAK}2"}, {"text": "(paragraph removed)"}, {"text": f"soft{BREAK}1{BREAK}2"},
        {"text": f"1{BREAK}2"}]}


def test_words_that_stay_are_not_words_of_another_look():
    before = one(paragraph("A ", text("bold", bold=True), " word"))
    assert "note" not in checked_plan(before, change("A bold word", "One bold term")).result


@pytest.mark.parametrize("words", [["one t", text("wo", italic=True)], ["t", text("wo", italic=True), " one"]])
def test_words_of_more_than_one_look_are_said_when_another_change_is_beside_them(words):
    old_text = "one two" if words[0] == "one t" else "two one"
    before = one(paragraph(*words))
    assert checked_plan(before, change(old_text, "1 2")).result["note"].startswith(de.MIXED)


def linked(words, **link):
    return text(words, underline=True, link=link)


def test_a_link_whose_words_changed_is_said_as_it_reads_with_its_address():
    before = one(paragraph("See ", reference("Section 1"), " and ", reference("Section 2"), "."))
    plan = checked_plan(before, change("Section 1", "Section 78"))
    assert plan.result == {"places_changed": 1, "changed": [{"text": "See Section 78 and Section 2."}],
                           "note": '"Section 78" now links to https://a.example/1'}
    both = checked_plan(before, change("Section 2", "Section 9"), change("Section 1", "Clause 7"))
    assert both.result["note"] == ('"Clause 7" now links to https://a.example/1; "Section 9" now links to'
                                   " https://a.example/2")
    put_in = checked_plan(before, change("Section 1", "Section number 1"), change("Section 2", "2"))
    assert put_in.result["note"] == ('"Section number 1" now links to https://a.example/1; "2" now links to'
                                     " https://a.example/2")


def test_a_link_made_of_the_parts_of_two_is_said_part_by_part():
    """No word in it is new, so it can be seen in the outcome alone."""
    before = one(paragraph("See ", reference("clause 4.1"), " and ", reference("clause 4.2"), " or ",
                           reference("clause 4.3"), " and in ", reference("clause 4.4"), "."))
    plan = checked_plan(before, change("See clause 4.1 and clause 4.2 or clause 4.3 and in clause 4.4.",
                                       "See clause 4.4."))
    after = dm.read(applied(before, plan.requests)).paragraphs[0]
    pieces = [(words, look["link"]["url"]) for words, look in runs(after.units) if "link" in look]
    assert pieces == [("clause 4.", "https://a.example/4.1"), ("4.", "https://a.example/4.2")]
    assert plan.result["note"] == "; ".join(f'"{words}" now links to {address}' for words, address in pieces)


def test_a_changed_link_is_said_when_another_reads_the_same():
    before = one(paragraph(linked("foo", url="https://a.example/"), " and ", linked("bar", url="https://a.example/")))
    assert checked_plan(before, change("bar", "foo")).result["note"] == '"foo" now links to https://a.example/'
    plan = checked_plan(RECORDED["360"], change("Section 2", "Section 1"))
    assert plan.result["note"].startswith('"Section 1" now links to the bookmark id.')


def test_the_lines_that_new_text_makes_of_a_link_are_two_links():
    before = one(paragraph(linked("the plan", url="https://a.example/"), " x"))
    assert checked_plan(before, change("the plan", f"a\nb{BREAK}c")).result["note"] == (
        f'"a" now links to https://a.example/; "b{BREAK}c" now links to https://a.example/')


@pytest.mark.parametrize("old_text, new_text", [
    ("See Section 1", "Read Section 1"), ("Section 1 or", "Section 1 and"), ("Section 1 or Section 2", "Section 2"),
    ("Section 1 or", "Section 1 b or"), ("Section 1", ""), ("See", "Section 5"),
    ("See Section 1 or Section 2.", "")])
def test_links_that_read_as_before_or_are_gone_whole_are_not_said(old_text, new_text):
    before = one(paragraph("See ", reference("Section 1"), " or ", reference("Section 2"), "."))
    assert "note" not in checked_plan(before, change(old_text, new_text)).result


def test_a_link_within_the_document_is_named_by_what_it_leads_to():
    def leads(**link):
        before = made(tab("t.0", "Tab 1", paragraph(linked("here", **link))),
                      tab("t.1", "Annex", paragraph("Fees", style="HEADING_1", headingId="h.1")),
                      tab("t.2", "Copy", paragraph("Costs", style="HEADING_1", headingId="h.1")))
        return checked_plan(before, change("here", "there")).result["note"]

    said = '"there" now links to '
    assert leads(heading={"id": "h.1", "tabId": "t.1"}) == said + 'the heading "Fees"'
    assert leads(heading={"id": "h.1", "tabId": "t.2"}) == said + 'the heading "Costs"'
    assert leads(heading={"id": "h.gone", "tabId": "t.1"}) == said + "the heading h.gone"
    assert leads(bookmark={"id": "kix.b", "tabId": "t.1"}) == said + "the bookmark kix.b"
    assert leads(tabId="t.1") == said + 'the tab "Annex"'


def test_changed_links_are_said_once_each_and_the_first_few():
    again = one(*[paragraph(linked("old", url="https://a.example/"))] * 3)
    assert checked_plan(again, change("old", "new", all=True)).result["note"] == (
        '"new" now links to https://a.example/')
    many = one(*(paragraph(linked("old", url=f"https://a.example/{at}")) for at in range(12)))
    note = checked_plan(many, change("old", "new", all=True)).result["note"]
    assert note.endswith('; "new" now links to https://a.example/9; and 2 more') and note.count("https://") == 10


def test_a_link_is_said_after_the_words_of_more_than_one_look():
    before = one(paragraph(linked("one", url="https://a.example/"), " two"))
    assert checked_plan(before, change("one two", "three")).result["note"] == (
        f'{de.MIXED} In: "three". "three" now links to https://a.example/')


# A suggestion that sets the link on text put inside linked words is a second suggestion of its own, a change of the
# link to itself (measured 2026-12-22); the text has the link from its place.
LINK = {"url": "https://example.com/"}
IN_LINK = [{"insertText": {"location": {"index": 12, "tabId": "t.0"}, "text": "term"}},
           {"deleteContentRange": {"range": {"startIndex": 16, "endIndex": 20, "tabId": "t.0"}}},
           {"updateTextStyle": {"range": {"startIndex": 12, "endIndex": 16, "tabId": "t.0"},
                                "textStyle": {"underline": True, "link": LINK}, "fields": TS}}]


def test_a_direct_replacement_inside_linked_words_sets_their_link():
    before = one(paragraph("See ", text("linked word", underline=True, link=LINK), " here."))
    assert checked_plan(before, change("linked word", "linked term")).requests == IN_LINK


@pytest.mark.parametrize("old, words", [("linked word", "linked word"), ("word", "word")])
def test_a_suggested_replacement_inside_linked_words_sets_no_link(old, words):
    before = one(paragraph("See ", text(words, underline=True, link=LINK), " here."))
    direct = checked_plan(before, change(old, old.replace("word", "term"))).requests
    suggested = de.plan_replacements(dm.read(before), [change(old, old.replace("word", "term"))],
                                     suggest=True).requests
    assert suggested[:-1] == direct[:-1]
    assert suggested[-1]["updateTextStyle"] == {**direct[-1]["updateTextStyle"], "textStyle": {"underline": True},
                                                "fields": TS.removesuffix(",link")}
    assert [unit.style.get("link") for unit in dm.read(applied(before, suggested)).paragraphs[0].units[4:8]] == [
        LINK] * 4


def test_a_suggested_replacement_of_one_linked_character_still_sets_the_link():
    """Text with no linked words on both sides of it is not inside them: its link is set as in a direct write."""
    before = one(paragraph("See ", text("w", underline=True, link=LINK), " here."))
    plan = de.plan_replacements(dm.read(before), [change("w", "term")], suggest=True)
    assert plan.requests == checked_plan(before, change("w", "term")).requests
    assert plan.requests[-1]["updateTextStyle"]["textStyle"]["link"] == LINK


def test_a_place_that_needs_no_change_is_not_counted():
    before = one("say “x”", 'say "x"')
    plan = checked_plan(before, change('"x"', "“x”", all=True))
    assert plan.result == {"places_changed": 1, "changed": [{"text": "say “x”"}]}
    both = checked_plan(one("“x”", "y"), change('"x"', "“x”"), change("y", "z"))
    assert both.result == {"places_changed": 1, "changed": [{"text": "z"}]}


def test_a_paragraph_google_keeps_is_said_to_be_empty():
    before = one("a", "b", table(["c", cell("d", "e")]), "f", section_break(), "g", contents(paragraph("h")), "i",
                 footers={"kix.f": ["j"]})
    changed = checked_plan(before, *(change(words, "") for words in "abcdefgij")).result["changed"]
    gone = {"text": "(paragraph removed)"}
    stays = {"text": "(paragraph emptied; Google keeps the last paragraph, and one before a table or a break)"}
    assert changed == [gone, stays, stays, gone, *[stays] * 5]
    assert checked_plan(one("a b"), change("a ", ""), change("b", "")).result["changed"] == [{"text": ""}]


def test_the_changed_paragraphs_stop_at_the_limit():
    before = one(*[f"old {'x' * 996}" for _ in range(30)])
    changed = checked_plan(before, change("old", "new", all=True)).result["changed"]
    assert len(changed) == 25
    assert changed[:24] == [{"text": f"new {'x' * 996}"}] * 24
    assert changed[24] == "and 6 more"


NOTE = "The words replaced did not all look the same; the new text has the look of the first one."


def test_words_of_more_than_one_look_are_said():
    before = one(paragraph("a ", text("big", bold=True), " ", text("dog", italic=True), " here"))
    assert checked_plan(before, change("big dog", "cat")).result == {
        "places_changed": 1, "changed": [{"text": "a cat here"}], "note": f'{NOTE} In: "a cat here".'}


@pytest.mark.parametrize("old, new", [("big old", "new"), ("old dog", ""), ("a big", "a huge")])
def test_one_look_spaces_aside_or_no_new_text_says_nothing(old, new):
    before = one(paragraph("a ", text("big", bold=True), " ", text("old", bold=True), " ", text("dog", italic=True)))
    assert "note" not in checked_plan(before, change(old, new)).result


# --- random documents and replacements, against the rules stated a second time, over words that are known as words ---

LOOKS = ({}, BOLD, ITALIC, {"bold": True, "fontSize": {"magnitude": 9, "unit": "PT"}}, LINKED)
SIGNS = (" ", " ", " ", "\u00a0", ",", ".", "“", "”", "’", "'", '"', "👍", SKIN, FLAG, OTHER_FLAG, ENGLAND, BLACK_FLAG,
         "\U0001F3F3\ufe0f\u200d\U0001F308", "\x0b")
MARKS = {"⟦person: Jo⟧": person("Jo"), "⟦person: Li’s⟧": person("Li’s"), "⟦image kix.i⟧": image("kix.i"),
         "⟦page break⟧": PAGE_BREAK}
STRAIGHT = {"“": '"', "”": '"', "’": "'", "\u00a0": " "}
PLACEHOLDER = "zz"
STANDS_LAST = "(paragraph emptied; Google keeps the last paragraph, and one before a table or a break)"


def is_word(token):
    return token[0].isalnum()


class RandomDocument:
    """A document as lists of (token, looks of its characters), a token being a word, one other cluster or a mark."""

    def __init__(self, seed):
        self.random = random.Random(seed)
        self.serial = 0
        self.body = [self.block() for _ in range(self.random.randint(1, 6))] + [self.lines(1)]
        self.foot = [self.lines(2)]

    def word(self):
        self.serial += 1
        return self.random.choice(("w", "über", "cafe\u0301", "x_")) + str(self.serial)

    def token(self):
        pick = self.random.random()
        if pick < 0.5:
            return self.word()
        if pick < 0.6:
            return PLACEHOLDER
        return self.random.choice(list(MARKS)) if pick < 0.7 else self.random.choice(SIGNS)

    def apart(self, tokens):
        """Words never touch: a space goes between two of them."""
        found = []
        for token in tokens:
            if found and is_word(found[-1]) and is_word(token):
                found.append(" ")
            found.append(token)
        return found

    def line(self):
        tokens = []
        for token in self.apart([self.token() for _ in range(self.random.randint(0, 9))]):
            look = self.random.choice(LOOKS)
            looks = [look] * len(token)
            if is_word(token) and self.random.random() < 0.2:       # a word of two looks
                looks = [look] + [self.random.choice(LOOKS)] * (len(token) - 1)
            tokens.append((token, looks))
        style = self.random.choice(({}, {"list_id": "kix.list", "level": 1}, {"style": "HEADING_2"}))
        return {"tokens": tokens, "style": style, "edits": []}

    def lines(self, most):
        return [self.line() for _ in range(self.random.randint(1, most))]

    def block(self):
        pick = self.random.random()
        if pick < 0.6:
            return self.lines(3)
        return "break" if pick < 0.7 else [[self.lines(2) for _ in range(2)] for _ in range(2)]

    def contents(self):
        """Every list of paragraphs that stands by itself: up to a table, a break, or the end."""
        stretch = []
        for block in self.body:
            if isinstance(block, list) and isinstance(block[0], dict):
                stretch += block
                continue
            yield stretch
            stretch = []
            for row in block if block != "break" else []:
                yield from row
        yield stretch
        yield self.foot[0]

    def made(self, read):
        """The answer for it, each paragraph given by `read(line, stays)` as made paragraphs."""
        stays = {id(content[-1]) for content in self.contents() if content}

        def built(lines):
            return [each for line in lines for each in read(line, id(line) in stays)]

        body = []
        for block in self.body:
            if block == "break":
                body.append(section_break())
            elif isinstance(block[0], dict):
                body += built(block)
            else:
                body.append(table(*[[cell(*built(lines)) for lines in row] for row in block]))
        return one(*body, footers={"kix.foot": built(self.foot[0])}, lists=LISTS)

    # --- the replacements, and what each line then reads ---

    def replacements(self):
        lines = [line for content in self.contents() for line in content]
        found = []
        for _ in range(self.random.randint(1, 6)):
            change_ = self.replacement(self.random.choice(lines), lines)
            if change_:
                found.append(change_)
        if self.random.random() < 0.5:
            places = [(line, at) for line in lines for at, (token, _) in enumerate(line["tokens"])
                      if token == PLACEHOLDER]
            for line, at in places:
                line["edits"].append((at, at + 1, [["NN", "!"]], [PLACEHOLDER]))
            if places:
                found.append(change(PLACEHOLDER, "NN!", all=True))
        self.random.shuffle(found)
        return found

    def replacement(self, line, lines):
        tokens = [token for token, _ in line["tokens"]]
        if not tokens:
            return None
        first = self.random.randrange(len(tokens))
        last = self.random.randint(first + 1, len(tokens))
        if self.random.random() < 0.2:
            first, last = 0, len(tokens)
        if PLACEHOLDER in tokens[first:last] or any(first < b and a < last for a, b, _, _ in line["edits"]):
            return None
        written = [STRAIGHT.get(token, token) if self.random.random() < 0.5 else token for token in tokens[first:last]]
        old = "".join(written).replace("\x0b", BREAK)
        texts = [folded("".join(token for token, _ in each["tokens"])) for each in lines]
        if sum(each.startswith(folded(old), at) for each in texts for at in range(len(each))) != 1:
            return None
        new = []
        for token, wrote in zip(tokens[first:last], written):
            pick = self.random.random()
            if token in MARKS or pick < 0.5:
                new.append(self.random.choice((token, wrote)))
            elif pick < 0.7:
                new.append(self.random.choice([self.word(), *SIGNS, "\n"]))
            elif pick < 0.8:
                new += [self.word(), " ", token]
        if self.random.random() < 0.15 and not any(token in MARKS for token in tokens[first:last]):
            new = []
        new = self.apart(new)
        pieces = [[]]
        for token in new:
            if token in MARKS:
                pieces.append([])
            else:
                pieces[-1].append(token)
        if new and expected(line, first, last, pieces, written) == line["tokens"][first:last]:
            return None         # nothing differs, which is refused
        line["edits"].append((first, last, pieces, written))
        return change(old, "".join(new).replace("\x0b", BREAK))

    def changed_lines(self):
        """Each changed line, and whether its line end has to stay."""
        return [(line, line is content[-1]) for content in self.contents() for line in content if line["edits"]]

    def changed(self):
        """What the result says of each changed line."""
        found = []
        for content in self.contents():
            for line in content:
                if line["edits"]:
                    lines = self.read_after(line, line is content[-1])
                    texts = [each.text for each in dm.read(one(*lines)).paragraphs]
                    whole = [pieces for first, last, pieces, _ in line["edits"]
                             if (first, last) == (0, len(line["tokens"]))]
                    found.append(STANDS_LAST if whole == [[[]]] and lines else
                                 "\n".join(texts).replace("\x0b", BREAK) if lines else "(paragraph removed)")
        return found

    @staticmethod
    def read_before(line, stays):
        return [paragraph(*parts(line["tokens"]), **line["style"])]

    @staticmethod
    def read_after(line, stays):
        tokens = line["tokens"]
        for first, last, pieces, written in sorted(line["edits"], reverse=True):
            if pieces == [[]] and (first, last) == (0, len(line["tokens"])) and not stays:
                return []
            tokens = tokens[:first] + expected(line, first, last, pieces, written) + tokens[last:]
        split = [[]]
        for token, looks in tokens:
            if token == "\n":
                split.append([])
            else:
                split[-1].append((token, looks))
        return [paragraph(*parts(each), **line["style"]) for each in split]


def folded(text_):
    for curly, straight in (*STRAIGHT.items(), ("\x0b", BREAK)):
        text_ = text_.replace(curly, straight)
    return text_


def parts(tokens):
    """Tokens as a made paragraph's parts, one per character."""
    return [part for token, looks in tokens for part in (
        [MARKS[token]] if token in MARKS else [text(character, **look) for character, look in zip(token, looks)])]


def expected(line, first, last, pieces, written):
    """A passage's tokens after its replacement: between two marks, what both ends share stays as it is, and the rest
    of the new has one look."""
    def look(at, edge):
        token, looks = line["tokens"][at] if 0 <= at < len(line["tokens"]) else ("", [{}])
        return {} if token in MARKS else looks[edge]

    old, left, after = line["tokens"][first:last], look(first - 1, -1), look(last, 0)
    found, pieces, stretch, curly = [], list(pieces), [], curly_kinds(old, written)
    start = line["tokens"][first - 1][0] if first else "\n"
    for (token, looks), wrote in [*zip(old, written), ((None, None), None)]:
        if token in MARKS or token is None:
            nearest = nearest_look(old, sum(each in MARKS for each, _ in found))
            found += expected_stretch(stretch, pieces.pop(0), left, {} if token else after, nearest, curly,
                                      found[-1][0] if found else start)
            stretch, left = [], {}
            if token:
                found.append((token, looks))
        else:
            stretch.append((token, looks, wrote))
    assert not pieces
    return found


def curly_kinds(old, written):
    """The straight quotes that become curly: what was written for a curly one, and a kind the passage has not."""
    stood, alone = set(), {"'", '"'}
    for (token, _), wrote in zip(old, written):
        if token in ("'", "’", '"', "“", "”"):
            kind = "'" if token in "'’" else '"'
            alone.discard(kind)
            if token != wrote:
                stood.add(kind)
    return stood | alone if stood else stood


def with_curly(tokens, kinds, before):
    found = []
    for token in tokens:
        if token in kinds:
            opens_after = " \u00a0\n\x0b" + ("“" if token == "'" else "‘")
            token = ("‘’" if token == "'" else "“”")[before[-1] not in opens_after]
        found.append(token)
        before = token
    return found


def expected_stretch(stretch, new, left, right, nearest, curly, before):
    """`left`, `right`: the looks of what stands on either side of the stretch, a mark having none. `curly`: the
    quotes to make curly; `before`: the token before the stretch. Which words stay is the planner's own choice, held
    to every other there is in `test_no_alignment_is_worth_more_than_the_one_taken`."""
    put = with_curly(new, curly, before)
    here = [(token, looks, wrote, earlier) for (token, looks, wrote), earlier in zip(
        stretch, [before, *(token for token, _, _ in stretch)])]
    there = list(zip(new, put, [before, *put]))

    def same(ours, theirs):
        (token, _, wrote, earlier), (wanted, _, before_it) = ours, theirs
        return wanted == token or wanted == wrote and (
            wanted not in ("'", '"') or with_curly([wanted], "'\"", earlier) == with_curly([wanted], "'\"", before_it))

    def plain(token, earlier):
        return token if token.isspace() else "".join(with_curly([folded(token)], curly, earlier))

    pairs = de._matched([plain(token, earlier) for token, _, _, earlier in here],
                        [plain(token, earlier) for token, _, earlier in there], [looks for _, looks, *_ in here])
    pairs = [pair for pair in pairs if same(here[pair[0]], there[pair[1]])]
    steps = []
    for (one_, other), (next_, wanted) in pairwise([(-1, -1), *pairs, (len(here), len(there))]):
        ours, theirs, end = here[one_ + 1:next_], there[other + 1:wanted], []
        while ours and theirs and same(ours[0], theirs[0]):
            steps.append((ours.pop(0), theirs.pop(0)))
        while ours and theirs and same(ours[-1], theirs[-1]):
            end.insert(0, (ours.pop(), theirs.pop()))
        if ours and theirs:
            changes = [any(look != looks[0] for look in looks) for _, looks, *_ in (ours[0], ours[-1])]
            steps += shared_letters(ours, theirs, False) if changes[0] else []
            end[:0] = shared_letters(ours, theirs, True) if changes[1] and ours and theirs else []
        steps += [(ours, theirs)] if ours or theirs else []
        steps += end + ([(here[next_], there[wanted])] if next_ < len(here) else [])
    found = []
    for at, (ours, theirs) in enumerate(steps):
        if not isinstance(ours, list):
            found.append(ours[:2])              # it stays
            continue
        if ours:
            look = next((looks[0] for token, looks, *_ in ours if is_word(token)), ours[0][1][0])
        else:
            left_ = steps[at - 1][0][1][-1] if at else left
            right_ = steps[at + 1][0][1][0] if at + 1 < len(steps) else right
            look = left_ if at else right_ if at + 1 < len(steps) else nearest
            if look == LINKED and not left_ == right_ == LINKED:        # beside the link, not in it
                look = right_ if at and at + 1 < len(steps) else BOLD   # what is left of LINKED without its link
        found += [(token, [look] * len(token)) for _, token, _ in theirs]
    return found


def shared_letters(ours, theirs, from_end):
    """Takes off the first word of both, or the last, the letters they share there, and gives them as parts that
    stay."""
    edge = -1 if from_end else 0
    (token, looks, *more), (_, wanted, earlier) = ours[edge], theirs[edge]
    letters, others = (re.findall(r".[\u0300-\u036f]*", each, re.DOTALL)[::-1 if from_end else 1]
                       for each in (token, wanted))
    size = len("".join(letter for letter, _ in takewhile(lambda pair: pair[0] == pair[1], zip(letters, others))))
    if not size:
        return []
    cut = len(token) - size if from_end else size
    halves = [(token[:cut], looks[:cut]), (token[cut:], looks[cut:])]
    (rest, its_looks), shared = halves if from_end else halves[::-1]
    ours[edge:len(ours) if from_end else 1] = [(rest, its_looks, *more)] if rest else []
    rest = wanted[:-size] if from_end else wanted[size:]
    theirs[edge:len(theirs) if from_end else 1] = [(rest, rest, earlier)] if rest else []
    return [(shared, None)]


def nearest_look(old, marks_before):
    """For an empty stretch after that many marks: the look of the character nearest to it, the earlier of two."""
    characters, at = [], None
    for token, looks in [*old, (None, None)]:
        if marks_before == 0 and at is None:
            at = len(characters)
        if token in MARKS:
            marks_before -= 1
            characters.append(None)
        elif token:
            characters += looks
    behind = [(at - place, 0, look) for place, look in enumerate(characters) if look is not None and place < at]
    ahead = [(place - at + 1, 1, look) for place, look in enumerate(characters) if look is not None and place >= at]
    return min(behind + ahead, key=lambda each: each[:2], default=(0, 0, {}))[2]


def every_paragraph(content):
    """Those of a list of structural elements and of its tables' cells, in document order."""
    for item in content:
        if "paragraph" in item:
            yield item["paragraph"]
        for row in item.get("table", {}).get("tableRows", []):
            for each in row["tableCells"]:
                yield from every_paragraph(each["content"])


def characters(answer):
    """The text runs of each paragraph of the body and the footer."""
    document = answer["content"]["tabs"][0]["documentTab"]
    for content in (document["body"]["content"], *(each["content"] for each in document["footers"].values())):
        for each in every_paragraph(content):
            yield [element["textRun"] for element in each["elements"] if "textRun" in element]


def with_numbers(answer):
    """The answer with every character in a run of its own that has a number; the requests carry the numbers along."""
    answer, numbers_ = copy.deepcopy(answer), count()
    document = answer["content"]["tabs"][0]["documentTab"]
    for content in (document["body"]["content"], *(each["content"] for each in document["footers"].values())):
        for each in every_paragraph(content):
            each["elements"] = docs_apply._opened(each)
    for runs_ in characters(answer):
        for run in runs_:
            run["number"] = next(numbers_)
    return answer


def check_what_stays(document, before, requests):
    """Every character of a word that old and new text share, and of all that stands outside the passages, is still
    there, the same one, with its look; but where what they share is in another order, so that not all of it can stay.
    Says nothing of how the planner compares."""
    def in_order(old, pieces):
        new_ = [folded(token) for piece in pieces for token in piece if not token.isspace()]
        old = [folded(token) for token in old if not token.isspace() and token not in MARKS]
        return [token for token in old if token in new_] == [token for token in new_ if token in old]

    before = with_numbers(before)
    left = {run["number"]: run for runs_ in characters(applied(before, requests)) for run in runs_ if "number" in run}
    lines = [line for content in document.contents() for line in content]
    for line, runs_ in zip(lines, characters(before), strict=True):
        at = 0
        for place, (token, _) in enumerate(line["tokens"]):
            if token in MARKS:
                continue
            passage, ordered = next(
                ((pieces, in_order([each for each, _ in line["tokens"][first:last]], pieces))
                 for first, last, pieces, _ in line["edits"] if first <= place < last), (None, False))
            if passage is None or is_word(token) and ordered and any(token in piece for piece in passage):
                for run in runs_[at:at + len(token)]:
                    assert left[run["number"]] == run
            at += len(token)


def compare(seed):
    """One random document and its replacements, held to the rules; the number of replacements."""
    document = RandomDocument(seed)
    before = document.made(document.read_before)
    replacements = document.replacements()
    if replacements:
        plan = checked_plan(before, *replacements)
        assert shape(applied(before, plan.requests)) == shape(document.made(document.read_after)), seed
        assert [each["text"] for each in plan.result["changed"]] == document.changed(), seed
        check_what_stays(document, before, plan.requests)
        check_links_said(plan, changed_links(
            (document.read_before(line, stays), document.read_after(line, stays))
            for line, stays in document.changed_lines()))
    return len(replacements)


def links_in(paragraphs):
    """(text, address) of each link, in order: the neighbouring runs that lead to one place, a chip or an image too."""
    found = []
    for each in dm.read(one(*paragraphs)).paragraphs:
        for address, units in groupby(each.units, key=lambda unit: unit.style.get("link", {}).get("url")):
            found += [("".join(unit.text for unit in units).replace("\x0b", BREAK), address)] if address else []
    return found


def changed_links(pairs):
    """For each changed paragraph before and after: the links after it that the one before has not, or has fewer of."""
    found = []
    for before, after in pairs:
        there, here = links_in(before), links_in(after)
        found += [each for each in here if here.count(each) > there.count(each)]
    return list(dict.fromkeys(found))


def check_links_said(plan, links):
    """The note names each of these links, up to ten and then how many more, and no other."""
    said = [f'"{words if len(words) <= 80 else words[:79] + "…"}" now links to {address}' for words, address in links]
    said = said[:10] + ([f"and {len(said) - 10} more"] if len(said) > 10 else [])
    note = plan.result.get("note", "")
    assert note.endswith("; ".join(said)) and note.count(" now links to ") == min(len(links), 10), (note, links)


@pytest.mark.parametrize("sign", ["Section ", "§ ", "clause 4."])
def test_no_changed_link_is_silent(sign):
    """Sentences of linked references, of which some go, some are new, and the words between change: each link that
    then reads otherwise is in the note as it stands in the document, one made of the parts of two as well."""
    silent = stitched = 0
    for seed in range(400):
        random_ = random.Random(seed)

        def joined(references):
            return [part for words in references for part in (
                random_.choice((" and ", " or ", ", ", " and in ", "; see ")), words)][1:]

        old = [f"{sign}{number}" for number in range(1, random_.randint(2, 6))]
        kept = [each for each in old if random_.random() < 0.6] or old[-1:]
        added = [part for words in kept for part in (
            [f"{sign}{random_.randint(20, 99)}", words] if random_.random() < 0.2 else [words])]
        start, end = random_.choice(("So ", "See ", "See also ")), random_.choice((" etc", ".", " now"))
        parts_ = [start, *(reference(part) if part in old else part for part in joined(old)), end]
        before = one(paragraph(*parts_))
        old_text = dm.read(before).paragraphs[0].text
        new_text = "".join((random_.choice((start, "Compare ")), *joined(added), end))
        if new_text == old_text:
            continue
        plan = checked_plan(before, change(old_text, new_text))
        after = applied(before, plan.requests)
        assert dm.read(after).paragraphs[0].text == new_text, seed
        body = after["content"]["tabs"][0]["documentTab"]["body"]["content"][1:]
        links = changed_links([([paragraph(*parts_)], body)])
        check_links_said(plan, links)
        stitched += any(words not in (*old, *added) for words, _ in links)
        silent += bool(links) and "now links to" not in plan.result.get("note", "")
    assert silent == 0 and stitched


def worth(pairs, old, looks):
    """What an alignment is worth, in this order: the words and signs it keeps; how many of those have a link or a look
    that is not the usual one of the passage; their neighbours that stay neighbours, those of one look first."""
    words = [at for at, word in enumerate(old) if not word.isspace()]
    firsts = [looks[at][0] for at in words]
    usual = max(firsts, key=firsts.count)
    own = [at for at, _ in pairs if any("link" in look or look != usual for look in looks[at])]
    near = [(one_, other) for (one_, there), (other, where) in pairwise(pairs)
            if words.index(one_) + 1 == words.index(other) and there[1] + 1 == where[1]]
    return len(pairs), len(own), sum(looks[one_][-1] == looks[other][0] for one_, other in near), len(near)


def alignments(old, new):
    """Every way to keep words of `old` in `new`, each as ((place in old, (place in new, its count among the words)),
    ...) in order."""
    places = [at for at, word in enumerate(new) if not word.isspace()]

    def after(at, count_):
        yield ()
        for one_ in range(at, len(old)):
            for other in range(count_, len(places)):
                if old[one_] == new[places[other]] and not old[one_].isspace():
                    for rest in after(one_ + 1, other + 1):
                        yield ((one_, (places[other], other)), *rest)

    return after(0, 0)


def test_no_alignment_is_worth_more_than_the_one_taken():
    """Short passages of few words, so that most are there more than once, against every alignment there is."""
    links = [{"link": {"url": f"https://a.example/{number}"}} for number in (1, 2)]
    for seed in range(1500):
        random_ = random.Random(seed)

        def words():
            return [part for _ in range(random_.randint(1, 6))
                    for part in (random_.choice("aab.,") if random_.random() < 0.8 else "c", " ")][:-1]

        old, new_ = words(), words()
        looks, look = [], {}
        for word in old:
            look = look if random_.random() < 0.5 else random_.choice([{}, {}, BOLD, *links])
            looks.append([look, random_.choice([{}, BOLD])] if random_.random() < 0.1 else [look])
        count_ = {at: number for number, at in enumerate(at for at, word in enumerate(new_) if word != " ")}
        taken = [(at, (other, count_[other])) for at, other in de._matched(old, new_, looks)]
        assert all(old[at] == new_[other] for at, (other, _) in taken), seed
        assert worth(taken, old, looks) == max(worth(each, old, looks) for each in alignments(old, new_)), (
            seed, old, new_, looks, taken)


def test_a_passage_too_long_to_compare_whole_keeps_what_stands_beside_its_rarer_words(monkeypatch):
    """Over the limit the words that are there most often are kept only beside others that stay."""
    before = one(paragraph("the cat of ", text("the", bold=True), " dog of the house"))
    cut = [change("the cat of the dog of the house", "the cat or the dog of a house")]
    whole = checked_plan(before, *cut).requests
    monkeypatch.setattr(de, "MOST_PAIRS", 4)
    assert checked_plan(before, *cut).requests == whole
    words = "the cat the dog".split()
    assert de._matched(words, words, [[{}]] * 4) == [(1, 1), (3, 3)]


def test_a_word_that_looks_the_same_all_over_is_changed_whole():
    for old, new_ in (("cat", "cut"), ("cat", "cast")):
        assert checked_plan(one(f"a {old}."), change(old, new_)).requests[0]["insertText"]["text"] == new_


def test_random_replacements_leave_what_the_rules_say():
    assert sum(compare(seed) for seed in range(150)) > 200


# --- additions ---

PS = "namedStyleType,alignment,lineSpacing,spaceAbove,spaceBelow,indentStart,indentEnd,indentFirstLine"
FONT = {"weightedFontFamily": {"fontFamily": "Lora", "weight": 400}, "fontSize": {"magnitude": 12, "unit": "PT"}}
RED = {"foregroundColor": {"color": {"rgbColor": {"red": 1}}}}
SPACED, CENTRED = {"spaceBelow": {"magnitude": 8, "unit": "PT"}}, {"alignment": "CENTER"}


def indent(level=0):
    """What Google gives an item of a list it makes."""
    return {"indentFirstLine": {"magnitude": 18 + 36 * level, "unit": "PT"},
            "indentStart": {"magnitude": 36 + 36 * level, "unit": "PT"}}


def new(*pairs):
    return [{"text": words, "style": style} for words, style in pairs]


def alike(answer):
    """`shape`, with each tab's lists numbered as they come: a new list's ID is Google's to make."""
    numbers_, found = {}, []
    for each in shape(answer):
        number = numbers_.setdefault((each[0], each[7]), len(numbers_)) if each[7] else None
        found.append((*each[:7], number, *each[8:]))
    return found


def addition(answer, paragraphs, **where):
    """The plan, its requests held to what every one must have: its tab, and a look set outright."""
    plan = de.plan_paragraphs(dm.read(answer), paragraphs, **where)
    assert plan.result["added"] == len(paragraphs)
    for request in plan.requests:
        ((kind, inner),) = request.items()
        assert (inner.get("range") or inner["location"])["tabId"]
        if kind in ("updateTextStyle", "updateParagraphStyle"):
            assert inner["fields"] == {"updateTextStyle": TS, "updateParagraphStyle": PS}[kind]
            assert "link" not in inner.get("textStyle", {})
    return plan


DASHES, MORE = {"kix.a": bullets("-")}, {"kix.a": bullets("-"), "kix.b": bullets("◆"), "kix.n": numbers()}
DASHES_AND_NEW = {**DASHES, "new.1": bullets(), "new.2": numbers()}


def clause(*parts_, level=0, heading=1, **style):
    """A heading numbered by a list."""
    return item(text(*parts_, **RED), list_id="kix.n", level=level, style=f"HEADING_{heading}", **{**SPACED, **style})


def item(*parts_, list_id="kix.a", level=0, **style):
    return paragraph(*parts_, list_id=list_id, level=level, **{**indent(level), **style})


# name: the document, the new paragraphs, where, the document they leave (written out, not computed)
ADDED = {
    "body text after a heading": (
        one(paragraph(text("Head", **RED), style="HEADING_1", **SPACED), "Text"),
        new(("New", "body")), {"after_text": "Head"},
        one(paragraph(text("Head", **RED), style="HEADING_1", **SPACED), "New", "Text")),
    "in the document's own font and spacing": (
        one(paragraph("Head", style="HEADING_1"), paragraph(text("Text", **FONT), **SPACED)),
        new(("New", "body"), ("👍 Two", "body")), {"after_text": "Head"},
        one(paragraph("Head", style="HEADING_1"), paragraph(text("New", **FONT), **SPACED),
            paragraph(text("👍 Two", **FONT), **SPACED), paragraph(text("Text", **FONT), **SPACED))),
    "a heading like the nearest of its kind, another without one": (
        one(paragraph(text("Head", **RED), style="HEADING_2", **SPACED), paragraph(text("Text", bold=True), **CENTRED)),
        new(("Two", "heading 2"), ("Three", "heading 3")), {"after_text": "Text"},
        one(paragraph(text("Head", **RED), style="HEADING_2", **SPACED), paragraph(text("Text", bold=True), **CENTRED),
            paragraph(text("Two", **RED), style="HEADING_2", **SPACED), paragraph("Three", style="HEADING_3"))),
    "the first one stays in the list, the last one starts one": (
        one(item("one"), "Text", lists=DASHES),
        new(("a", "bullet"), ("b", "body"), ("c", "bullet")), {"after_text": "one"},
        one(item("one"), item("a"), "b", item("c", list_id="new.1"), "Text", lists=DASHES_AND_NEW)),
    "between two lists, one joins each": (
        one(item("one"), item("two", list_id="kix.b", level=1), lists=MORE),
        new(("a", "bullet"), ("b", "body"), ("c", "bullet")), {"after_text": "one"},
        one(item("one"), item("a"), "b", item("c", list_id="kix.b", level=1),
            item("two", list_id="kix.b", level=1), lists=MORE)),
    "between two lists, all of their kind: the one before": (
        one(item("one", level=1), item("two", list_id="kix.b"), lists=MORE),
        new(("a", "bullet"), ("b", "bullet")), {"before_text": "two"},
        one(item("one", level=1), item("a", level=1), item("b", level=1), item("two", list_id="kix.b"), lists=MORE)),
    "between a bullet and a number": (
        one(item("one"), item("two", list_id="kix.n"), lists=MORE),
        new(("a", "bullet"), ("b", "numbered"), ("c", "numbered")), {"before_text": "two"},
        one(item("one"), item("a"), *(item(words, list_id="kix.n") for words in ("b", "c", "two")), lists=MORE)),
    "before a list, after body text": (
        one("Text", item("one"), lists=DASHES),
        new(("a", "body"), ("b", "bullet")), {"after_text": "Text"},
        one("Text", "a", item("b"), item("one"), lists=DASHES)),
    "before the first paragraph, a list": (
        one(item("one"), lists=DASHES),
        new(("a", "bullet"), ("b", "body"), ("c", "bullet")), {"before_text": "one"},
        one(item("a", list_id="new.1"), "b", item("c"), item("one"), lists=DASHES_AND_NEW)),
    "two lists, each on its own": (
        one("Text"), new(("a", "bullet"), ("b", "bullet"), ("c", "numbered"), ("d", "body")), {"after_text": "Text"},
        one("Text", item("a", list_id="new.1"), item("b", list_id="new.1"), item("c", list_id="new.2"), "d",
            lists=DASHES_AND_NEW)),
    "a number after a bullet starts a list": (
        one(item(text("one", **FONT), **SPACED), "Text", lists=DASHES), new(("a", "numbered")), {"after_text": "one"},
        one(item(text("one", **FONT), **SPACED), item("a", list_id="new.2"), "Text", lists=DASHES_AND_NEW)),
    "a bullet after a checkbox starts a list": (
        one(item("one", list_id="kix.c"), lists={"kix.c": checks()}), new(("a", "bullet")), {"after_text": "one"},
        one(item("one", list_id="kix.c"), item("a", list_id="new.1"),
            lists={"kix.c": checks(), "new.1": bullets()})),
    "a bullet after a heading in a list starts one": (
        one(paragraph("One", style="HEADING_1", list_id="kix.n", **indent()), "Text", lists=MORE),
        new(("a", "bullet"), ("b", "body")), {"after_text": "One"},
        one(paragraph("One", style="HEADING_1", list_id="kix.n", **indent()), item("a", list_id="new.1"), "b", "Text",
            lists={**MORE, "new.1": bullets()})),
    "clauses after a numbered one: each heading is numbered, their text is not": (
        one(clause("One", level=1), paragraph(text("Text", bold=True), **CENTRED), lists=MORE),
        new(("Two", "heading 1"), ("a", "body"), ("Three", "heading 1"), ("b", "body")), {"after_text": "One"},
        one(clause("One", level=1), clause("Two", level=1), paragraph(text("a", bold=True), **CENTRED),
            clause("Three", level=1), paragraph(text("b", bold=True), **CENTRED),
            paragraph(text("Text", bold=True), **CENTRED), lists=MORE)),
    "clauses between body text and a numbered one": (
        one(clause("One", level=1), paragraph(text("Text", bold=True), **CENTRED), clause("Four", level=1), lists=MORE),
        new(("", "body"), ("Two", "heading 1"), ("a", "body"), ("Three", "heading 1"), ("b", "body")),
        {"after_text": "Text"},
        one(clause("One", level=1), paragraph(text("Text", bold=True), **CENTRED), paragraph("", **CENTRED),
            clause("Two", level=1), paragraph(text("a", bold=True), **CENTRED), clause("Three", level=1),
            paragraph(text("b", bold=True), **CENTRED), clause("Four", level=1), lists=MORE)),
    "a clause between a table and a numbered one": (
        one(table(["c"]), clause("Two"), lists=MORE), new(("One", "heading 1"), ("a", "body")), {"before_text": "Two"},
        one(table(["c"]), clause("One"), "a", clause("Two"), lists=MORE)),
    "a clause between two numbered ones that differ: like the one before": (
        one(clause("One", level=1), clause("Two"), lists=MORE),
        new(("a", "body"), ("New", "heading 1")), {"before_text": "Two"},
        one(clause("One", level=1), "a", clause("New", level=1), clause("Two"), lists=MORE)),
    "a clause between numbered ones of two kinds": (
        one(clause("One"), clause("Sub", heading=2, level=1), lists=MORE),
        new(("Two", "heading 1"), ("a", "body"), ("New", "heading 2")), {"after_text": "One"},
        one(clause("One"), clause("Two"), "a", clause("New", heading=2, level=1), clause("Sub", heading=2, level=1),
            lists=MORE)),
    "clauses with text between numbered ones of two kinds: each where it gets its number": (
        one(clause("One"), clause("Sub", heading=2, level=1), lists=MORE),
        new(("Two", "heading 1"), ("a", "body"), ("New", "heading 2"), ("b", "body")), {"after_text": "One"},
        one(clause("One"), clause("Two"), "a", clause("New", heading=2, level=1), "b",
            clause("Sub", heading=2, level=1), lists=MORE)),
    "a clause before the numbered one of its kind, after one of another": (
        one(clause("One"), clause("Sub", heading=2, level=1), lists=MORE),
        new(("New", "heading 2"), ("a", "body")), {"after_text": "One"},
        one(clause("One"), clause("New", heading=2, level=1), "a", clause("Sub", heading=2, level=1), lists=MORE)),
    "numbers after a numbered heading, an old one and a new one, are no clauses": (
        one(clause("One"), "Text", lists=MORE),
        new(("a", "numbered"), ("b", "numbered"), ("Two", "heading 1"), ("c", "numbered")), {"after_text": "One"},
        one(clause("One"), item("a", list_id="new.1"), item("b", list_id="new.1"), clause("Two"),
            item("c", list_id="new.2"), "Text", lists={**MORE, "new.1": nested(), "new.2": nested()})),
    "the same where the headings are numbered 1., 1.1.": (
        one(clause("One"), "Text", lists={"kix.n": nested()}),
        new(("a", "numbered"), ("Two", "heading 1"), ("c", "numbered")), {"after_text": "One"},
        one(clause("One"), item("a", list_id="new.1"), clause("Two"), item("c", list_id="new.2"), "Text",
            lists={"kix.n": nested(), "new.1": numbers(), "new.2": numbers()})),
    "a number between numbered headings of two kinds": (
        one(clause("One"), clause("Sub", heading=2), lists=MORE),
        new(("a", "numbered"), ("New", "heading 2")), {"after_text": "One"},
        one(clause("One"), item("a", list_id="new.1"), clause("New", heading=2), clause("Sub", heading=2),
            lists={**MORE, "new.1": nested()})),
    "a number at the end, in the empty paragraph after a numbered heading": (
        one(clause("One"), "", lists=MORE), new(("a", "numbered")), {"at_end": True},
        one(clause("One"), item("a", list_id="new.1"), lists={**MORE, "new.1": nested()})),
    "a clause at the end, before the empty paragraph after a numbered heading": (
        one(clause("One", level=1), paragraph("", **CENTRED), lists=MORE),
        new(("Two", "heading 1"), ("a", "body"), ("b", "bullet")), {"at_end": True},
        one(clause("One", level=1), clause("Two", level=1), "a", item("b", list_id="new.1"), paragraph("", **CENTRED),
            lists={**MORE, "new.1": bullets()})),
    "a clause at the end, after the text of the last one": (
        one(clause("One"), "Text", lists=MORE), new(("Two", "heading 1")), {"at_end": True},
        one(clause("One"), "Text", paragraph(text("Two", **RED), style="HEADING_1", **SPACED), lists=MORE)),
    "a clause and an item at the end, between a numbered heading and an empty item": (
        one(clause("One"), item("", level=1), lists=MORE), new(("Two", "heading 1"), ("b", "bullet")), {"at_end": True},
        one(clause("One"), clause("Two"), item("b", level=1), item("", level=1), lists=MORE)),
    "a clause at the end, between an empty one and an empty paragraph": (
        one(clause("One"), clause(""), "", lists=MORE), new(("Two", "heading 1")), {"at_end": True},
        one(clause("One"), clause(""), clause("Two"), "", lists=MORE)),
    "a clause at the end, where an empty one waits": (
        one(clause("One"), clause(""), lists=MORE), new(("Two", "heading 1")), {"at_end": True},
        one(clause("One"), clause("Two"), lists=MORE)),
    "a heading of another kind at the end, in the empty paragraph after a numbered one": (
        one(clause("One"), "", lists=MORE), new(("Sub", "heading 2")), {"at_end": True},
        one(clause("One"), paragraph("Sub", style="HEADING_2"), lists=MORE)),
    "a line break within a paragraph": (
        one("Text"), new((f"a{BREAK}b ⟦page break⟧", "body")), {"after_text": "Text"},
        one("Text", "a\x0bb ⟦page break⟧")),
    "a clause and a list item between a numbered heading and a list": (
        one(clause("One"), item("two", level=1), lists=MORE),
        new(("Two", "heading 1"), ("a", "body"), ("b", "bullet")), {"after_text": "One"},
        one(clause("One"), clause("Two"), "a", item("b", level=1), item("two", level=1), lists=MORE)),
    "a list item and a clause between a list and a numbered heading": (
        one(item("one", level=1), clause("Two"), lists=MORE),
        new(("b", "bullet"), ("New", "heading 1"), ("a", "body"), ("c", "bullet")), {"after_text": "one"},
        one(item("one", level=1), item("b", level=1), clause("New"), "a", item("c", list_id="new.1"), clause("Two"),
            lists={**MORE, "new.1": bullets()})),
    "a heading before a numbered one of its kind": (
        one("Text", clause("One", level=1), lists=MORE),
        new(("a", "body"), ("Zero", "heading 1")), {"after_text": "Text"},
        one("Text", "a", clause("Zero", level=1), clause("One", level=1), lists=MORE)),
    "a heading between a plain one of its kind and a numbered one": (
        one(paragraph("Plain", style="HEADING_1"), clause("One"), lists=MORE),
        new(("Zero", "heading 1")), {"after_text": "Plain"},
        one(paragraph("Plain", style="HEADING_1"), clause("Zero"), clause("One"), lists=MORE)),
    "a heading between a numbered one of its kind and a plain one": (
        one(clause("One"), paragraph("Plain", style="HEADING_1"), lists=MORE),
        new(("Two", "heading 1")), {"before_text": "Plain"},
        one(clause("One"), clause("Two"), paragraph("Plain", style="HEADING_1"), lists=MORE)),
    "a heading between two numbered ones: like the one before": (
        one(clause("One", level=1), clause("Two"), lists=MORE), new(("New", "heading 1")), {"before_text": "Two"},
        one(clause("One", level=1), clause("New", level=1), clause("Two"), lists=MORE)),
    "a heading of another kind after a numbered one": (
        one(clause("One"), "Text", clause("Sub", heading=2, level=1, **CENTRED), lists=MORE),
        new(("New", "heading 2")), {"after_text": "One"},
        one(clause("One"), paragraph(text("New", **RED), style="HEADING_2", **SPACED, **CENTRED), "Text",
            clause("Sub", heading=2, level=1, **CENTRED), lists=MORE)),
    "a plain heading keeps the indent of its model": (
        one(paragraph("Head", style="HEADING_1", indentStart={"magnitude": 7, "unit": "PT"}), "Text"),
        new(("New", "heading 1")), {"after_text": "Text"},
        one(paragraph("Head", style="HEADING_1", indentStart={"magnitude": 7, "unit": "PT"}), "Text",
            paragraph("New", style="HEADING_1", indentStart={"magnitude": 7, "unit": "PT"}))),
    "in a list, with the look of its text and the spacing of the item": (
        one(item(text("one", **FONT), **SPACED), lists=DASHES), new(("a", "bullet"), ("", "bullet")),
        {"after_text": "one"},
        one(item(text("one", **FONT), **SPACED), item(text("a", **FONT), **SPACED), item("", **SPACED), lists=DASHES)),
    "before a table": (
        one("Text", table(["c"]), "end"), new(("New", "heading 1")), {"after_text": "Text"},
        one("Text", paragraph("New", style="HEADING_1"), table(["c"]), "end")),
    "before a table, not in the list that follows it": (
        one("Text", table(["c"]), item("one"), lists=DASHES), new(("a", "bullet")), {"after_text": "Text"},
        one("Text", item("a", list_id="new.1"), table(["c"]), item("one"), lists=DASHES_AND_NEW)),
    "after a table, before what follows it": (
        one("Text", table(["c"]), paragraph(text("end", bold=True))), new(("New", "body")), {"before_text": "end"},
        one("Text", table(["c"]), paragraph(text("New", bold=True)), paragraph(text("end", bold=True)))),
    "after a table of contents": (
        one(contents(paragraph("Head")), paragraph("Head", style="HEADING_1")), new(("New", "body")),
        {"before_text": "Head"}, one(contents(paragraph("Head")), "New", paragraph("Head", style="HEADING_1"))),
    "in a cell": (
        one(table([paragraph(text("c", bold=True)), "d"], ["e", "f"]), "end"),
        new(("New", "body"), ("Two", "bullet")), {"after_text": "c"},
        one(table([cell(paragraph(text("c", bold=True)), paragraph(text("New", bold=True)),
                        item("Two", list_id="new.1")), "d"], ["e", "f"]), "end", lists=DASHES_AND_NEW)),
    "in a cell, between its paragraphs": (
        one(table([cell(paragraph(text("c", bold=True), **CENTRED), "d"), "e"]), "last"), new(("New", "body")),
        {"before_text": "d"},
        one(table([cell(*[paragraph(text(words, bold=True), **CENTRED) for words in ("c", "New")], "d"), "e"]),
            "last")),
    "in a footer": (
        one("Text", footers={"kix.f": [paragraph(text("foot", italic=True), **CENTRED)]}), new(("New", "body")),
        {"before_text": "foot"},
        one("Text", footers={"kix.f": [paragraph(text("New", italic=True), **CENTRED),
                                       paragraph(text("foot", italic=True), **CENTRED)]})),
    "at the end of a document that ends in text": (
        one("Text", item("one"), lists=DASHES, footers={"kix.f": ["foot"]}), new(("New", "body"), ("Two", "bullet")),
        {"at_end": True},
        one("Text", item("one"), "New", item("Two", list_id="new.1"), lists=DASHES_AND_NEW,
            footers={"kix.f": ["foot"]})),
    "at the end of a document that ends in a table": (
        one("Text", table(["c"]), paragraph("", **CENTRED)), new(("New", "body"), ("Two", "heading 1")),
        {"at_end": True}, one("Text", table(["c"]), "New", paragraph("Two", style="HEADING_1"))),
    "at the end of an empty document": (
        one(paragraph("", **CENTRED)), new(("New", "bullet"), ("", "body"), ("Two", "body")), {"at_end": True},
        one(item("New", list_id="new.1"), "", "Two", lists=DASHES_AND_NEW)),
    "at the end, where an empty item waits": (
        one(item("one"), item("", level=1), lists=DASHES), new(("a", "bullet"), ("b", "body")), {"at_end": True},
        one(item("one"), item("a", level=1), "b", lists=DASHES)),
    "an empty paragraph": (
        one(paragraph("Head", style="HEADING_1"), "Text"), new(("", "body")), {"after_text": "Head"},
        one(paragraph("Head", style="HEADING_1"), "", "Text")),
    "the look most of a paragraph has, without its link": (
        one(paragraph(text("ab ", italic=True), text("long words", **LINKED), text("abc", italic=True),
                      image("kix.i"))),
        new(("New", "body")), {"after_text": "abc"},
        one(paragraph(text("ab ", italic=True), text("long words", **LINKED), text("abc", italic=True), image("kix.i")),
            paragraph(text("New", bold=True)))),
    "the look of characters, not of things that are not text": (
        one(paragraph(image("kix.i"), person("Jo"), text("a", bold=True))), new(("New", "body")), {"after_text": "a"},
        one(paragraph(image("kix.i"), person("Jo"), text("a", bold=True)), paragraph(text("New", bold=True)))),
    "a paragraph of an image alone is no example": (
        one(paragraph(text("far", bold=True)), paragraph(image("kix.i"), **CENTRED), paragraph("Head", style="TITLE")),
        new(("New", "body")), {"before_text": "Head"},
        one(paragraph(text("far", bold=True)), paragraph(image("kix.i"), **CENTRED), paragraph(text("New", bold=True)),
            paragraph("Head", style="TITLE"))),
}


@pytest.mark.parametrize("name", ADDED)
def test_after_an_addition_the_document_reads_and_looks_as_written_here(name):
    before, paragraphs, where, after = ADDED[name]
    plan = addition(before, paragraphs, **where)
    assert alike(applied(before, plan.requests)) == alike(after)


def old_and_new(before, after, at, count):
    """What was there and what is new, when `count` paragraphs came at place `at`: kinds, lists, styles and looks,
    without positions."""
    def each_of(answer):
        return [(*each[:3], *each[5:]) if not each[2] else (*each[:2], len(each[2]), each[2][-2:], *each[5:])
                for each in shape(answer)]

    left, came = each_of(after), each_of(after)[at:at + count]
    del left[at:at + count]
    assert left == each_of(before)
    return came


STYLE_OF = {"body": "NORMAL_TEXT", **{f"heading {n}": f"HEADING_{n}" for n in range(1, 7)}, "bullet": "NORMAL_TEXT",
            "numbered": "NORMAL_TEXT"}
AROUND = one(
    paragraph(text("Head", **RED), style="HEADING_1", **SPACED),
    paragraph("Body ", text("text here", **FONT), **CENTRED),
    item(text("one", italic=True), level=1), "Plain", table([paragraph(text("cell", bold=True)), "d"]), "Last",
    lists=DASHES)
NEAREST = {"heading 1": ({**RED}, SPACED), "bullet": (ITALIC, indent(0))}


@pytest.mark.parametrize("style", de.STYLES)
@pytest.mark.parametrize("where, at, body", [
    ({"after_text": "Head"}, 1, (FONT, CENTRED)), ({"before_text": "Head"}, 0, (FONT, CENTRED)),
    ({"after_text": "Body"}, 2, (FONT, CENTRED)), ({"before_text": "Body"}, 1, (FONT, CENTRED)),
    ({"after_text": "one"}, 3, ({}, {})), ({"before_text": "one"}, 2, (FONT, CENTRED)),
    ({"after_text": "cell"}, 5, (BOLD, {})), ({"before_text": "cell"}, 4, (BOLD, {})),
    ({"at_end": True}, 7, ({}, {}))])
def test_each_style_at_each_place(style, where, at, body):
    plan = addition(AROUND, new(("New 👍", style)), **where)
    ((*_, kind, level, list_id, paragraph_style, looks),) = old_and_new(
        AROUND, applied(AROUND, plan.requests), at, 1)
    look, own = body if style == "body" else NEAREST.get(style, ({}, {}))
    joins = style == "bullet" and (where in ({"after_text": "one"}, {"before_text": "one"}, {"after_text": "Body"}))
    own = indent(1) if joins else indent(0) if style in ("bullet", "numbered") else own
    assert (kind, looks) == (style, [("New 👍", look)])
    assert (level, list_id) == ((1, "kix.a") if joins else (0, "kix.list-2" if style in ("bullet", "numbered") else ""))
    assert paragraph_style == {"namedStyleType": STYLE_OF[style], **own}


@pytest.mark.parametrize("style", de.STYLES)
@pytest.mark.parametrize("body", [[], [table(["c"])]])
def test_each_style_into_an_empty_end(style, body):
    before = one(*body, paragraph("", **CENTRED))
    after = dm.read(applied(before, addition(before, new(("New", style)), at_end=True).requests))
    last = after.paragraphs[-1]
    assert (len(after.paragraphs), last.text, last.kind) == (len(body) + 1, "New", style)
    assert last.style == {"namedStyleType": STYLE_OF[style], **(indent() if style in ("bullet", "numbered") else {})}


@pytest.mark.parametrize("one_side, other_side", [
    ({"after_text": "two"}, {"before_text": "Body after."}), ({"after_text": "Title"}, {"before_text": "A very bold"})])
def test_a_gap_named_from_either_side_is_the_same_gap(one_side, other_side):
    doc = dm.read(RECORDED["188"])
    for paragraphs in (new(("x", "bullet")), new(("x", "body")), new(("x", "heading 1"), ("y", "numbered"))):
        requests = de.plan_paragraphs(doc, paragraphs, **one_side).requests
        assert requests == de.plan_paragraphs(doc, paragraphs, **other_side).requests


@pytest.mark.parametrize("right", [item(text("two", italic=True)), clause("two")])
@pytest.mark.parametrize("paragraphs", [new(("x", "body")), new(("x", "body"), ("y", "bullet")), new(("x", "bullet")),
                                        new(("x", "heading 1")), new(("x", "heading 1"), ("y", "body"))])
def test_the_same_gap_between_neighbours_of_different_looks(paragraphs, right):
    before = one(paragraph(text("one", bold=True), **CENTRED), right, lists=MORE)
    requests = addition(before, paragraphs, after_text="one").requests
    assert requests == addition(before, paragraphs, before_text="two").requests


@pytest.mark.parametrize("number, where, at", [
    ("188", {"after_text": "two"}, 6), ("188", {"before_text": "Body after."}, 6), ("190", {"before_text": "one"}, 3)])
def test_a_new_bullet_beside_a_recorded_list_joins_it(number, where, at):
    before = RECORDED[number]
    after = applied(before, addition(before, new(("new", "bullet")), **where).requests)
    ((*_, kind, level, list_id, _, _),) = old_and_new(before, after, at, 1)
    assert (kind, level, list_id) == ("bullet", 0, "kix.rrhrp16satw9")


def after_the_break():
    """Recorded document 137, its last paragraph, right after the section break, given words."""
    answer = json.loads((FIXTURES / "docs_read_break.json").read_text())
    last = answer["content"]["tabs"][0]["documentTab"]["body"]["content"][-1]
    last["paragraph"]["elements"][0]["textRun"]["content"] = "Beyond\n"
    return numbered(answer)


@pytest.mark.parametrize("where, at", [({"before_text": "Beyond"}, 8), ({"after_text": "Beyond"}, 9),
                                       ({"after_text": "Before break"}, 8), ({"at_end": True}, 9)])
def test_an_addition_stays_on_its_side_of_a_section_break(where, at):
    before = after_the_break()
    after = applied(before, addition(before, new(("New", "body")), **where).requests)
    old_and_new(before, after, at, 1)
    content = after["content"]["tabs"][0]["documentTab"]["body"]["content"]
    (break_at,) = [index for index, each in enumerate(content) if index and "sectionBreak" in each]
    (new_at,) = [index for index, each in enumerate(content)
                 if each.get("paragraph", {}).get("elements", [{}])[0].get("textRun", {}).get("content") == "New\n"]
    assert (new_at > break_at) == (where != {"after_text": "Before break"})


def test_the_recorded_empty_end_after_a_break_is_filled():
    before = json.loads((FIXTURES / "docs_read_break.json").read_text())
    after = dm.read(applied(before, addition(before, new(("New", "body"), ("Two", "body")), at_end=True).requests))
    assert [each.text for each in after.paragraphs][-3:] == ["Before break", "New", "Two"]


def where_to(start, end, **more):
    return {"range": {"startIndex": start, "endIndex": end, "tabId": "t.0", **more}}


def test_the_requests_of_an_addition_with_lists():
    """All that one insertion needs, the new lists last and the last of them first."""
    before = one(item(text("one", bold=True)), "Text", lists=DASHES)
    plan = addition(before, new(("a", "bullet"), ("👍", "numbered"), ("", "body"), ("b", "bullet"), ("c", "bullet"),
                                ("d", "body")), after_text="one")
    plain = {"namedStyleType": "NORMAL_TEXT"}
    assert plan.requests == [
        {"insertText": {"location": {"index": 4, "tabId": "t.0"}, "text": "\na\n👍\n\nb\nc\nd"}},
        {"updateTextStyle": {**where_to(5, 6), "textStyle": BOLD, "fields": TS}},
        {"deleteParagraphBullets": where_to(7, 10)},
        {"updateParagraphStyle": {**where_to(7, 10), "paragraphStyle": plain, "fields": PS}},
        {"updateTextStyle": {**where_to(7, 9), "textStyle": {}, "fields": TS}},
        {"deleteParagraphBullets": where_to(10, 11)},
        {"updateParagraphStyle": {**where_to(10, 11), "paragraphStyle": plain, "fields": PS}},
        {"deleteParagraphBullets": where_to(11, 15)},
        {"updateParagraphStyle": {**where_to(11, 15), "paragraphStyle": {**plain, **indent()}, "fields": PS}},
        {"updateTextStyle": {**where_to(11, 14), "textStyle": BOLD, "fields": TS}},
        {"deleteParagraphBullets": where_to(15, 17)},
        {"updateParagraphStyle": {**where_to(15, 17), "paragraphStyle": plain, "fields": PS}},
        {"updateTextStyle": {**where_to(15, 16), "textStyle": {}, "fields": TS}},
        {"createParagraphBullets": {**where_to(11, 15), "bulletPreset": "BULLET_DISC_CIRCLE_SQUARE"}},
        {"createParagraphBullets": {**where_to(7, 10), "bulletPreset": "NUMBERED_DECIMAL_ALPHA_ROMAN"}}]


# --- as a suggestion: no paragraph leaves a list for one of its own on a line end that is not new (issue #38) ---
# Measured 2026-12-26: sent as a suggestion, deleteParagraphBullets and createParagraphBullets on a paragraph whose
# line end was already there came back from Google as one suggestion or as two, for the same requests; of two, the
# one accepted first wins, so the paragraph ended as a plain one when "remove from list" was accepted first. A
# suggested plan is the direct plan, with a spare empty paragraph on that line end where the direct plan has both.

def on_old_line_ends(before, plan):
    """The list requests that reach a paragraph whose line end the document already had, followed through the
    requests in their order: text put in at or before a line end moves it on."""
    ends = [each.end - 1 for each in dm.read(before).paragraphs]
    reached = []
    for request in plan.requests:
        ((kind, inner),) = request.items()
        if kind == "insertText":
            ends = [end + len(inner["text"]) if end >= inner["location"]["index"] else end for end in ends]
        elif kind.endswith("ParagraphBullets") and any(
                inner["range"]["startIndex"] <= end < inner["range"]["endIndex"] for end in ends):
            reached.append(kind)
    return reached


def spare_note(words):
    return de.SPARE.format(text=f'"{words}"')


def has_spare(plan) -> bool:
    return "An empty paragraph follows" in plan.result.get("note", "")


def without_spare(plan):
    """The requests with the spare paragraph taken out again, and where it stood: the line end added to the text, and
    the two requests that make the paragraph after it a plain one in no list."""
    requests = copy.deepcopy(plan.requests)
    plain = {"paragraphStyle": {"namedStyleType": "NORMAL_TEXT"}, "fields": PS}
    for at in reversed(range(len(requests) - 1)):
        where = requests[at].get("deleteParagraphBullets", {}).get("range")
        styled = requests[at + 1].get("updateParagraphStyle", {})
        if where and where["endIndex"] == where["startIndex"] + 1 and styled == {"range": where, **plain}:
            (text,) = [request["insertText"] for request in requests[:at] if "insertText" in request
                       and request["insertText"]["location"]["index"] + len(request["insertText"]["text"])
                       == where["startIndex"] and request["insertText"]["text"].endswith("\n")]
            text["text"] = text["text"][:-1]
            return requests[:at] + requests[at + 2:], where["startIndex"]
    raise AssertionError("no spare paragraph in the plan")


def as_direct(before, paragraphs, suggested, **where):
    """Holds a suggested plan to the direct one: the same requests, but for the spare paragraph where the direct plan
    takes a paragraph out of a list and into another on an old line end; and never both on one as a suggestion."""
    direct = addition(before, paragraphs, **where)
    both = {"deleteParagraphBullets", "createParagraphBullets"}
    assert set(on_old_line_ends(before, suggested)) != both
    assert has_spare(suggested) == (set(on_old_line_ends(before, direct)) == both)
    assert "An empty paragraph follows" not in direct.result.get("note", "")
    if not has_spare(suggested):
        assert suggested.requests == direct.requests and suggested.result == direct.result
        return None
    requests, spare = without_spare(suggested)
    assert requests == direct.requests
    assert suggested.result == {**direct.result, "note": " ".join(filter(None, (
        suggested.result["note"].split(" The headings like ")[0], direct.result.get("note"))))}
    after = dm.read(applied(before, suggested.requests)).paragraphs
    (empty,) = [each for each in after if each.start == spare]
    assert (empty.text, empty.kind, empty.list_id, empty.image_beside) == ("", "body", "", False)
    rest = [(each.text, each.kind, each.level, each.list_id, each.image_beside) for each in after if each is not empty]
    assert rest == [(each.text, each.kind, each.level, each.list_id, each.image_beside)
                    for each in dm.read(applied(before, direct.requests)).paragraphs]
    return after[after.index(empty) - 1].text


CARRIERS = {"text": lambda: paragraph("Here"), "bullet": lambda: item("Here"),
            "nested number": lambda: item("Here", list_id="kix.n", level=1), "clause": lambda: clause("Here"),
            "bulleted heading": lambda: item("Here", style="HEADING_1"), "empty item": lambda: item("")}
FOLLOWERS = {"nothing": [], "text": ["After"], "bullet": [item("After")], "clause": [clause("After")],
             "heading of another list": [item("After", style="HEADING_1", list_id="kix.b")],
             "with an image": [item("After", positioned=["kix.p"])], "table": [table(["cell"])],
             "suggested": [paragraph(text("new", inserted="s.1"), " text")]}
STYLES = ("body", "bullet", "numbered", "heading 1")


@pytest.mark.parametrize("carrier", CARRIERS)
@pytest.mark.parametrize("follower", FOLLOWERS)
def test_a_suggested_addition_is_the_direct_one_but_for_a_spare_paragraph(carrier, follower):
    """Every one, two or three styles, after each kind of paragraph, before each kind and at the end. Three review
    rounds found a way each in which a plan that hung the paragraphs elsewhere differed from the direct one."""
    before = one(clause("Head"), CARRIERS[carrier](), *FOLLOWERS[follower], lists=MORE)
    wheres = [{"at_end": True}] if carrier == "empty item" else [{"after_text": "Here"}]
    wheres += [{"before_text": "After"}] if "After" in str(FOLLOWERS[follower]) else []
    spares = 0
    for styles in (styles for count in (1, 2, 3) for styles in product(STYLES, repeat=count)):
        paragraphs = new(*((f"n{number}", style) for number, style in enumerate(styles)))
        for where in wheres:
            try:
                suggested = addition(before, paragraphs, suggest=True, **where)
            except de.DocRefused:
                continue
            last = as_direct(before, paragraphs, suggested, **where)
            assert "added directly" not in suggested.result.get("note", "")     # no pending suggestion beside an item
            spares += last is not None
            assert last is None or suggested.result["note"].startswith(spare_note(last)), (styles, where)
    assert spares or carrier in ("text", "empty item")       # an empty item is the carrier only at the very end


def test_the_requests_of_a_suggested_bullet_after_an_item_of_another_list():
    before = one(item("one", list_id="kix.n"), lists=MORE)
    plan = addition(before, new(("a", "bullet")), suggest=True, after_text="one")
    assert plan.requests == [
        {"insertText": {"location": {"index": 4, "tabId": "t.0"}, "text": "\na\n"}},
        {"deleteParagraphBullets": where_to(5, 7)},
        {"updateParagraphStyle": {**where_to(5, 7), "paragraphStyle": {"namedStyleType": "NORMAL_TEXT"},
                                  "fields": PS}},
        {"updateTextStyle": {**where_to(5, 6), "textStyle": {}, "fields": TS}},
        {"deleteParagraphBullets": where_to(7, 8)},
        {"updateParagraphStyle": {**where_to(7, 8), "paragraphStyle": {"namedStyleType": "NORMAL_TEXT"},
                                  "fields": PS}},
        {"createParagraphBullets": {**where_to(5, 7), "bulletPreset": "BULLET_DISC_CIRCLE_SQUARE"}}]
    assert plan.result == {"added": 1, "where": 'after "one"', "note": spare_note("a")}
    assert on_old_line_ends(before, plan) == ["deleteParagraphBullets"]
    direct = addition(before, new(("a", "bullet")), after_text="one")
    assert on_old_line_ends(before, direct) == ["deleteParagraphBullets", "createParagraphBullets"]
    assert "note" not in direct.result


def test_the_spare_note_says_what_is_true_of_every_case_measured():
    """No count of suggestions (Google made one of some additions with a spare paragraph and two of others), and not
    that the paragraph starts its list (the second of two bullets does not). What to do with it afterwards was measured
    on 2026-12-26: that one deletion left the new item in its list in the middle of a list, before a table, at the end
    of the document and at the end of a table cell; the empty paragraph's own line end Google refuses to delete in the
    last three."""
    assert spare_note("B") == ('An empty paragraph follows "B". It takes the line end that was there: on that one, a'
                               " suggested paragraph that leaves one list for another can end with no list once"
                               " accepted. Leave it until the suggestions are accepted. It can go then: with"
                               " update_doc, deleteContentRange from the position before its start to its start (the"
                               " line end of the paragraph it follows, which keeps its list; measured in the body"
                               " and in a table cell).")


@pytest.mark.parametrize("paragraphs", [
    new(("a", "bullet")), new(("a", "bullet"), ("b", "bullet")), new(("x", "body"), ("a", "bullet")),
    new(("Two", "heading 1"), ("first", "numbered")), new(("n", "numbered"), ("a", "bullet"))])
@pytest.mark.parametrize("before, where", [
    (one(clause("One"), item("x", list_id="kix.n", level=1), lists=MORE), {"after_text": "x"}),
    (one(clause("One"), item("x", list_id="kix.n", level=1), table(["cell"]), lists=MORE), {"after_text": "x"}),
    (one(table([item("x", list_id="kix.n", level=1)]), lists=MORE), {"after_text": "x"}),
    (one(clause("One"), item("x", list_id="kix.n", level=1), lists=MORE), {"at_end": True}),
    (one(clause("One"), item("x", list_id="kix.n", level=1), "Later", lists=MORE), {"after_text": "x"}),
    (one(clause("One"), item("x", list_id="kix.n", level=1), "Later", lists=MORE), {"before_text": "Later"})])
def test_suggested_a_spare_paragraph_takes_the_old_line_end_wherever_the_place_is(before, where, paragraphs):
    """At the end of the document or of a cell, before a table, and before another paragraph alike."""
    suggested = addition(before, paragraphs, suggest=True, **where)
    assert as_direct(before, paragraphs, suggested, **where) == paragraphs[-1]["text"]
    assert on_old_line_ends(before, suggested) == ["deleteParagraphBullets"]
    assert spare_note(paragraphs[-1]["text"]) in suggested.result["note"]


def test_the_spare_note_comes_before_the_one_about_a_heading_without_its_number():
    before = one(clause("One"), item("x", list_id="kix.n", level=1), table(["cell"]), lists=MORE)
    note = addition(before, new(("Two", "heading 1"), ("first", "numbered")), suggest=True,
                    after_text="x").result["note"]
    assert note.startswith(spare_note("first") + " The headings like it are numbered by a list")
    assert '"Two" has no number' in note


def test_suggested_into_an_empty_item_at_the_end_a_spare_paragraph_takes_its_line_end():
    before = one("Text", item(""), lists=DASHES)
    plan = addition(before, new(("a", "numbered")), suggest=True, at_end=True)
    assert plan.requests[0] == {"insertText": {"location": {"index": 6, "tabId": "t.0"}, "text": "a\n"}}
    assert as_direct(before, new(("a", "numbered")), plan, at_end=True) == "a"
    assert [(each.text, each.kind, bool(each.list_id)) for each in dm.read(applied(before, plan.requests)).paragraphs] == [
        ("Text", "body", False), ("a", "numbered", True), ("", "body", False)]


@pytest.mark.parametrize("before, paragraphs, where", [
    # an item of the carrier's own kind stays in its list
    (one(item("one"), item("sub", level=1), "Text", lists=DASHES), new(("two", "bullet")), {"after_text": "one"}),
    (one(item("one"), lists=DASHES), new(("two", "bullet"), ("three", "bullet")), {"after_text": "one"}),
    # a paragraph that only leaves the list
    (one(item("one"), lists=DASHES), new(("x", "body")), {"after_text": "one"}),
    (one(item("one"), lists=DASHES), new(("a", "numbered"), ("Head", "heading 1")), {"after_text": "one"}),
    # a carrier in no list
    (one("Text"), new(("a", "bullet")), {"after_text": "Text"}),
    (one("Text", "More"), new(("x", "body"), ("a", "numbered")), {"after_text": "Text"}),
    # the last of them on the paragraph after the gap, whose line end stays its own
    (one(item("one", list_id="kix.n"), item("two"), lists=MORE), new(("x", "body"), ("a", "bullet")),
     {"after_text": "one"})])
def test_suggested_what_makes_no_second_list_step_on_an_old_line_end_is_planned_as_it_is_directly(
        before, paragraphs, where):
    suggested = addition(before, paragraphs, suggest=True, **where)
    assert as_direct(before, paragraphs, suggested, **where) is None and not has_spare(suggested)


@pytest.mark.parametrize("before, paragraphs", [
    # Astra, round 1: only one of two headings can have a number, and which one must not change
    (one(clause("Left"), clause("Right", heading=2, level=1), lists=MORE),
     new(("Second", "heading 2"), ("First", "heading 1"), ("Item", "bullet"))),
    # Astra, round 1: an image beside the next paragraph's text stays with it
    (one(item("Left"), paragraph("Right", positioned=["kix.p"]), lists=MORE), new(("a", "numbered"))),
    # Astra, round 2: a new number does not join the list that numbers the headings
    (one(item("Left", list_id="kix.n"), "Right", clause("Next"), lists=MORE),
     new(("A", "heading 1"), ("B", "numbered"))),
    # Astra, round 3: a new heading keeps the list that numbers it, and a heading its bullet
    (one(clause("Left"), item("Right", style="HEADING_1", list_id="kix.b"), clause("Next"), lists=MORE),
     new(("A", "heading 1"), ("B", "numbered"))),
    (one(item("Left", style="HEADING_1"), "Right", lists=MORE), new(("A", "heading 1"), ("B", "numbered")))])
def test_suggested_the_cases_three_review_rounds_found_are_the_direct_plan_and_a_spare_paragraph(before, paragraphs):
    suggested = addition(before, paragraphs, suggest=True, after_text="Left")
    assert as_direct(before, paragraphs, suggested, after_text="Left") == paragraphs[-1]["text"]


def test_the_spare_note_names_the_paragraph_it_follows_when_others_come_after_it():
    """Astra, round 2: with the last new one on the paragraph after the gap, the empty one is not after them all."""
    before = one(clause("Left"), item("Right", positioned=["kix.p"]), lists=MORE)
    paragraphs = new(("A", "heading 1"), ("B", "numbered"), ("C", "bullet"))
    plan = addition(before, paragraphs, suggest=True, after_text="Left")
    assert as_direct(before, paragraphs, plan, after_text="Left") == "B"
    assert [each.text for each in dm.read(applied(before, plan.requests)).paragraphs] == [
        "Left", "A", "B", "", "C", "Right"]
    assert plan.result["note"].startswith(spare_note("B"))


def test_suggested_beside_a_pending_suggestion_the_cut_is_the_one_it_was_and_the_spare_paragraph_is_added():
    """Astra, round 4: a direct plan lets the new number join the list of the item after the gap. A suggestion
    cannot hang on that item, whose start is a pending suggestion (Google would make the two one), so it was already
    planned on the item before, where it starts a list of its own. Only the spare paragraph is new there."""
    before = one(item("Old"), item(text("new", inserted="s.1"), "Next", list_id="kix.n", level=1), lists=MORE)
    direct = addition(before, new(("A", "numbered")), after_text="Old")
    assert [request["insertText"]["text"] for request in direct.requests if "insertText" in request] == ["A\n"]
    plan = addition(before, new(("A", "numbered")), suggest=True, after_text="Old")
    requests, _ = without_spare(plan)
    (inserted,) = [request["insertText"] for request in requests if "insertText" in request]
    assert inserted == {"location": {"index": 4, "tabId": "t.0"}, "text": "\nA"}
    assert on_old_line_ends(before, plan) == ["deleteParagraphBullets"]
    assert {"deleteParagraphBullets", "createParagraphBullets"} <= {kind for request in requests for kind in request}
    assert plan.result["note"] == apart_note("A", side="after") + " " + spare_note("A")
    assert "note" not in direct.result


def apart_note(*words, side):
    one_ = len(words) == 1
    return de.APART.format(names=", ".join(f'"{each}"' for each in words), side=side, they="it" if one_ else "they",
                           them="it" if one_ else "them", are="is" if one_ else "are",
                           they_get="it gets" if one_ else "they get")


def test_the_note_of_a_suggested_item_that_cannot_be_hung_where_a_direct_one_would_reads_so():
    """Issue #43, measured 2026-12-29: a bullet between a numbered item and a deeper one of the same list, a pending
    insertion at the end of the item before; a number added before the bullet. Directly it stays in the list of the
    item before. As a suggestion it is hung on the bullet and Google is asked a list for it."""
    before = one(item("Old", text(" new", inserted="s.1"), list_id="kix.n", level=1), item("Bullet"),
                 item("Next", list_id="kix.n", level=2), lists=MORE)
    direct = addition(before, new(("A", "numbered")), before_text="Bullet")
    assert "note" not in direct.result and not [r for r in direct.requests if "createParagraphBullets" in r]
    plan = addition(before, new(("A", "numbered")), suggest=True, before_text="Bullet")
    assert [r["createParagraphBullets"]["bulletPreset"] for r in plan.requests if "createParagraphBullets" in r] == [
        "NUMBERED_DECIMAL_ALPHA_ROMAN"]
    assert plan.result["note"] == (
        '"A": added directly, it would stay in the list of the paragraph before the place. As a suggestion it cannot be'
        " hung on that paragraph, where the new text would stand right beside a suggestion somebody still has to accept"
        " or reject (beside a pending insertion or deletion Google makes one suggestion of the two), so it gets a list"
        " made for it. Measured: Google put such a list into the list right before it where that was Docs' own list of"
        " the kind asked for (numbers as 1., a., i.; bullets as ●, ○, ■), and left it a list of its own after a list"
        " of the other kind and after a list from a Word file numbered 1., 1.1. If it must be in that list and is not,"
        " reject this whole addition of yours and suggest it again once that suggestion is settled, which is done only"
        " if it is due to be settled; otherwise leave it and say so.")
    assert plan.result["note"] == apart_note("A", side="before")


def test_only_the_items_a_direct_addition_would_keep_in_the_list_beside_the_pending_suggestion_are_named():
    before = one(item("Old"), item(text("new", inserted="s.1"), "Next", list_id="kix.n", level=1), lists=MORE)
    paragraphs = new(("a", "bullet"), ("x", "body"), ("b", "numbered"), ("c", "numbered"))
    assert "note" not in addition(before, paragraphs, after_text="Old").result
    plan = addition(before, paragraphs, suggest=True, after_text="Old")
    assert plan.result["note"] == apart_note("b", "c", side="after") + " " + spare_note("c")
    assert '"b", "c": added directly, they would stay' in plan.result["note"]
    assert "so they get a list made for them" in plan.result["note"]
    assert "If they must be in that list and are not" in plan.result["note"]


@pytest.mark.parametrize("body, where", [
    # an item of the new one's kind on both sides: it stays in a list either way, the one or the other
    ([item("Old", list_id="kix.n"), item(text("new", inserted="s.1"), "Next", list_id="kix.n", level=1)],
     {"after_text": "Old"}),
    ([item("Old", text(" new", inserted="s.1"), list_id="kix.n"), item("Next", list_id="kix.n", level=1)],
     {"before_text": "Next"}),
    # the paragraph beside the pending suggestion is not of the new one's kind: a direct addition keeps it nowhere
    ([item("Old"), paragraph(text("new", inserted="s.1"), " text")], {"after_text": "Old"}),
    ([paragraph("Old", text(" new", inserted="s.1")), item("Next")], {"before_text": "Next"}),
    # no pending suggestion beside the place
    ([item("Old"), item("Next", list_id="kix.n", level=1)], {"after_text": "Old"})])
def test_a_suggested_item_that_stays_in_a_list_as_a_direct_one_does_or_in_none_gets_no_such_note(body, where):
    plan = addition(one(*body, lists=MORE), new(("A", "numbered")), suggest=True, **where)
    assert "added directly" not in plan.result.get("note", "")


def test_more_such_items_than_a_note_names_are_counted():
    before = one(item("Old"), item(text("new", inserted="s.1"), "Next", list_id="kix.n", level=1), lists=MORE)
    plan = addition(before, new(*((f"n{number}", "numbered") for number in range(12))), suggest=True, after_text="Old")
    assert plan.result["note"].startswith(", ".join(f'"n{number}"' for number in range(10)) + ", and 2 more: added")


def test_suggested_when_the_paragraph_after_the_gap_is_beside_a_pending_suggestion_the_spare_one_is_used_too():
    before = one(item("one"), paragraph(text("new", inserted="s.1"), " text"), lists=DASHES)
    plan = addition(before, new(("a", "numbered")), suggest=True, after_text="one")
    (inserted,) = [request["insertText"] for request in plan.requests if "insertText" in request]
    assert inserted == {"location": {"index": 4, "tabId": "t.0"}, "text": "\na\n"}
    assert plan.result["note"] == spare_note("a")


@pytest.mark.parametrize("before, where, first", [
    (one(clause("One"), lists=MORE), {"after_text": "One"}, "NESTED"),
    (one(clause("One"), lists={"kix.n": nested()}), {"after_text": "One"}, "ALPHA_ROMAN"),
    (one(clause("One"), lists={"kix.n": bullets()}), {"after_text": "One"}, "ALPHA_ROMAN"),
    (one(clause("One"), "Text", lists=MORE), {"after_text": "Text"}, "ALPHA_ROMAN"),
    (one("Text", clause("One"), lists=MORE), {"before_text": "One"}, "ALPHA_ROMAN"),
    (one(item("one", list_id="kix.c"), lists={"kix.c": checks()}), {"after_text": "one"}, "ALPHA_ROMAN"),
    (one(paragraph("One", style="HEADING_1")), {"after_text": "One"}, "ALPHA_ROMAN")])
def test_only_numbers_right_after_a_numbered_heading_get_the_other_preset(before, where, first):
    plan = addition(before, new(("a", "numbered"), ("x", "body"), ("b", "numbered")), **where)
    found = [request["createParagraphBullets"]["bulletPreset"] for request in plan.requests
             if "createParagraphBullets" in request]
    assert found == ["NUMBERED_DECIMAL_ALPHA_ROMAN", f"NUMBERED_DECIMAL_{first}"]        # the last one first


def test_an_addition_in_a_footer_names_it_and_one_in_a_tab_names_that():
    before = made(tab("t.0", "One", "x"), tab("t.1", "Two", "x", footers={"kix.f": ["foot"]}))
    place = {"tabId": "t.1", "segmentId": "kix.f"}
    assert addition(before, new(("N", "body")), before_text="foot").requests == [
        {"insertText": {"location": {"index": 0, **place}, "text": "N\n"}},
        {"updateParagraphStyle": {"range": {"startIndex": 0, "endIndex": 2, **place},
                                  "paragraphStyle": {"namedStyleType": "NORMAL_TEXT"}, "fields": PS}},
        {"updateTextStyle": {"range": {"startIndex": 0, "endIndex": 1, **place}, "textStyle": {}, "fields": TS}}]
    for where in ({"at_end": True}, {"after_text": "x"}):
        after = dm.read(applied(before, addition(before, new(("N", "body")), tab="t.1", **where).requests))
        assert [(each.tab, each.text) for each in after.paragraphs] == [
            ("t.0", "x"), ("t.1", "x"), ("t.1", "N"), ("t.1", "foot")]


@pytest.mark.parametrize("body, where", [
    # the carrier before the others
    ([paragraph(text("a", bold=True)), paragraph(text("two", italic=True)), paragraph(text("b", **RED))], "two"),
    # the nearer one to the place, after the carrier
    ([paragraph(text("a", bold=True)), paragraph("two", style="TITLE"), paragraph(text("b", italic=True))], "two"),
    # an equal distance: the one before
    ([paragraph(text("a", italic=True)), paragraph("two", style="TITLE"), paragraph("x", style="TITLE"),
      paragraph(text("b", **RED))], "two"),
    # the nearer one, after it
    ([paragraph(text("a", bold=True)), paragraph("x", style="TITLE"), paragraph("two", style="TITLE"),
      paragraph(text("b", italic=True))], "two"),
    # the same cell before the body, and the body before another cell
    ([paragraph(text("a", bold=True)), table([cell(paragraph(text("c", italic=True)), paragraph("x", style="TITLE"),
                                                   paragraph("two", style="TITLE"))])], "two"),
    ([paragraph(text("a", italic=True)), table([paragraph(text("b", bold=True)), paragraph("two", style="TITLE")]),
      paragraph("z", style="TITLE")], "two"),
])
def test_the_model_is_the_nearest_of_its_kind(body, where):
    before = one(*body, "", headers={"kix.h": [paragraph(text("h", **RED))]})
    after = dm.read(applied(before, addition(before, new(("New", "body")), after_text=where).requests))
    (came,) = [each for each in after.paragraphs if each.text == "New"]
    assert {str(unit.style) for unit in came.units} == {str(ITALIC)}


def test_another_tab_has_no_part_in_it():
    """Neither as the end, nor as a neighbour whose positions fit, nor as an example."""
    before = made(tab("t.0", "One", "x", "y"),
                  tab("t.1", "Two", "zz.", item("one"), paragraph(text("Head", **RED), style="HEADING_1"),
                      lists=DASHES))
    places = {(each.tab, each.text): (each.start, each.end) for each in dm.read(before).paragraphs}
    assert places["t.0", "y"][1] == places["t.1", "one"][0] == 5
    after = applied(before, addition(before, new(("a", "bullet")), after_text="y").requests)
    items = [(each.tab, each.text) for each in dm.read(after).paragraphs if each.list_id]
    assert items == [("t.0", "a"), ("t.1", "one")]
    after = dm.read(applied(before, addition(before, new(("Head 2", "heading 1")), at_end=True, tab="t.0").requests))
    assert [(each.tab, each.text) for each in after.paragraphs][:3] == [("t.0", "x"), ("t.0", "y"), ("t.0", "Head 2")]
    assert after.paragraphs[2].units[0].style == {}


def test_where_the_paragraphs_went():
    before = one("First things", paragraph("x " * 60, person("Jo")), "Last")
    two = made(tab("t.0", "One", "x"), tab("t.1", "Two", "y"))
    paragraphs = new(("a", "body"), ("b", "body"))
    for where, words in (({"after_text": "First"}, 'after "First things"'),
                         ({"before_text": "x ⟦person: Jo⟧"}, f'before "{("x " * 60)[:79]}…"'),
                         ({"at_end": True}, "at the end of the document")):
        assert addition(before, paragraphs, **where).result == {"added": 2, "where": words}
    assert addition(two, paragraphs, at_end=True, tab="t.1").result["where"] == 'at the end of tab "Two"'


NO_NUMBER = "numbered by a list, which Google's tools cannot put a new heading into here:"


def test_a_heading_left_without_a_number_is_said():
    before = one(clause("One"), "Text", paragraph("Plain", style="HEADING_2"), lists=MORE)

    def note(*pairs):
        return addition(before, new(*pairs), after_text="Text").result.get("note")

    assert note(("Two", "heading 1"), ("x", "body")) == f'The headings like it are {NO_NUMBER} "Two" has no number.'
    assert note(("Two", "heading 1"), ("x" * 90, "heading 1")) == (
        f'The headings like them are {NO_NUMBER} "Two", "{"x" * 79}…" have no number.')
    assert note(*[("N", "heading 1")] * 12).endswith(f'{NO_NUMBER} "' + '", "'.join("N" * 10)
                                                     + '", and 2 more have no number.')
    assert note(("a", "heading 2"), ("b", "heading 3"), ("c", "numbered"), ("d", "body")) is None
    assert note((f"a{BREAK}b", "heading 1")).endswith(f'"a{BREAK}b" has no number.')
    assert note(("Two", "heading 1"), ("x", "body"), ("b", "bullet")).endswith('"Two" has no number.')
    clauses = new(("Two", "heading 1"), ("x", "body"), ("Three", "heading 1"))
    assert "note" not in addition(before, clauses, after_text="One").result
    assert "note" not in addition(before, clauses, before_text="One").result
    other = one(clause("One"), "Text", clause("Sub", heading=2, level=1), lists=MORE)
    assert addition(other, new(("a", "heading 1"), ("b", "heading 2")), after_text="Text").result["note"].endswith(
        '"a" has no number.')


def test_only_a_list_of_numbers_or_letters_numbers_headings():
    """A bullet or a check box beside a heading's words is no number to miss, and none that a new heading gets."""
    def heading(words, list_id):
        return item(words, list_id=list_id, style="HEADING_1")

    lists = {**MORE, "kix.c": checks()}
    for list_id in ("kix.a", "kix.c"):
        alone = one(heading("One", list_id), "Text", lists=lists)
        assert "note" not in addition(alone, new(("Two", "heading 1")), after_text="Text").result
        both = one(heading("One", list_id), heading("Two", "kix.n"), "Text", heading("Last", list_id), lists=lists)
        for where in ({"after_text": "One"}, {"before_text": "Two"}):
            plan = addition(both, new(("New", "heading 1")), **where)
            assert [each.list_id for each in dm.read(applied(both, plan.requests)).paragraphs] == [
                list_id, "kix.n", "kix.n", "", list_id]
            assert "note" not in plan.result
        plan = addition(both, new(("New", "heading 1")), after_text="Last")
        assert plan.result["note"].endswith('"New" has no number.')


def test_a_heading_without_a_number_near_the_place_does_not_silence_the_note():
    """As in recording 270, where the nearest heading of the kind had none."""
    before = one(clause("One"), "Text", paragraph("Plain", style="HEADING_1"), "More", lists=MORE)
    for where in ({"after_text": "Text"}, {"after_text": "Plain"}, {"at_end": True}):
        assert addition(before, new(("Two", "heading 1")), **where).result["note"].endswith('"Two" has no number.')
    tabs = made(tab("t.0", "One", clause("One"), lists=MORE), tab("t.1", "Two", paragraph("Plain", style="HEADING_1")))
    assert "note" not in addition(tabs, new(("Two", "heading 1")), at_end=True, tab="t.1").result


def test_the_note_names_only_the_headings_that_cannot_be_numbered():
    """As many as can be get a number, and the note has the others in the order of the document."""
    before = one(clause("One"), clause("Sub", heading=2, level=1), lists=MORE)
    paragraphs = new(("a", "heading 2"), ("b", "heading 1"), ("c", "heading 1"), ("d", "heading 2"), ("e", "heading 2"),
                     ("f", "heading 1"))
    plan = addition(before, paragraphs, after_text="One")
    assert [each.text for each in dm.read(applied(before, plan.requests)).paragraphs if each.list_id] == [
        "One", "b", "c", "d", "e", "Sub"]
    assert plan.result["note"].endswith('"a", "f" have no number.')


CLAUSE = new(("Liability", "heading 2"), ("Text of liability.", "body"))


@pytest.mark.parametrize("where", [{"after_text": "Text of price."}, {"before_text": "Term"}])
def test_a_clause_between_numbered_clauses_is_as_google_numbered_one(where):
    """Recordings 279 to 281: text put in at the start of a numbered heading is in its list."""
    plan = addition(RECORDED["279"], CLAUSE, **where)
    assert plan.requests[0] == RECORDED["280"][0]
    assert recorded_shape(applied(RECORDED["279"], plan.requests)) == recorded_shape(RECORDED["281"])
    assert "note" not in plan.result


@pytest.mark.parametrize("before, paragraphs, where, after", [
    ("320", new(("nested a", "numbered"), ("nested b", "numbered")), {"after_text": "Price"}, "322"),
    ("322", new(("Liability", "heading 2"), ("under new a", "numbered"), ("under new b", "numbered")),
     {"before_text": "Term"}, "324")])
def test_numbers_under_a_numbered_heading_are_as_google_made_them(before, paragraphs, where, after):
    """Recordings 320 to 324: with the other preset they are a list of their own."""
    plan = addition(RECORDED[before], paragraphs, **where)
    assert recorded_shape(applied(RECORDED[before], plan.requests)) == recorded_shape(RECORDED[after])


def test_a_clause_after_the_last_numbered_one_has_no_number():
    plan = addition(RECORDED["279"], CLAUSE, after_text="Last para.")
    _, _, _, heading, body, *_ = dm.read(applied(RECORDED["279"], plan.requests)).paragraphs[3:]
    assert (heading.text, heading.kind, heading.list_id, body.text) == (
        "Liability", "heading 2", "", "Text of liability.")
    assert '"Liability" has no number.' in plan.result["note"]


def test_the_heading_a_clause_is_put_before_stays_as_it_is():
    """Its line end too, which may look like none of its words."""
    heading = item(text("Two", bold=True), text("\n", italic=True), list_id="kix.n", style="HEADING_1", **CENTRED)
    before = one("Text", heading, lists=MORE)
    after = applied(before, addition(before, new(("One", "heading 1"), ("a", "body")), before_text="Two").requests)

    def last(answer):
        made = answer["content"]["tabs"][0]["documentTab"]["body"]["content"][-1]["paragraph"]
        return {**made, "elements": [each["textRun"] for each in made["elements"]]}

    assert last(after) == last(before)


WHERE = "Say where: one of after_text, before_text or at_end."
END = {"at_end": True}
REFUSED_ADDITIONS = {
    "no place": (["x"], new(("a", "body")), {}, WHERE),
    "two places": (["x"], new(("a", "body")), {"after_text": "x", "at_end": True}, WHERE),
    "two texts": (["x"], new(("a", "body")), {"after_text": "x", "before_text": "x"}, WHERE),
    "no paragraphs": (["x"], [], END, "Give 1 to 100 paragraphs."),
    "too many": (["x"], new(("a", "body")) * 101, END, "Give 1 to 100 paragraphs."),
    "a line break": (["x"], new(("a", "body"), ("b\nc", "body")), END,
                     "Paragraph 2: there is a line break in it; give one entry per paragraph."),
    "a character Google leaves out": (
        ["x"], new(("a", "body")), END,
        "Paragraph 1: Google leaves out this character without a word: U+F0A3. Use an ordinary one."),
    "a tab before a list item": (["x"], new(("\ta", "bullet")), END,
                                 "Paragraph 1: it starts with a tab; Google would make it a level."),
    "another style": (["x"], new(("a", "title")), END,
                      'Paragraph 1: there is no style "title" here. The styles: body, heading 1, heading 2, heading 3,'
                      " heading 4, heading 5, heading 6, bullet, numbered."),
    "a text that is not there": (
        ["x"], new(("a", "body")), {"after_text": "y"},
        '"y" is not in the document as read_doc lists it. Text copied from read_file_content can carry Markdown'
        " signs."),
    "a text that is there twice": (
        ["x", "x y"], new(("a", "body")), {"before_text": "x"},
        '"x" occurs 2 times:\n- "x"\n- "x y"\nGive more of the words around it; where there are no more words, use'
        " update_doc with the position read_doc gives."),
    "a tab that is not there": (["x"], new(("a", "body")), {**END, "tab": "t.9"},
                                'The document has no tab "t.9". Its tabs: "Tab 1" (t.0).'),
    "two line ends in a suggestion": (
        [paragraph("x", text("\n", inserted="s.1")), paragraph("y", text("\n", inserted="s.2"))],
        new(("a", "body")), {"before_text": "y"},
        'The end of the paragraph "x⟦suggested insertion⟧⟦end of suggestion⟧", or its style or list, is in a suggestion'
        " somebody still has to accept or reject." + SETTLE_FIRST + "."),
    "a line end in a suggestion, at the end": (
        ["w", paragraph("x", text("\n", inserted="s.1"))], new(("a", "body")), END,
        'The end of the paragraph "x⟦suggested insertion⟧⟦end of suggestion⟧", or its style or list, is in a suggestion'
        " somebody still has to accept or reject." + SETTLE_FIRST + "."),
    "a line end in a suggestion, before a table": (
        [paragraph("x", text("\n", inserted="s.1")), table(["c"])], new(("a", "body")), {"after_text": "x"},
        'The end of the paragraph "x⟦suggested insertion⟧⟦end of suggestion⟧", or its style or list, is in a suggestion'
        " somebody still has to accept or reject." + SETTLE_FIRST + "."),
}


@pytest.mark.parametrize("name", REFUSED_ADDITIONS)
def test_an_addition_that_is_refused(name):
    body, paragraphs, where, words = REFUSED_ADDITIONS[name]
    with pytest.raises(de.DocRefused) as refused:
        de.plan_paragraphs(dm.read(one(*body)), paragraphs, **where)
    assert str(refused.value) == words


def test_at_the_end_of_which_tab():
    doc = dm.read(made(tab("t.0", "One", "x"), tab("t.1", "Two", "x")))
    with pytest.raises(de.DocRefused) as refused:
        de.plan_paragraphs(doc, new(("a", "body")), at_end=True)
    assert str(refused.value) == 'The document has several tabs; name the one to add to: "One" (t.0), "Two" (t.1).'


def test_an_empty_paragraph_added_after_an_empty_one_is_added():
    before = one("x", "")
    for paragraphs, texts in (([("", "body")], ["x", "", ""]), ([("", "body"), ("a", "body")], ["x", "", "", "a"]),
                              ([("a", "body"), ("", "body")], ["x", "a", ""])):
        after = applied(before, addition(before, new(*paragraphs), **END).requests)
        assert [each.text for each in dm.read(after).paragraphs] == texts
    after = applied(before, de.plan_image(dm.read(before), PICTURE, **END).requests)
    assert [each.text for each in dm.read(after).paragraphs] == ["x", "⟦image kix.image-1⟧"]


def test_a_heading_beside_an_item_of_the_headings_list_gets_its_number():
    """320: "joined a" and "joined b" are numbered items of the list and the level that number the headings."""
    before = RECORDED["320"]
    scope = dm.read(before).paragraphs[0]
    for paragraphs, where, order in (
            ([("Duty", "heading 2"), ("a", "body")], {"after_text": "joined b"}, ["joined b", "Duty", "a"]),
            ([("a", "body"), ("Duty", "heading 2")], {"before_text": "joined a"}, ["Scope", "a", "Duty", "joined a"])):
        plan = addition(before, new(*paragraphs), **where)
        assert "note" not in plan.result
        after = dm.read(applied(before, plan.requests)).paragraphs
        at = [each.text for each in after].index(order[0])
        assert [each.text for each in after[at:at + len(order)]] == order
        (duty,) = [each for each in after if each.text == "Duty"]
        assert (duty.kind, duty.list_id, duty.level, duty.style.get("indentStart")) == (
            "heading 2", scope.list_id, scope.level, scope.style["indentStart"])
        assert [each.text for each in after if each.list_id == scope.list_id and each.text not in ("a", "Duty")] == [
            "Scope", "joined a", "joined b", "Price", "Term"]
    plan = addition(before, new(("Duty", "heading 3")), after_text="joined b")      # no heading 3 is numbered
    assert not [each for each in dm.read(applied(before, plan.requests)).paragraphs if each.text == "Duty"][0].list_id


def test_the_headings_of_another_tab_number_none_here():
    """A copied tab has its lists under the same IDs."""
    lists = {"kix.n": numbers()}
    before = made(tab("t.0", "One", item("Scope", list_id="kix.n", style="HEADING_2"), lists=lists),
                  tab("t.1", "Two", item("a", list_id="kix.n"), "x", lists=lists))
    after = applied(before, addition(before, new(("Duty", "heading 2")), after_text="a", tab="t.1").requests)
    assert [each.list_id for each in dm.read(after).paragraphs if each.text == "Duty"] == [""]


def test_numbers_right_under_such_a_heading_do_not_join_its_list():
    plan = addition(RECORDED["320"], new(("Duty", "heading 2"), ("a", "numbered")), after_text="joined b")
    after = {each.text: each.list_id for each in dm.read(applied(RECORDED["320"], plan.requests)).paragraphs}
    assert after["Duty"] == after["Scope"] != after["a"]


def test_at_the_end_after_an_item_of_the_headings_list():
    lists = {"kix.n": numbers()}
    before = one(item("Scope", list_id="kix.n", style="HEADING_2"), item("a", list_id="kix.n"), "", lists=lists)
    after = applied(before, addition(before, new(("Duty", "heading 2"), ("t", "body")), **END).requests)
    assert [(each.text, bool(each.list_id)) for each in dm.read(after).paragraphs] == [
        ("Scope", True), ("a", True), ("Duty", True), ("t", False), ("", False)]


def test_a_tab_matters_only_before_a_list_item():
    addition(one("w"), new(("\ta", "body"), ("b\tc", "bullet"), ("d\x0be", "body")), after_text="w")


def test_the_model_is_the_nearest_to_the_place_and_not_to_the_carrier():
    """172: an empty paragraph after a section break, then a bold one, before which the text goes."""
    before = one("plain", section_break(), "", paragraph(text("bold", bold=True), **CENTRED))
    after = dm.read(applied(before, addition(before, new(("a", "body")), before_text="bold").requests))
    (added,) = [each for each in after.paragraphs if each.text == "a"]
    assert runs(added.units) == [("a", BOLD)] and added.style["alignment"] == "CENTER"


@pytest.mark.parametrize("where", [END, {"at_index": 3}])
def test_an_empty_paragraph_with_a_suggested_end_takes_nothing(where):
    before = dm.read(one("x", paragraph("", text("\n", style_change=BOLD))))
    with pytest.raises(de.DocRefused, match='The end of the paragraph "", or its style or list, is in a suggestion'):
        de.plan_image(before, PICTURE, **where)


@pytest.mark.parametrize("key", ["suggestedParagraphStyleChanges", "suggestedBulletChanges"])
def test_an_image_at_the_position_of_an_empty_paragraph_with_a_suggested_style_or_list_is_planned(key):
    """The image goes into the paragraph: no line end is taken away and no paragraph is cut from it."""
    empty = paragraph("")
    empty["paragraph"][key] = {"s.9": {}}
    plan = de.plan_image(dm.read(one("x", empty)), PICTURE, at_index=3)
    assert plan.requests == [{"insertInlineImage": {"uri": PICTURE, "location": {"index": 3, "tabId": "t.0"}}}]


def test_a_change_in_a_pending_suggestion_names_the_tool_that_settles_it():
    before = one(paragraph(text("word", inserted="s.1"), text("\n", style_change=BOLD)))
    with pytest.raises(de.DocRefused) as refused:
        de.plan_paragraphs(dm.read(before), new(("a", "body")), at_end=True)
    for words in (refusal(before, change("word", "term")), str(refused.value)):
        assert "settle_doc_suggestions" in words and "read_doc with threads" in words


@pytest.fixture(params=["suggestedParagraphStyleChanges", "suggestedBulletChanges"])
def suggested_paragraph(request):
    line = paragraph("Whole line.")
    line["paragraph"][request.param] = {"s.9": {}}
    return line


def test_deleting_a_whole_paragraph_with_a_suggested_style_or_list_is_refused(suggested_paragraph):
    assert refusal(one(suggested_paragraph, "Next."), change("Whole line.", "")) == (
        f'Replacement 1: "Whole line.": {SUGGESTED}. Nothing was changed.')


def test_emptying_such_a_paragraph_at_the_end_of_the_body_keeps_its_line_end(suggested_paragraph):
    plan = checked_plan(one(suggested_paragraph), change("Whole line.", ""))
    assert plan.requests == [{"deleteContentRange": {"range": {"startIndex": 1, "endIndex": 12, "tabId": "t.0"}}}]


def test_adding_after_such_a_paragraph_at_the_end_of_the_body_is_refused(suggested_paragraph):
    with pytest.raises(de.DocRefused) as refused:
        de.plan_paragraphs(dm.read(one(suggested_paragraph)), new(("a", "body")), after_text="Whole line.")
    assert str(refused.value) == de.END_SUGGESTED.format(text='"Whole line."')


def test_adding_after_such_a_paragraph_is_carried_by_the_next_one(suggested_paragraph):
    plan = addition(one(suggested_paragraph, "Next."), new(("a", "body")), after_text="Whole line.")
    assert [r["insertText"]["location"]["index"] for r in plan.requests if "insertText" in r] == [13]
    for request in plan.requests:
        edit, = request.values()
        assert (edit["range"]["startIndex"] if "range" in edit else edit["location"]["index"]) >= 13


@pytest.mark.parametrize("planning", ["paragraphs", "image"])
@pytest.mark.parametrize("place", ["body", "cell", "header"])
def test_adding_before_such_a_paragraph_at_the_start_of_a_segment_or_cell_is_refused(suggested_paragraph, place,
                                                                                     planning):
    """Nothing stands before it to carry the addition, and cut from it the new paragraphs would take its suggested
    style or list over."""
    before = {"body": lambda: one(suggested_paragraph, "Next."),
              "cell": lambda: one("x", table([cell(suggested_paragraph, "Next.")])),
              "header": lambda: one("x", headers={"kix.h": [suggested_paragraph, "Next."]})}[place]()
    doc = dm.read(before)
    with pytest.raises(de.DocRefused) as refused:
        if planning == "paragraphs":
            de.plan_paragraphs(doc, new(("a", "body")), before_text="Whole line.")
        else:
            de.plan_image(doc, PICTURE, before_text="Whole line.")
    assert str(refused.value) == de.END_SUGGESTED.format(text='"Whole line."')


def test_a_replacement_inside_such_a_paragraph_that_keeps_its_end_is_planned(suggested_paragraph):
    before = one(suggested_paragraph, "Next.")
    plan = checked_plan(before, change("Whole", "Entire"))
    assert dm.read(applied(before, plan.requests)).paragraphs[0].text == "Entire line."


@pytest.mark.parametrize("old, new_text", [("Whole line.", "Whole line.\nMine"), ("line", "li\nne"),
                                           ("Whole", "Mine\nEntire")])
def test_a_replacement_that_splits_such_a_paragraph_is_refused(suggested_paragraph, old, new_text):
    """A line end put into it cuts a new paragraph, which takes the suggested style or list over."""
    assert refusal(one(suggested_paragraph, "Next."), change(old, new_text)) == (
        f'Replacement 1: "{old}": {SUGGESTED}. Nothing was changed.')


def test_the_same_split_of_a_paragraph_without_a_suggested_style_or_list_is_planned():
    before = one("Whole line.", "Next.")
    plan = checked_plan(before, change("Whole line.", "Whole line.\nMine"))
    assert [each.text for each in dm.read(applied(before, plan.requests)).paragraphs] == ["Whole line.", "Mine",
                                                                                          "Next."]


# Only taking its line end away, or cutting new paragraphs from it, would settle a paragraph's suggested style or list.
@pytest.fixture
def styled_and_suggested(suggested_paragraph):
    """A paragraph with a suggested style or list whose text ends in a suggested insertion, then one that begins with
    one."""
    suggested_paragraph["paragraph"]["elements"] = paragraph("Whole", text(" line", inserted="s.1"))["paragraph"][
        "elements"]
    return one(suggested_paragraph, paragraph(text("New", inserted="s.2"), " words."))


def test_a_change_at_the_end_of_such_a_paragraph_after_a_suggested_insertion_is_planned(styled_and_suggested):
    plan = checked_plan(styled_and_suggested, change(f"{INS} line{dm.END_OF_SUGGESTION}",
                                                    f"{INS} line{dm.END_OF_SUGGESTION}."))
    assert plan.requests[0]["insertText"] == {"location": {"index": 11, "tabId": "t.0"}, "text": "."}


def test_an_insertion_at_the_start_of_the_next_paragraph_is_planned(styled_and_suggested):
    plan = checked_plan(styled_and_suggested, change(f"{INS}New", f"Mine {INS}New"))
    assert plan.requests[0]["insertText"] == {"location": {"index": 12, "tabId": "t.0"}, "text": "Mine "}


@pytest.mark.parametrize("where", [{"after_text": "Whole"}, {"before_text": "words."}])
def test_adding_between_such_a_paragraph_and_one_that_begins_with_a_suggestion_is_planned(styled_and_suggested,
                                                                                         where):
    plan = addition(styled_and_suggested, new(("a", "body")), **where)
    assert [r["insertText"]["location"]["index"] for r in plan.requests if "insertText" in r] == [12]


def test_a_suggested_style_or_list_is_no_suggested_line_end_in_the_model(suggested_paragraph):
    first, = dm.read(one(suggested_paragraph)).paragraphs
    assert (first.end_suggested, first.style_suggested) == (False, True)


OPEN_END = [paragraph("x", text("\n", inserted="s.1"))]


@pytest.mark.parametrize("where", [{"after_text": "x"}, {"before_text": "y"}])
def test_beside_a_suggested_line_end_the_other_neighbour_is_used(where):
    before = one(*OPEN_END, paragraph(text("y", bold=True), **CENTRED))
    after = applied(before, addition(before, new(("a", "body")), **where).requests)
    assert shape(after) == shape(one(*OPEN_END, paragraph(text("a", bold=True), **CENTRED),
                                     paragraph(text("y", bold=True), **CENTRED)))
    after = applied(before, de.plan_image(dm.read(before), PICTURE, **where).requests)
    assert [each.text for each in dm.read(after).paragraphs][1:] == ["⟦image kix.image-1⟧", "y"]


ONE_INSERTION = [paragraph(text("First\n", inserted="s.1")), paragraph(text("Second", inserted="s.1"))]


@pytest.mark.parametrize("where", [{"after_text": "First"}, {"before_text": "Second"}])
def test_nothing_is_added_between_paragraphs_of_one_suggested_insertion(where):
    """The gap is inside the suggestion: the line end before it is suggested, and so is the text after it."""
    doc = dm.read(one(*ONE_INSERTION))
    for planning in (lambda: de.plan_paragraphs(doc, new(("a", "body")), **where),
                     lambda: de.plan_image(doc, PICTURE, **where)):
        with pytest.raises(de.DocRefused) as refused:
            planning()
        assert str(refused.value) == de.END_SUGGESTED.format(text=f'"{INS}First{dm.END_OF_SUGGESTION}"')


ENDS_IN_ONE, BEGINS_WITH_ONE = paragraph("Old", text(" new", inserted="s.1")), paragraph(text("New", inserted="s.2"),
                                                                                         " old.")


def test_suggested_paragraphs_are_not_hung_where_they_would_touch_a_pending_suggestion():
    """Measured on 2026-12-25 (issue #35): a paragraph suggested right after a pending insertion gets its ID. The
    other side of the gap carries them, where ordinary text stands on both sides."""
    for body, where, direct, suggested in (
            ([ENDS_IN_ONE, "Next."], {"after_text": "Old"}, 8, 9),
            (["First.", BEGINS_WITH_ONE], {"before_text": "old."}, 7, 7),
            ([paragraph("x", text("\n", inserted="s.1")), "", "z"], {"before_text": "z"}, 3, 4)):
        for suggest, index in ((False, direct), (True, suggested)):
            plan = addition(one(*body), new(("a", "body")), suggest=suggest, **where)
            assert [r["insertText"]["location"]["index"] for r in plan.requests if "insertText" in r] == [index]


@pytest.mark.parametrize("body, where", [
    (["x", ENDS_IN_ONE], {"after_text": "Old"}),
    (["x", ENDS_IN_ONE], END),
    ([BEGINS_WITH_ONE, "x"], {"before_text": "old."}),
    ([ENDS_IN_ONE, BEGINS_WITH_ONE], {"after_text": "Old"}),
    ([ENDS_IN_ONE, BEGINS_WITH_ONE], {"before_text": "old."}),
    ([paragraph("x", text("\n", inserted="s.1")), ""], END),         # into the empty last paragraph
])
def test_suggested_paragraphs_that_would_touch_a_pending_suggestion_on_either_carrier_are_refused(body, where):
    doc = dm.read(one(*body))
    with pytest.raises(de.DocRefused) as refused:
        de.plan_paragraphs(doc, new(("a", "body")), suggest=True, **where)
    assert str(refused.value) == "As a suggestion the new paragraphs would stand" + TOUCHES + "."
    assert de.plan_paragraphs(doc, new(("a", "body")), **where).requests


def test_an_item_is_not_put_into_a_list_whose_next_line_end_is_suggested():
    before = one("w", item("x", text("\n", inserted="s.1")), "y", lists=DASHES)
    after = applied(before, addition(before, new(("a", "body"), ("b", "bullet")), after_text="w").requests)
    assert alike(after) == alike(one("w", "a", item("b", list_id="new.1"), item("x", text("\n", inserted="s.1")), "y",
                                     lists=DASHES_AND_NEW))


# --- random documents and additions, against the rules stated a second time ---

RANDOM_LISTS = {"kix.a": ("bullet", bullets("-")), "kix.d": ("bullet", bullets("●○■")),
                "kix.n": ("numbered", numbers()), "kix.m": ("numbered", nested()), "kix.c": ("checklist", checks())}


class RandomPlaces:
    """A document as stretches of lines: a stretch is a list of neighbours, a line a dict that says all of it."""

    def __init__(self, seed):
        self.random = random.Random(seed)
        self.serial = 0
        self.clauses = self.random.random() < 0.4       # a document of numbered headings with something between them
        self.before, self.cells, self.after = self.stretch(0, 4), None, self.stretch(1, 4)
        self.between = self.random.choice(("table", "break", "contents"))
        if self.between == "table":
            self.cells = [self.stretch(1, 3) for _ in range(4)]
        self.before = self.before or [self.line()]
        self.foot = self.stretch(1, 3)
        if self.random.random() < 0.3:
            self.after[-1]["runs"] = []

    def line(self):
        self.serial += 1
        runs, shape_ = [], self.random.random()
        if shape_ > 0.1:
            looks = [self.random.choice((*LOOKS, FONT, RED)) for _ in range(self.random.randint(1, 3))]
            runs = [(f"n{self.serial}.", looks[0])] + [
                (self.random.choice(("ab", "👍", "long words ", "é")), look) for look in looks[1:]]
        kind = self.random.choice(("body", "body", "heading 1", "heading 3", "title", "list", "list", "list"))
        list_id, level = "", 0
        if self.clauses and self.random.random() < 0.5:
            kind = "list"
        own = self.random.choice(({}, SPACED, CENTRED, {"indentStart": {"magnitude": 7, "unit": "PT"}}))
        if kind == "list":
            list_id, level = self.random.choice(list(RANDOM_LISTS)), self.random.choice((0, 0, 1))
            kind, own = RANDOM_LISTS[list_id][0], {**own, **indent(level)}
            if self.random.random() < (0.8 if self.clauses else 0.2):
                kind = self.random.choice(("heading 1", "heading 1", "heading 3"))
        return {"runs": runs, "open": self.random.random() < 0.08, "kind": kind, "list": list_id, "level": level,
                "own": own,
                "direction": self.random.choice(("LEFT_TO_RIGHT", "RIGHT_TO_LEFT"))}

    def stretch(self, least, most):
        return [self.line() for _ in range(self.random.randint(least, most))]

    def stretches(self):
        """Every stretch in document order, and whether it is in the body itself."""
        return [(self.before, True), *((each, False) for each in self.cells or []), (self.after, True),
                (self.foot, False)]

    def made(self):
        def built(lines):
            return [paragraph(*(text(words, **look) for words, look in each["runs"]),
                              *([text("\n", inserted="s.1")] if each["open"] else []), list_id=each["list"],
                              level=each["level"], direction=each["direction"],
                              style={**STYLE_OF, "title": "TITLE"}.get(each["kind"], "NORMAL_TEXT"), **each["own"])
                    for each in lines]

        lists = {list_id: made_list for list_id, (_, made_list) in RANDOM_LISTS.items()}
        for stretch, _ in self.stretches():
            for each in stretch:
                if each["list"].startswith("new"):
                    lists[each["list"]] = bullets("●○■") if each["kind"] == "bullet" else numbers()
        between = {"break": section_break(), "contents": contents(paragraph("Contents")),
                   "table": table(*[[cell(*built(lines)) for lines in (self.cells or [])[at:at + 2]] for at in (0, 2)])
                   if self.cells else None}[self.between]
        return one(*built(self.before), between, *built(self.after), footers={"kix.f": built(self.foot)}, lists=lists)

    def place(self):
        """Where to add, in the tool's words, and as a stretch and the index in it; `None` for an empty last line."""
        named = [(stretch, at) for stretch, _ in self.stretches() for at, each in enumerate(stretch) if each["runs"]]
        if not named or self.random.random() < 0.2:
            return {"at_end": True}, self.after, len(self.after) if self.after[-1]["runs"] else None
        stretch, at = self.random.choice(named)
        side = self.random.choice(("after_text", "before_text"))
        return {side: stretch[at]["runs"][0][0]}, stretch, at + (side == "after_text")

    def paragraphs(self):
        favourites = self.random.sample(de.STYLES, 2) + ["bullet", "body", "heading 1"]
        return [(self.random.choice(("New", "", "👍 text", f"wö{BREAK}rds")), self.random.choice(favourites))
                for _ in range(self.random.randint(1, 5))]

    def add(self, paragraphs, stretch, at):
        """The rules: which neighbour's list a new item or heading joins, whose line it is cut from, whose look it
        takes. A line whose end is in a suggestion (`open`) is cut from by none. Gives the headings that miss the
        number others of their kind have; None when there is no line to cut from."""
        styles, count = [style for _, style in paragraphs], len(paragraphs)

        def run(neighbour, order):
            """How many of the new ones from that end are of the neighbour's kind, when it is in a list."""
            fits = [bool(neighbour and neighbour["list"]) and style == neighbour["kind"] for style in styles[::order]]
            return (fits + [False]).index(False)

        everywhere = [line for lines, _ in self.stretches() for line in lines]

        def is_numbered(line):
            return line["list"] != "" and RANDOM_LISTS[line["list"]][0] == "numbered"

        numbered_kinds = {line["kind"] for line in everywhere if is_numbered(line)}

        def numbers_it(neighbour, style):
            """Whether a heading cut from this line has the number of those of its kind: it is one, or in their list."""
            return bool(neighbour and is_numbered(neighbour) and style.startswith("heading") and (
                style == neighbour["kind"] or any((line["kind"], line["list"], line["level"]) == (
                    style, neighbour["list"], neighbour["level"]) for line in everywhere)))

        def numbers_one(neighbour):
            return any(numbers_it(neighbour, style) for style in styles)

        if at is None and len(stretch) > 1 and numbers_one(stretch[-2]) and not (
                numbers_one(stretch[-1]) or stretch[-1]["open"]):
            at = len(stretch) - 1
        elif at is None and not paragraphs[0][0]:
            at = len(stretch)           # an empty one does not fill an empty one
        filled = at is None
        left = stretch[-1] if filled else stretch[at - 1] if at else None
        right = None if filled or at == len(stretch) else stretch[at]
        splits = []
        for on_left in range(count + 1):
            if on_left and (not left or left["open"]) or on_left < count and (not right or right["open"]):
                continue
            numbered_ = sum(numbers_it(left if at_ < on_left else right, style) for at_, style in enumerate(styles))
            items = sum(min(run(side, order), size) for side, order, size in (
                (left, 1, on_left), (right, -1, count - on_left)) if side and not side["kind"].startswith("heading"))
            splits.append((numbered_, items, on_left in (0, count), on_left))
        if not splits:
            return None
        self.most_numbered, *_, on_left = max(splits)
        if filled and is_numbered(left) and left["kind"].startswith("heading"):
            self.most_numbered -= 1         # the empty one that is there had a number
        joins_left, joins_right = min(run(left, 1), on_left), min(run(right, -1), count - on_left)
        lines, unnumbered, above = [], [], (stretch[-2:-1] or [None])[0] if filled else left
        for index, (words, style) in enumerate(paragraphs):
            carrier = left if index < on_left else right
            beside = index < joins_left if carrier is left else index >= count - joins_right
            joins = beside or numbers_it(carrier, style)
            model = self.model(carrier, style, carrier is left and not filled)
            line = {"kind": style, "open": False, "direction": carrier["direction"], "list": "", "level": 0,
                    "own": dict(model["own"]) if model else {},
                    "runs": [(words.replace(BREAK, "\x0b"), self.look(model))] if words else []}
            if style.startswith("heading") and style in numbered_kinds and not numbers_it(carrier, style):
                unnumbered.append(words)
            if not joins and model and model["list"] and style.startswith("heading"):
                line["own"] = {key: value for key, value in line["own"].items() if key not in indent()}
            if joins:
                if style != carrier["kind"]:        # its model's, but for the indent, which is the list's
                    line["own"] = {key: value for side, of_list in ((line, False), (carrier, True))
                                   for key, value in side["own"].items() if (key in indent()) == of_list}
                line.update(list=carrier["list"], level=carrier["level"],
                            own=carrier["own"] if style == carrier["kind"] else line["own"])
            elif style in ("bullet", "numbered"):
                line["own"].update(indent())
                before = lines[-1] if lines else above
                matches = {"bullet": "kix.d", "numbered": "kix.n"}[style]
                clause_before = before and before["kind"].startswith("heading") and style == "numbered"
                self.serial += 1
                line["list"] = (before["list"] if before and not clause_before and (
                    before["list"] == matches or before in lines and before["kind"] == style) else f"new.{self.serial}")
            lines.append(line)
        if filled:
            stretch[-1:] = lines
        else:
            stretch[at:at] = lines
        return unnumbered

    def model(self, carrier, style, after):
        """The nearest line of the style with words, counted from the place right after or before the carrier, the
        carrier first of two as near: of the carrier's own place, else of the body, which is one place on both sides
        of what stands between."""
        flat = [(line, 0 if body else id(of)) for of, body in self.stretches() for line in of]
        (here, own), = [(at, place) for at, (line, place) in enumerate(flat) if line is carrier]
        gap = here + after - 0.5
        for wanted in (own, 0):
            near = [(abs(at - gap), at != here, at) for at, (line, place) in enumerate(flat)
                    if place == wanted and line["kind"] == style and line["runs"]]
            if near:
                return flat[min(near)[2]][0]
        return None

    @staticmethod
    def look(model):
        if not model:
            return {}
        characters = [look for words, look in model["runs"] for _ in words]
        most = max(characters.count(look) for look in characters)
        look = next(look for look in characters if characters.count(look) == most)
        return BOLD if look == LINKED else look


def compare_addition(seed):
    document = RandomPlaces(seed)
    before, paragraphs, (where, stretch, at) = document.made(), document.paragraphs(), document.place()
    unnumbered = document.add(paragraphs, stretch, at)
    if unnumbered is None:
        with pytest.raises(de.DocRefused, match="in a suggestion"):
            de.plan_paragraphs(dm.read(before), new(*paragraphs), **where)
        return
    plan = addition(before, new(*paragraphs), **where)
    after = applied(before, plan.requests)
    assert (NO_NUMBER in plan.result.get("note", "")) == bool(unnumbered), (seed, where, paragraphs)
    assert all(f'"{words}"' in plan.result["note"] for words in unnumbered), (seed, where, paragraphs)
    assert alike(after) == alike(document.made()), (seed, where, paragraphs)
    in_lists = [sum(each.numbered and each.kind.startswith("heading") for each in dm.read(answer).paragraphs)
                for answer in (before, after)]
    assert in_lists[1] - in_lists[0] == document.most_numbered, (seed, where, paragraphs)


def test_random_additions_leave_what_the_rules_say():
    for seed in range(200):
        compare_addition(seed)


# --- images ---

PICTURE = RECORDED["191"][1]["insertInlineImage"]["uri"]


def test_an_image_is_put_in_as_it_was_recorded():
    before = RECORDED["190"]
    plan = de.plan_image(dm.read(before), PICTURE, after_text="After list.", width=100)
    style = {"updateParagraphStyle": {**where_to(75, 76), "paragraphStyle": {"namedStyleType": "NORMAL_TEXT"},
                                      "fields": PS}}
    assert plan.requests == [RECORDED["191"][0], style, RECORDED["191"][1]]
    assert plan.result == {"added": 1, "where": 'after "After list."'}
    assert recorded_shape(applied(before, plan.requests)) == recorded_shape(RECORDED["192"])


@pytest.mark.parametrize("mark, words, way", [
    ("a\x0bb", "line break", "Quote the mark whole, with ⟦ and ⟧, and it can be replaced like a word."),
    (image("kix.i"), "image", "Quote the mark whole, with ⟦ and ⟧. To put another image in its"
     " place, use add_image_to_doc (replaces)."),
    (PAGE_BREAK, "page", A_MARK.removesuffix(" Nothing was changed."))])
def test_a_text_that_cuts_a_mark_is_told_what_works(mark, words, way):
    said = refusal(one(paragraph(mark)), change(words, "x"))
    assert said.startswith(f'Replacement 1: "{words}" cuts through ⟦')
    assert said.endswith(f"⟧. {way} Nothing was changed.")
    assert checked_plan(one("a\x0bb"), change(BREAK, " ")).result["changed"] == [{"text": "a b"}]


@pytest.mark.parametrize("where, which", [
    ("after_text", "the paragraph"), ("before_text", "the paragraph before it (an empty one takes the image itself;"
                                                     " where there is none, make one with update_doc)")])
def test_the_advice_for_an_image_names_the_position(where, which):
    with pytest.raises(de.DocRefused) as refused:
        de.plan_image(dm.read(one("x", "x")), PICTURE, **{where: "x"})
    assert str(refused.value) == (
        '"x" occurs 2 times:\n- "x"\n- "x"\nGive more of the words around it; where there are no more words, give'
        f" at_index: the position of {which}; and segment for one in a header or footer.")


def image_at(answer, at_index, **kwargs):
    plan = de.plan_image(dm.read(answer), PICTURE, at_index=at_index, **kwargs)
    return plan, json.loads(json.dumps(shape(applied(answer, plan.requests))).replace("kix.image-1", "ID"))


HERE = paragraph(image("ID"))
IN_CELL = paragraph("", style="HEADING_2", **CENTRED)


@pytest.mark.parametrize("before, requests, at_index, segment, where", [
    ("329", "330", 31, "", "in the empty paragraph at 31"),
    ("331", "332", 0, "kix.773pu8fstbd0", "in the empty paragraph at 0 of header kix.773pu8fstbd0"),
    ("333", "334", 0, "kix.ry7j26z2lt25", "in the empty paragraph at 0 of footer kix.ry7j26z2lt25")])
def test_google_puts_an_image_into_an_empty_cell_header_and_footer(before, requests, at_index, segment, where):
    plan = de.plan_image(dm.read(RECORDED[before]), PICTURE, at_index=at_index, segment=segment)
    assert plan == de.Plan(RECORDED[requests], {"added": 1, "where": where})


@pytest.mark.parametrize("before, at_index, after, where", [
    # after a paragraph, as after_text does, the second of two that read the same
    (one("x", "x", "y"), 3, one("x", "x", HERE, "y"), 'after "x"'),
    (one(item("one"), "y", lists=DASHES), 1, one(item("one"), HERE, "y", lists=DASHES), 'after "one"'),
    (one("x", table(["c", "c"])), 9, one("x", table(["c", cell("c", HERE)])), 'after "c"'),
    # in an empty one, which stays as it is
    (one("x", table(["c", cell(IN_CELL)]), "y"), 9,
     one("x", table(["c", cell(paragraph(image("ID"), style="HEADING_2", **CENTRED))]), "y"),
     "in the empty paragraph at 9"),
    (one("x", ""), 3, one("x", HERE), "in the empty paragraph at 3"),
])
def test_an_image_at_a_position(before, at_index, after, where):
    plan, left = image_at(before, at_index)
    assert left == json.loads(json.dumps(shape(after)))
    assert plan.result == {"added": 1, "where": where}


def test_an_image_at_a_position_of_a_header_or_footer():
    """The same position in each: the body's without `segment`, else the one of the part that is named."""
    def made_of(body=(), header=(), footer=()):
        return one("x", "b", *body, headers={"kix.h": ["y", "h", *header]}, footers={"kix.f": ["yz", "", "f", *footer]},
                   footnotes={"kix.n": ["y", "n"]})

    for segment, at_index, after, where in (
            ("", 3, made_of(body=[HERE]), 'after "b"'), ("kix.h", 2, made_of(header=[HERE]), 'after "h"')):
        plan, left = image_at(made_of(), at_index, segment=segment)
        assert left == json.loads(json.dumps(shape(after)))
        assert plan.result == {"added": 1, "where": where}
    plan, _ = image_at(made_of(), 3, segment="kix.f")
    assert plan.requests == [{"insertInlineImage": {
        "uri": PICTURE, "location": {"index": 3, "segmentId": "kix.f", "tabId": "t.0"}}}]


def test_an_image_at_a_position_of_a_tab():
    before = made(tab("t.0", "One", "x", "y"), tab("t.1", "Two", "x", ""))
    plan, _ = image_at(before, 3, tab="t.1")
    assert plan.requests == [{"insertInlineImage": {"uri": PICTURE, "location": {"index": 3, "tabId": "t.1"}}}]


NO_START = "No paragraph of {} starts at {}. Give the first number of its line in read_doc."
PARTS = one("x", headers={"kix.h": ["head", "y"]}, footers={"kix.f": ["foots"]}, footnotes={"kix.n": ["note", "y"]})


@pytest.mark.parametrize("answer, where, words", [
    (one("xy", "z"), {"at_index": 2}, NO_START.format("the body", 2)),
    (one("x"), {"at_index": 0}, NO_START.format("the body", 0)),
    (one("x", table(["c"])), {"at_index": 3}, NO_START.format("the body", 3)),
    (one("x", footnotes={"kix.n": ["note"]}), {"at_index": 0}, NO_START.format("the body", 0)),
    (PARTS, {"at_index": 0},
     "No paragraph of the body starts at 0. One does in header kix.h, footer kix.f: give that ID as segment."),
    (PARTS, {"at_index": 5},
     "No paragraph of the body starts at 5. One does in header kix.h: give that ID as segment."),
    (PARTS, {"at_index": 5, "segment": "kix.f"}, NO_START.format("footer kix.f", 5)),
    (PARTS, {"at_index": 1, "segment": "kix.h"}, NO_START.format("header kix.h", 1)),
    (PARTS, {"at_index": 0, "segment": "kix.n"}, "Google puts no image into a footnote."),
    (PARTS, {"at_index": 0, "segment": "kix.x"},
     'There is no header or footer "kix.x" here. Those there are: header kix.h, footer kix.f. Leave segment out for the'
     " body."),
    (one("x"), {"at_index": 1, "segment": "body"},
     'There is no header or footer "body" here. Those there are: none. Leave segment out for the body.'),
    (made(tab("t.0", "One", "x"), tab("t.1", "Two", "x", headers={"kix.h": ["head"]})),
     {"at_index": 0, "segment": "kix.h", "tab": "t.0"},
     'There is no header or footer "kix.h" here. Those there are: none. Leave segment out for the body.'),
    (PARTS, {"after_text": "head", "segment": "kix.h"}, "segment goes with at_index alone."),
    (made(tab("t.0", "One", "x"), tab("t.1", "Two", "x")), {"at_index": 1},
     'The document has several tabs; name the one to add to: "One" (t.0), "Two" (t.1).'),
    (one("x"), {"at_index": 1, "tab": "t.9"}, 'The document has no tab "t.9". Its tabs: "Tab 1" (t.0).'),
    (one("x", paragraph("", text("\n", inserted="s.1"))), {"at_index": 3},
     'The end of the paragraph "⟦suggested insertion⟧⟦end of suggestion⟧", or its style or list, is in a suggestion'
     " somebody still has to accept or reject." + SETTLE_FIRST + "."),
    (one("x"), {}, "Say where: one of after_text, before_text, at_end or at_index."),
    (one("x"), {"at_index": 0, "at_end": True}, "Say where: one of after_text, before_text, at_end or at_index."),
    (one("x"), {"at_index": 1, "after_text": "x"}, "Say where: one of after_text, before_text, at_end or at_index."),
])
def test_an_image_that_has_no_place(answer, where, words):
    with pytest.raises(de.DocRefused) as refused:
        de.plan_image(dm.read(answer), PICTURE, **where)
    assert str(refused.value) == words


@pytest.mark.parametrize("size, given", [
    ({}, None), ({"height": 20}, {"height": {"magnitude": 20, "unit": "PT"}}),
    ({"width": 10.5, "height": 20}, {"width": {"magnitude": 10.5, "unit": "PT"},
                                     "height": {"magnitude": 20, "unit": "PT"}})])
def test_only_the_sides_given_are_sent(size, given):
    plan = de.plan_image(dm.read(one("x", "y")), PICTURE, before_text="y", **size)
    image_ = plan.requests[-1]["insertInlineImage"]
    assert image_ == {"uri": PICTURE, "location": {"index": 3, "tabId": "t.0"},
                      **({"objectSize": given} if given else {})}


@pytest.mark.parametrize("before, where, after", [
    (one(item("one"), lists=DASHES), {"after_text": "one"}, one(item("one"), paragraph(image("ID")), lists=DASHES)),
    (one(item("one"), lists=DASHES), {"before_text": "one"}, one(paragraph(image("ID")), item("one"), lists=DASHES)),
    (one("x", ""), {"at_end": True}, one("x", paragraph(image("ID")))),
    (one("x", item(""), lists=DASHES), {"at_end": True}, one("x", paragraph(image("ID")), lists=DASHES)),
    (one(table(["c"]), "x", footers={"kix.f": ["foot"]}), {"before_text": "foot"},
     one(table(["c"]), "x", footers={"kix.f": [paragraph(image("ID")), "foot"]})),
])
def test_an_image_has_a_paragraph_of_its_own(before, where, after):
    plan = de.plan_image(dm.read(before), PICTURE, **where)
    assert json.loads(json.dumps(shape(applied(before, plan.requests))).replace("kix.image-1", "ID")) == json.loads(
        json.dumps(shape(after)))


def test_an_image_is_replaced_as_it_was_recorded():
    before = RECORDED["192"]
    plan = de.plan_image_swap(dm.read(before), RECORDED["193"][0]["replaceImage"]["uri"], "kix.ef7lz2kmc0au")
    assert plan.requests == RECORDED["193"]
    assert plan.result == {"replaced": "kix.ef7lz2kmc0au"}


def test_an_image_is_replaced_in_its_own_tab_and_an_unknown_one_not_at_all():
    doc = dm.read(made(tab("t.0", "One", paragraph(image("kix.i"))),
                       tab("t.1", "Two", paragraph("x", positioned=("kix.p",)))))
    (request,) = de.plan_image_swap(doc, PICTURE, "kix.p").requests
    assert request["replaceImage"]["tabId"] == "t.1"
    with pytest.raises(de.DocRefused) as refused:
        de.plan_image_swap(doc, PICTURE, "kix.x")
    assert str(refused.value) == 'The document has no image "kix.x". Its images: kix.i, kix.p.'
    with pytest.raises(de.DocRefused) as refused:
        de.plan_image_swap(dm.read(one("x")), PICTURE, "kix.x")
    assert str(refused.value) == 'The document has no image "kix.x". Its images: none.'


@pytest.mark.parametrize("url", ["", "http://a.example/i.png", "a.example/i.png", "https://", "https:///i.png",
                                 "https://jo@a.example/i.png", "https://jo:word@a.example/", "https://@a.example/",
                                 "https://a.example/a b.png", " https://a.example/", "https://a.example/\n",
                                 "https://a.example/ ", "https://[a.example/", "data:image/png;base64,AA"])
def test_an_address_of_no_open_image_is_refused(url):
    doc = dm.read(one(paragraph("x", image("kix.i"))))
    for planned in (lambda: de.plan_image(doc, url, after_text="x"), lambda: de.plan_image_swap(doc, url, "kix.i")):
        with pytest.raises(de.DocRefused) as refused:
            planned()
        assert str(refused.value) == ("Give the full https address of an image that opens without signing in.")


# --- the checks of update_doc ---

def catalogue_places(kind):
    """The objects whose `tabId`, or `tabIds`, Google's text for a kind describes, outermost first."""
    found, above = [], []
    for line in KINDS["docs"][kind].split("\n"):
        depth = len(line) - len(line.lstrip())
        name = re.match(r"\s*- `(\w+)`", line)
        above = [each for each in above if each[0] < depth]
        if name and name[1] in ("tabId", "tabIds"):
            found.append(".".join(each[1] for each in above if each[1]))
        above.append((depth, name[1] if name else ""))
    return tuple(found)


def test_every_kind_that_has_a_tab_is_held_to_it():
    places = {kind: catalogue_places(kind) for kind in ALLOWED["docs"] if kind != "addDocumentTab"}
    assert de.TAB_AT == {kind: at for kind, at in places.items() if at}
    assert len(de.TAB_AT) == 37


def holding(path, inner):
    """`inner` as the object at `path` of a request."""
    for key in reversed(path.split(".") if path else []):
        inner = {key: inner}
    return inner


ALL_PLACES = [(kind, path) for kind, paths in de.TAB_AT.items() for path in paths]


@pytest.mark.parametrize("kind, path", ALL_PLACES)
def test_each_request_names_its_tab(kind, path):
    several = path == "tabsCriteria"
    good = {kind: holding(path, {"tabIds": ["t.0"]} if several else {"tabId": "t.0", "index": 1})}
    assert de.check_edits([good]) == [(kind, good[kind])]
    at = "tabsCriteria.tabIds" if several else f"{path}.tabId" if path else "tabId"
    words = (f"Request 2 ({kind}): name the tab in {at} (tabs are in read_doc); without it "
             + ("every tab is changed." if several else "Google takes the first tab."))
    for tab_ in ([{}, {"tabIds": []}, {"tabIds": [""]}, {"tabIds": [7]}, {"tabId": "t.0"}] if several else
                 [{"index": 1}, {"tabId": ""}, {"tabId": None}, {"tabId": 7}]):
        with pytest.raises(de.DocRefused) as refused:
            de.check_edits([good, {kind: holding(path, tab_)}])
        assert str(refused.value) == words


def test_a_request_without_any_place_is_refused_but_a_header_without_a_section_is_not():
    for kind, paths in de.TAB_AT.items():
        if kind in ("createHeader", "createFooter"):
            assert de.check_edits([{kind: {"type": "DEFAULT"}}]) == [(kind, {"type": "DEFAULT"})]
            continue
        with pytest.raises(de.DocRefused, match=re.escape(f"Request 1 ({kind}): name the tab in {paths[0]}")):
            de.check_edits([{kind: {}}])
    assert de.check_edits([{"addDocumentTab": {"tabProperties": {"title": "New"}}}])


def test_each_place_that_is_there_names_its_tab():
    good, bad = {"tabId": "t.0"}, {"index": 1}
    de.check_edits([{"insertText": {"text": "x", "location": good, "endOfSegmentLocation": None}}])
    for edit, at in (({"location": good, "endOfSegmentLocation": bad}, "endOfSegmentLocation"),
                     ({"location": bad, "endOfSegmentLocation": good}, "location"), ({"location": "t.0"}, "location")):
        with pytest.raises(de.DocRefused, match=rf"name the tab in {at}\.tabId"):
            de.check_edits([{"insertText": {"text": "x", **edit}}])


@pytest.mark.parametrize("kind, key", [("insertText", "text"), ("replaceAllText", "replaceText"),
                                       ("replaceNamedRangeContent", "text")])
@pytest.mark.parametrize("character", ["", "\x07"])
def test_new_text_in_a_raw_request_is_checked(kind, key, character):
    place = {"location": {"tabId": "t.0", "index": 1}, "tabsCriteria": {"tabIds": ["t.0"]}}
    de.check_edits([{kind: {key: "good\n", **place}}])
    with pytest.raises(de.DocRefused) as refused:
        de.check_edits([{kind: {key: f"a{character}", **place}}])
    assert str(refused.value) == (f"Request 1 ({kind}): Google leaves out this character without a word:"
                                  f" U+{ord(character):04X}. Use an ordinary one.")


def test_the_text_looked_for_may_have_such_a_character():
    de.check_edits([{"replaceAllText": {"containsText": {"text": ""}, "replaceText": "-",
                                        "tabsCriteria": {"tabIds": ["t.0"]}}}])


def test_the_rule_for_every_raw_request_comes_first():
    with pytest.raises(RawEditRefused, match="Images go through add_image_to_doc"):
        de.check_edits([{"insertInlineImage": {"uri": PICTURE, "location": {"index": 1, "tabId": "t.0"}}}])
    with pytest.raises(RawEditRefused, match="name the fields you mean"):
        de.check_edits([{"updateTextStyle": {"range": {}, "fields": "*"}}])


# --- what Google answered ---

DONE = json.loads((FIXTURES / "docs_update_done.json").read_text())            # 187, four requests
NOT_TAKEN = json.loads((FIXTURES / "docs_update_refused.json").read_text())    # 049


def but(answer, **more):
    return {**answer, "replies": [{**answer["replies"][0], **more}]}


def test_the_recorded_good_answer_is_a_receipt():
    assert de.judge(4)(DONE) is None


@pytest.mark.parametrize("answer, words", [
    (NOT_TAKEN, NOT_TAKEN["replies"][0]["errors"][0]),
    (but(DONE, errors=NOT_TAKEN["replies"][0]["errors"]), NOT_TAKEN["replies"][0]["errors"][0]),
    (but(DONE, errors=["One.", "Two."]), "One. Two."),
    ({"replies": DONE["replies"]}, ""), ({**DONE, "writeControl": {"requiredRevisionId": ""}}, ""),
    ({**DONE, "writeControl": {"requiredRevisionId": 7}}, ""),
    (but(DONE, api_replies=[{}] * 3), ""), (but(DONE, api_replies=[{}] * 5), ""), (but(DONE, api_replies="four"), ""),
    (but(DONE, errors=None), ""), (but(DONE, errors="Four."), ""), ({**DONE, "replies": []}, ""), ({}, ""),
])
def test_any_other_answer_is_none_and_its_words_are_passed_on(answer, words):
    assert de.judge(4)(answer) == words


def test_what_update_doc_gives_back():
    pairs = [("insertText", {}), ("replaceAllText", {}), ("replaceAllText", {}), ("replaceAllText", {})]
    replies = [{}, {"replaceAllText": {"occurrencesChanged": 3}}, {"replaceAllText": {}},
               {"replaceAllText": {"occurrencesChanged": 1}}]
    assert de.edits_result(pairs, but(DONE, api_replies=replies)) == {"replies": replies, "notes": [
        "Request 2 (replaceAllText): 3 places changed.", "Request 3 (replaceAllText): nothing matched.",
        "Request 4 (replaceAllText): 1 place changed."]}
    none = [{"replaceAllText": {"occurrencesChanged": 0}}]
    assert de.edits_result(pairs[1:2], but(DONE, api_replies=none))["notes"] == [
        "Request 1 (replaceAllText): nothing matched."]
    assert de.edits_result([("insertText", {})] * 4, DONE) == {"replies": [{}] * 4}


def test_a_deleted_tab_can_be_brought_back():
    assert de.edits_result([("deleteTab", {}), ("insertText", {}), ("deleteTab", {}), ("insertText", {})], DONE)[
        "notes"] == ["The tab can be brought back from the document's version history, in Docs."]
