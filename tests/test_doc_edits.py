"""Planned changes to a Google Doc: what the document reads after Google's rules are applied to the requests."""
import json
import random
from pathlib import Path

import pytest

import doc_edits as de
import doc_model as dm
import docs_apply
from docs_made import (bullets, cell, contents, date, footnote, image, made, paragraph, person, rich_link,
                       section_break, tab, table, text)
from docs_apply import applied

FIXTURES = Path(__file__).parent / "fixtures"
TS = ("bold,italic,underline,strikethrough,smallCaps,backgroundColor,foregroundColor,fontSize,weightedFontFamily,"
      "baselineOffset,link")
BOLD, ITALIC = {"bold": True}, {"italic": True}
LINKED = {"bold": True, "underline": True, "foregroundColor": {"color": {"rgbColor": {"blue": 0.8}}},
          "link": {"url": "https://a.example/"}}
BREAK = "⟦line break⟧"
SKIN, FLAG, OTHER_FLAG = "👍🏽", "🇳🇱", "🇩🇪"
BLACK_FLAG = "\U0001F3F4"
ENGLAND = BLACK_FLAG + "".join(chr(0xE0000 + ord(letter)) for letter in "gbeng") + "\U000E007F"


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
    """The plan, its requests held to what every one must have: its tab, and every text field set outright."""
    plan = de.plan_replacements(dm.read(answer), list(replacements), **kwargs)
    for request in plan.requests:
        ((kind, inner),) = request.items()
        assert kind in ("insertText", "deleteContentRange", "updateTextStyle")
        assert (inner.get("range") or inner["location"])["tabId"]
        if kind == "updateTextStyle":
            assert inner["fields"] == TS
    return plan


def refusal(answer, *replacements, **kwargs):
    with pytest.raises(de.DocRefused) as refused:
        de.plan_replacements(dm.read(answer), list(replacements), **kwargs)
    return str(refused.value)


# --- the model of Google's rules, against what Google did ---

RECORDED = json.loads((FIXTURES / "docs_recorded_edits.json").read_text())


def recorded_shape(answer):
    """`shape`, and the one image's ID, which Google makes up, left out."""
    return json.loads(json.dumps(shape(answer)).replace("kix.ef7lz2kmc0au", "ID").replace("kix.image-1", "ID"))


@pytest.mark.parametrize("before, requests, after", [
    ("177", "179", "180"), ("180", "181", "182"), ("182", "183", "184"), ("184", "185", "186"),
    ("186", "187", "188"), ("188", "189", "190"), ("190", "191", "192")])
def test_the_model_of_googles_rules_does_what_google_did(before, requests, after):
    assert recorded_shape(applied(RECORDED[before], RECORDED[requests])) == recorded_shape(RECORDED[after])
    assert recorded_shape(RECORDED[before]) != recorded_shape(RECORDED[after])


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
        one(paragraph("A ", text("bold", bold=True), " word")), [change("A bold word", "A: strong word")],
        one(paragraph("A", text(": strong", bold=True), " word"))),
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
        one("cafe\u0301!")),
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


def test_text_inside_a_mark_is_not_found():
    doc = dm.read(one(paragraph("a ", person("Jo"), "\x0bb")))
    for part in ("Jo", "person", "⟦person", "line break", "Jo⟧"):
        with pytest.raises(de.DocRefused):
            de.find(doc, part)
    assert spans(doc, f"⟦person: Jo⟧{BREAK}") == [(2, 4)]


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


SUGGESTED = "it is in a suggestion somebody still has to accept or reject"
CHIPS = paragraph("a ", person("Jo"), " b ", image("kix.i"), " c")
CHIPS_SHOWN = "a ⟦person: Jo⟧ b ⟦image kix.i⟧ c"
LONG = "word " * 40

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
    "an old symbol that would be taken out and put in again": (
        ["a \uf0a3 b"], [change("a \uf0a3 b", "x \uf0a3 y")],
        "Replacement 1: new_text: Google leaves out this character without a word: U+F0A3. Use an ordinary one."
        " Nothing was changed."),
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


@pytest.mark.parametrize("parts_, old, new", [
    (["a ", text("new", inserted="s.1"), " b"], f"{INS}new", f"{INS}x new"),
    (["a ", text("new", inserted="s.1"), " b"], f"new{END}", f"new x{END}"),
    (["a ", text("new\n", inserted="s.1")], f"new{END}", f"new{END} x"),
    (["a", text("\n", inserted="s.1")], f"a{INS}{END}", f"a{INS}x{END}"),
    ([text("big dog", style_change=BOLD)], "big dog", "big old dog"),
])
def test_an_addition_within_a_suggestion_is_refused(parts_, old, new):
    assert refusal(one(paragraph(*parts_), "next"), change(old, new)) == (
        f'Replacement 1: "{old}": {SUGGESTED}. Nothing was changed.')


TWO = [text("twelve", deleted="s.1"), text("six", inserted="s.1")]


@pytest.mark.parametrize("parts_, old, new, left", [
    # between two suggestions: the look of the nearest text that is in none, or no look at all
    ([text("a ", bold=True), *TWO], f"a {DEL}twelve{END}{INS}six{END}", f"a {DEL}twelve{END}, {INS}six{END}",
     [text("a ", bold=True), TWO[0], text(", ", bold=True), TWO[1]]),
    (TWO, f"{DEL}twelve{END}{INS}six{END}", f"{DEL}twelve{END}, {INS}six{END}", [TWO[0], ", ", TWO[1]]),
    # beside one
    ([text("a", style_change=BOLD), " b"], "a b", "a, b", [text("a", style_change=BOLD), ", b"]),
    (["a ", text("b", style_change=BOLD)], "a b", "a new b", ["a new ", text("b", style_change=BOLD)]),
    ([TWO[1], text("b", style_change=BOLD)], f"{INS}six{END}b", f"{INS}six{END}, b",
     [TWO[1], ", ", text("b", style_change=BOLD)]),
    ([text("b", style_change=BOLD), TWO[1]], f"b{INS}six{END}", f"b, {INS}six{END}",
     [text("b", style_change=BOLD), ", ", TWO[1]]),
])
def test_an_addition_beside_a_suggestion_is_made(parts_, old, new, left):
    before = one(paragraph(*parts_), "next")
    after = applied(before, checked_plan(before, change(old, new)).requests)
    assert shape(after) == shape(one(paragraph(*left), "next"))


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


def test_a_place_that_needs_no_change_is_not_counted():
    before = one("say “x”", 'say "x"')
    plan = checked_plan(before, change('"x"', "“x”", all=True))
    assert plan.result == {"places_changed": 1, "changed": [{"text": "say “x”"}]}
    both = checked_plan(one("“x”", "y"), change('"x"', "“x”"), change("y", "z"))
    assert both.result == {"places_changed": 1, "changed": [{"text": "z"}]}


def test_a_paragraph_that_is_emptied_reads_empty():
    assert checked_plan(one("a", "b"), change("b", "")).result["changed"] == [{"text": ""}]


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
        "places_changed": 1, "changed": [{"text": "a cat here"}], "note": f'{NOTE} In: "a cat here"'}


@pytest.mark.parametrize("old, new", [("big old", "new"), ("old dog", ""), ("a big", "a huge")])
def test_one_look_spaces_aside_or_no_new_text_says_nothing(old, new):
    before = one(paragraph("a ", text("big", bold=True), " ", text("old", bold=True), " ", text("dog", italic=True)))
    assert "note" not in checked_plan(before, change(old, new)).result


# --- random documents and replacements, against the rules stated a second time, over words that are known as words ---

LOOKS = ({}, BOLD, ITALIC, {"bold": True, "fontSize": {"magnitude": 9, "unit": "PT"}}, LINKED)
SIGNS = (" ", " ", " ", "\u00a0", ",", ".", "“", "”", "’", "'", '"', "👍", SKIN, FLAG, OTHER_FLAG, ENGLAND, BLACK_FLAG,
         "\U0001F3F3\ufe0f\u200d\U0001F308", "\x0b")
MARKS = {"⟦person: Jo⟧": person("Jo"), "⟦person: Li’s⟧": person("Li’s"), "⟦image kix.i⟧": image("kix.i"),
         "⟦page break⟧": {"pageBreak": {"textStyle": {}}, "_length": 1}}
STRAIGHT = {"“": '"', "”": '"', "’": "'", "\u00a0": " "}
PLACEHOLDER = "zz"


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

    def changed(self):
        """What the result says of each changed line."""
        found = []
        for content in self.contents():
            for line in content:
                if line["edits"]:
                    lines = self.read_after(line, line is content[-1])
                    texts = [each.text for each in dm.read(one(*lines)).paragraphs]
                    found.append("\n".join(texts).replace("\x0b", BREAK) if lines else "(paragraph removed)")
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
            token = ("‘’" if token == "'" else "“”")[before[-1] not in " \u00a0\n\x0b"]
        found.append(token)
        before = token
    return found


def expected_stretch(stretch, new, left, right, nearest, curly, before):
    """`left`, `right`: the looks of what stands on either side of the stretch, a mark having none. `curly`: the
    quotes to make curly; `before`: the token before the stretch."""
    new, head, tail = list(new), [], []
    while stretch and new and new[0] in (stretch[0][0], stretch[0][2]):
        head.append(stretch.pop(0)[:2])
        new.pop(0)
    while stretch and new and new[-1] in (stretch[-1][0], stretch[-1][2]):
        tail.insert(0, stretch.pop()[:2])
        new.pop()
    if not new:
        return head + tail
    if stretch:
        look = next((looks[0] for token, looks, _ in stretch if is_word(token)), stretch[0][1][0])
    else:
        left, right = head[-1][1][-1] if head else left, tail[0][1][0] if tail else right
        look = left if head else right if tail else nearest
        if look == LINKED and not left == right == LINKED:      # beside the link, not in it
            look = right if head and tail else BOLD             # what is left of LINKED without its link
    new = with_curly(new, curly, head[-1][0] if head else before)
    return head + [(token, [look] * len(token)) for token in new] + tail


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


def compare(seed):
    """One random document and its replacements, held to the rules; the number of replacements."""
    document = RandomDocument(seed)
    before = document.made(document.read_before)
    replacements = document.replacements()
    if replacements:
        plan = checked_plan(before, *replacements)
        assert shape(applied(before, plan.requests)) == shape(document.made(document.read_after)), seed
        assert [each["text"] for each in plan.result["changed"]] == document.changed(), seed
    return len(replacements)


def test_random_replacements_leave_what_the_rules_say():
    assert sum(compare(seed) for seed in range(150)) > 200
