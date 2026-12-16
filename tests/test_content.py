"""When a read may be the basis for replacing a file, and text edits: pure checks."""
import base64
import json
import re
import time
from pathlib import Path

import pytest

import content
import drive_shape as ds

FIXTURES = Path(__file__).parent / "fixtures"
LIMIT = content.WHOLE_TEXT_LIMIT
TOKEN = "SENTINEL-TOKEN"
GOOGLES = "TOKEN-IN-GOOGLES-ANSWER"
BASE = {"title": "Notes.md", "link": "https://drive.example/notes"}
TOKEN_KEYS = ("etag", "fileEtag")
# The recorded answers of Google's that carry a token, and how many each carries.
WITH_TOKENS = {"get_file_metadata_text": 1, "search_files": 2, "list_file_revisions": 2, "upload_file_revision": 1}

REASONS = {
    "PARTIAL": "Only part of the text is shown, so this read cannot be the basis for replacing the file.",
    "NOT_UTF8": "This file's text is not valid UTF-8, so it cannot be edited as text.",
    "SIZE_UNKNOWN": "Drive did not report this file's size, so the read cannot be proven whole.",
    "SHORT": "The number of bytes received differs from the size Drive reported, so this read cannot be the basis"
             " for replacing the file.",
    "RENDERING": "This is Google's rendering of the file, not its content.",
    "PLACES": "These are pieces of the text, so this search cannot be the basis for replacing the file.",
    "EXPORT": ("This is an export, not the file itself, so the file cannot be replaced with it. A Google Doc or Sheet"
               " is changed in place, with the Docs and Sheets tools."),
    "OLD_REVISION": "This is an older revision, not the current file.",
    "TOO_LARGE": "The file is larger than this plugin can upload here, so it cannot be replaced.",
    "NO_ETAG": "Google gave no version token for this file, so this read is not a basis for replacing it.",
}


def raw(name):
    return (FIXTURES / f"{name}.json").read_text()


def leaves(value, path=()):
    """Every scalar (and every empty dict or list) of a JSON value, with the keys that lead to it, in order."""
    if isinstance(value, dict) and value:
        for key, item in value.items():
            yield from leaves(item, path + (key,))
    elif isinstance(value, list) and value:
        for index, item in enumerate(value):
            yield from leaves(item, path + (index,))
    else:
        yield path, value


def under_a_token_key(path):
    return any(key in TOKEN_KEYS for key in path)


def write_both(base, **kwargs):
    """The two functions that may write a token, on the same base."""
    return [content.text_result(base, text="a\r\nb", **kwargs), content.result_with_token(base, **kwargs)]


# --- read whole, given exactly ---

def test_whole_needs_the_reported_size():
    assert content.is_whole(b"abc", 3) is True
    assert content.is_whole(b"ab", 3) is False
    assert content.is_whole(b"abcd", 3) is False
    assert content.is_whole(b"abc", None) is False
    assert content.is_whole(b"", None) is False
    assert content.is_whole(b"", 0) is True


@pytest.mark.parametrize("data", [
    b"a\r\nb", b"\xef\xbb\xbfa", b"no final newline", b"", b"caff\xc3\xa8 \xf0\x9f\x98\x80\n",
    (FIXTURES / "rev_current.md").read_bytes(),
])
def test_exact_text_changes_nothing(data):
    assert content.exact_text(data).encode("utf-8") == data


def test_exact_text_keeps_line_endings_and_the_byte_order_mark_as_characters():
    assert content.exact_text(b"a\r\nb\rc\n") == "a\r\nb\rc\n"
    assert content.exact_text(b"\xef\xbb\xbfa") == "\ufeffa"


@pytest.mark.parametrize("data", [b"\xff\xfe", b"caff\xc3", b"a\xed\xa0\x80b", b"\xc0\xaf"])
def test_bytes_that_are_not_utf8_are_no_text(data):
    assert content.exact_text(data) is None


# --- the reasons ---

def test_the_reasons_are_the_fixed_sentences():
    assert {reason.name: reason.value for reason in content.NoToken} == REASONS
    assert all(isinstance(reason, str) for reason in content.NoToken)


# --- where a token is written ---

def test_the_token_is_the_last_key_and_only_with_whole_text():
    result = content.text_result({**BASE, "etag": GOOGLES}, text="a\r\nb", etag=TOKEN, why_not=None)
    assert result.endswith('"etag": "SENTINEL-TOKEN"}')
    assert result.count(TOKEN) == 1
    assert list(json.loads(result)) == ["title", "link", "text", "etag"]
    assert json.loads(result) == {**BASE, "text": "a\r\nb", "etag": TOKEN}
    # So a result cut anywhere inside or before the text holds no part of the token.
    after_the_text = result.index(json.dumps("a\r\nb")) + len(json.dumps("a\r\nb"))
    assert result.index('"etag"') >= after_the_text
    assert GOOGLES not in result


def test_an_empty_text_is_whole():
    result = content.text_result(BASE, text="", etag=TOKEN, why_not=None)
    assert json.loads(result) == {**BASE, "text": "", "etag": TOKEN}
    assert result.endswith('"text": "", "etag": "SENTINEL-TOKEN"}')


def test_a_whole_read_gives_back_every_byte_of_the_recorded_file():
    details = ds.facts(json.loads(raw("get_file_metadata_text")))
    data = base64.b64decode(json.loads(raw("download_file_content_text"))["content"])
    assert len(data) == 43 and data.endswith(b"two\n")  # the recorded file ends with a newline
    assert content.is_whole(data, details.size)

    result = content.text_result({"title": details.title, "link": details.link}, text=content.exact_text(data),
                                 etag=details.etag, why_not=None)
    assert json.loads(result)["text"].encode("utf-8") == data
    assert result.count(details.etag) == 1 and result.endswith('"etag": ' + json.dumps(details.etag) + "}")


@pytest.mark.parametrize("text", [
    "a\n", "a\r\n", "a\n\n\n", "a \t", " a", "\n", "  ", "\ufeffa\n", "\ta\tb", "a\x0c", "a\x00", "a\u2028", "a\u00a0",
    "e\u0301", "\u00e9", "\ufb01", "line one\nline two", "line one\r\nline two\r\n",
])
def test_a_whole_text_comes_back_exactly(text):
    with_a_token = content.text_result(BASE, text=text, etag=TOKEN, why_not=None)
    assert json.loads(with_a_token)["text"] == text
    assert with_a_token.count(TOKEN) == 1 and with_a_token.endswith('"etag": "SENTINEL-TOKEN"}')
    with_a_reason = content.text_result(BASE, text=text, etag=TOKEN, why_not=content.NoToken.RENDERING)
    assert json.loads(with_a_reason)["text"] == text


def test_a_result_with_a_token_ends_with_it():
    base = {"handoff_path": "/handoff/a/Report.pdf", "size": 3, "etag": GOOGLES,
            "file": {"fileEtag": GOOGLES, "title": "Report.pdf"}}
    result = content.result_with_token(base, etag=TOKEN, why_not=None)
    assert result.endswith('"etag": "SENTINEL-TOKEN"}')
    assert result.count(TOKEN) == 1 and GOOGLES not in result
    assert list(json.loads(result)) == ["handoff_path", "size", "file", "etag"]
    assert json.loads(result) == {"handoff_path": "/handoff/a/Report.pdf", "size": 3,
                                  "file": {"title": "Report.pdf"}, "etag": TOKEN}
    assert base["etag"] == GOOGLES and base["file"]["fileEtag"] == GOOGLES  # the caller's dict is not changed


@pytest.mark.parametrize("reason", list(content.NoToken), ids=lambda reason: reason.name)
def test_a_reason_never_comes_with_a_token(reason):
    base = {**BASE, "etag": GOOGLES, "revisions": [{"fileEtag": GOOGLES}]}
    for result in write_both(base, etag=TOKEN, why_not=reason):
        assert result.endswith('"replaceable": ' + json.dumps(REASONS[reason.name]) + "}")
        assert "etag" not in json.loads(result)
        assert TOKEN not in result and GOOGLES not in result


@pytest.mark.parametrize("etag", [None, ""])
def test_a_token_google_did_not_give_is_not_written(etag):
    for result in write_both({**BASE, "etag": GOOGLES}, etag=etag, why_not=None):
        got = json.loads(result)
        assert "etag" not in got and "replaceable" not in got and GOOGLES not in result
        assert {key: got[key] for key in BASE} == BASE


# --- no token anywhere else ---

@pytest.mark.parametrize("name, tokens", WITH_TOKENS.items())
def test_without_tokens_reaches_every_depth(name, tokens):
    answer = json.loads(raw(name))
    before = list(leaves(answer))
    values = [value for path, value in before if under_a_token_key(path)]
    assert len(values) == tokens  # the recorded answer does carry them

    copy = content.without_tokens(answer)
    serialised = json.dumps(copy)
    assert '"etag"' not in serialised and '"fileEtag"' not in serialised
    assert not any(value in serialised for value in values)
    assert list(leaves(copy)) == [(path, value) for path, value in before if not under_a_token_key(path)]
    assert answer == json.loads(raw(name))  # a copy: the answer itself keeps its tokens


@pytest.mark.parametrize("name", WITH_TOKENS)
def test_an_answer_that_came_as_text_loses_its_tokens_too(name):
    answer = json.loads(raw(name))
    values = [value for path, value in leaves(answer) if under_a_token_key(path)]
    for text in (raw(name), json.dumps(answer)):
        returned = content.result_with_token(content.as_data({"text": text}), etag=None, why_not=None)
        assert not any(value in returned for value in values)
        assert json.loads(returned) == content.without_tokens(answer)
        assert content.as_data({"text": text}) == answer


def test_without_tokens_goes_through_lists_of_lists_and_keeps_everything_else():
    value = {"a": [[{"etag": 1, "b": {"fileEtag": 2, "c": [{"etag": {"deep": 3}, "d": 4}]}}], "etag"],
             "pair": ({"etag": 5, "e": 6}, 7),
             "etags": 8, "Etag": 9, "file_etag": 10, "fileetag": 11, "note": "etag", "n": None, "t": True, "x": 1.5}
    assert content.without_tokens(value) == {
        "a": [[{"b": {"c": [{"d": 4}]}}], "etag"],
        "pair": [{"e": 6}, 7],
        "etags": 8, "Etag": 9, "file_etag": 10, "fileetag": 11, "note": "etag", "n": None, "t": True, "x": 1.5}
    assert list(content.without_tokens(value)) == [key for key in value if key != "etag"]
    assert content.without_tokens([{"etag": 1}, {"fileEtag": 2, "id": 3}]) == [{}, {"id": 3}]
    assert content.without_tokens("etag") == "etag" and content.without_tokens(None) is None


@pytest.mark.parametrize("answer", [
    {"text": "not JSON"}, {"text": "5"}, {"text": "[1, 2]"}, {"text": '"etag"'}, {"text": "null"}, {"text": ""},
    {"text": "[" * 100_000}, {"text": None}, {"text": {"etag": "x"}},
    {"text": '{"etag": "x"}', "isError": False}, {"fileContent": '{"etag": "x"}'}, {},
])
def test_an_answer_that_is_not_an_object_given_as_text_stays_as_it_is(answer):
    assert content.as_data(answer) is answer


def test_structured_answers_stay_as_they_are():
    for name in WITH_TOKENS:
        answer = json.loads(raw(name))
        assert content.as_data(answer) is answer


# --- a long text ---

def utf8_size(value) -> int:
    """The bytes of `value` as the results are written: JSON, its text as UTF-8, not escapes."""
    return len(json.dumps(value, ensure_ascii=False).encode("utf-8"))


def more(offset: int) -> str:
    return content.MORE_TEXT.format(offset=offset)


def text_filling(size, **kwargs):
    """A text with which the whole result is exactly `size` bytes."""
    empty = len(content.text_result(BASE, text="", **kwargs).encode("utf-8"))
    return "a" * (size - empty)


def test_the_limit_is_twenty_four_thousand_bytes():
    assert LIMIT == 24_000


def test_a_long_text_is_cut_and_gets_no_token():
    fits = text_filling(LIMIT, etag=TOKEN, why_not=None)
    result = content.text_result(BASE, text=fits, etag=TOKEN, why_not=None)
    assert len(result.encode("utf-8")) == LIMIT
    assert json.loads(result) == {**BASE, "text": fits, "etag": TOKEN}
    assert result.endswith('"etag": "SENTINEL-TOKEN"}')

    one_more = fits + "a"
    result = content.text_result({**BASE, "etag": GOOGLES}, text=one_more, etag=TOKEN, why_not=None)
    got = json.loads(result)
    assert list(got) == ["title", "link", "text", "truncated", "total_bytes", "more", "replaceable"]
    assert got["truncated"] is True and got["total_bytes"] == len(one_more)
    assert got["more"] == more(len(got["text"])) and got["replaceable"] == REASONS["PARTIAL"]
    assert TOKEN not in result and GOOGLES not in result
    assert one_more.startswith(got["text"]) and len(got["text"]) < len(one_more)
    assert len(result.encode("utf-8")) == LIMIT  # cut to fit, and no further


@pytest.mark.parametrize("reason", list(content.NoToken), ids=lambda reason: reason.name)
def test_a_long_text_that_had_a_reason_already_is_cut_the_same_way(reason):
    fits = text_filling(LIMIT, etag=TOKEN, why_not=reason)
    result = content.text_result(BASE, text=fits, etag=TOKEN, why_not=reason)
    assert len(result.encode("utf-8")) == LIMIT
    assert json.loads(result) == {**BASE, "text": fits, "replaceable": REASONS[reason.name]}

    result = content.text_result(BASE, text=fits + "a", etag=TOKEN, why_not=reason)
    got = json.loads(result)
    assert got["truncated"] is True and got["total_bytes"] == len(fits) + 1
    assert got["replaceable"] == REASONS["PARTIAL"] and got["more"] == more(len(got["text"]))
    assert len(got["text"]) < len(fits) + 1 and (fits + "a").startswith(got["text"])
    assert TOKEN not in result and len(result.encode("utf-8")) <= LIMIT


def test_a_result_over_the_limit_never_shows_the_whole_text_as_cut():
    # With a token longer than the reason, the whole text would fit beside the reason. It is still cut.
    long_token = TOKEN * 30
    one_more = text_filling(LIMIT, etag=long_token, why_not=None) + "a"
    result = content.text_result(BASE, text=one_more, etag=long_token, why_not=None)
    got = json.loads(result)
    assert got["truncated"] is True and got["text"] == one_more[:-1] and got["total_bytes"] == len(one_more)
    assert got["replaceable"] == REASONS["PARTIAL"] and got["more"] == more(len(one_more) - 1) and TOKEN not in result
    assert len(result.encode("utf-8")) < LIMIT


@pytest.mark.parametrize("piece", ["\u00e8", "\U0001f600", "a\u00e8\U0001f600\r\n", '"\\', "\ufeff\x00"])
def test_a_cut_falls_between_characters(piece):
    text = piece * LIMIT
    result = content.text_result(BASE, text=text, etag=TOKEN, why_not=None)
    got = json.loads(result)
    assert LIMIT - 12 < len(result.encode("utf-8")) <= LIMIT  # no character takes more than 12 bytes here
    assert text.startswith(got["text"]) and got["text"] and got["more"] == more(len(got["text"]))
    assert got["truncated"] is True and got["total_bytes"] == len(text.encode("utf-8"))
    assert got["replaceable"] == REASONS["PARTIAL"] and TOKEN not in result


# --- details too long for any of the text ---

def cut_without_text(base, total_bytes):
    return json.dumps({**base, "text": "", "truncated": True, "total_bytes": total_bytes, "more": more(0),
                       "replaceable": REASONS["PARTIAL"]})


def test_details_that_leave_no_room_for_the_text_are_cut_to_the_limit():
    text = "a" * 1_000  # with its token the whole result is over the limit by more than the token
    empty = len(cut_without_text({**BASE, "title": ""}, 1_000))
    fills = "t" * (LIMIT - empty)  # a title with which the result without any text is exactly the limit

    result = content.text_result({**BASE, "title": fills, "etag": GOOGLES}, text=text, etag=TOKEN, why_not=None)
    assert result == cut_without_text({**BASE, "title": fills}, 1_000) and len(result) == LIMIT

    for longer in (fills + "t", fills + "t" * 5_000, fills * 3):
        result = content.text_result({**BASE, "title": longer, "etag": GOOGLES}, text=text, etag=TOKEN, why_not=None)
        assert result == cut_without_text({**BASE, "title": fills}, 1_000)  # cut to fit, and no further
        assert TOKEN not in result and GOOGLES not in result


@pytest.mark.parametrize("piece", ["\U0001f600", "\u00e8", '"', "t"])
def test_a_title_too_long_for_the_limit_is_cut_between_characters(piece):
    title = piece * (39_900 // (utf8_size(piece) - 2))  # 39,900 bytes once serialised
    result = content.text_result({"title": title, "link": BASE["link"]}, text="a" * 100, etag=TOKEN, why_not=None)
    got = json.loads(result)
    assert len(result.encode("utf-8")) == LIMIT  # the title cut to fit, the few bytes left over given to the text
    assert title.startswith(got["title"]) and got["title"] and got["link"] == BASE["link"]
    assert ("a" * 100).startswith(got["text"]) and len(got["text"]) < 12
    assert utf8_size(title[:len(got["title"]) + 1]) - utf8_size(got["title"]) > len(got["text"])
    assert got["truncated"] is True and got["total_bytes"] == 100 and got["more"] == more(len(got["text"]))
    assert got["replaceable"] == REASONS["PARTIAL"] and "etag" not in got and TOKEN not in result
    assert list(got) == ["title", "link", "text", "truncated", "total_bytes", "more", "replaceable"]


def test_only_the_longest_details_are_cut():
    # Two long details that fit one at a time: the longer is cut, the other stays whole.
    base = {"title": "t" * (LIMIT * 3 // 4), "note": "n" * (LIMIT - 1_000), "size": 100}
    got = json.loads(content.text_result(base, text="a" * 100, etag=TOKEN, why_not=None))
    assert got["title"] == base["title"] and base["note"].startswith(got["note"]) and got["note"]
    assert got["size"] == 100 and got["text"] == "" and len(json.dumps(got)) == LIMIT

    # Two that are each over the limit: nothing of the longer fits, the other is cut.
    base = {"title": "t" * (LIMIT + 10_000), "note": "n" * (LIMIT + 20_000), "size": 100}
    result = content.text_result(base, text="a" * 100, etag=TOKEN, why_not=content.NoToken.RENDERING)
    got = json.loads(result)
    assert got["note"] == "" and base["title"].startswith(got["title"]) and got["title"]
    assert got["size"] == 100 and got["text"] == "" and len(result) == LIMIT
    assert got["replaceable"] == REASONS["PARTIAL"] and TOKEN not in result


def test_the_longest_detail_is_the_longest_in_utf8():
    """The title is 30,000 bytes in UTF-8 and 90,000 as escapes; the note 40,000 either way. The note is the
    longest, so it is cut first (nothing of it fits beside the title), then the title to fit."""
    base = {"title": "\u00e9" * 15_000, "note": "n" * 40_000}
    result = content.text_result(base, text="a" * 100, etag=TOKEN, why_not=None)
    got = json.loads(result)
    assert got["note"] == "" and got["title"] and base["title"].startswith(got["title"])
    assert len(result.encode("utf-8")) <= LIMIT


def test_a_detail_that_is_no_text_and_does_not_fit_is_left_out():
    base = {"title": "Notes.md", "pages": ["p" * 30_000, "q" * 30_000], "link": BASE["link"]}
    text = "a" * 50_000
    result = content.text_result(base, text=text, etag=TOKEN, why_not=None)
    got = json.loads(result)
    assert list(got) == ["title", "link", "text", "truncated", "total_bytes", "more", "replaceable"]
    assert got["title"] == "Notes.md" and got["link"] == BASE["link"]
    assert text.startswith(got["text"]) and got["text"] and got["total_bytes"] == 50_000
    assert len(result) == LIMIT and TOKEN not in result



# --- the limit counts real bytes ---

def test_the_limit_counts_the_text_as_utf8_not_as_escapes():
    """5,000 Greek characters are 10,000 bytes: whole, with the token. As ASCII escapes they were 30,000."""
    greek = "\u03b1\u03b2\u03b3\u03b4\u03b5" * 1_000
    result = content.text_result(BASE, text=greek, etag=TOKEN, why_not=None)
    assert json.loads(result) == {**BASE, "text": greek, "etag": TOKEN}
    assert greek in result                          # written as itself
    assert len(result.encode("utf-8")) == utf8_size({**BASE, "text": greek, "etag": TOKEN}) < LIMIT
    # The limit is in those bytes: a Greek text that fills it exactly is whole, one more character is cut.
    fits = "\u03b1" * ((LIMIT - utf8_size({**BASE, "text": "", "etag": TOKEN})) // 2)
    assert len(content.text_result(BASE, text=fits, etag=TOKEN, why_not=None).encode("utf-8")) == LIMIT
    cut = json.loads(content.text_result(BASE, text=fits + "\u03b1", etag=TOKEN, why_not=None))
    assert cut["truncated"] is True and "etag" not in cut


def test_a_character_utf8_cannot_carry_is_escaped_and_counted_as_written():
    """A lone surrogate can come in Google's JSON. It cannot be written as UTF-8, so such a result is written
    with escapes, and the limit counts those."""
    title = "Report \ud800.pdf"
    result = content.text_result({**BASE, "title": title}, text="a", etag=TOKEN, why_not=None)
    assert result.isascii() and json.loads(result) == {**BASE, "title": title, "text": "a", "etag": TOKEN}
    long = content.text_result({**BASE, "title": title}, text="\u03b1" * LIMIT, etag=TOKEN, why_not=None)
    assert long.isascii() and len(long) <= LIMIT and json.loads(long)["truncated"] is True
    assert content.result_with_token({"title": title}, etag=TOKEN, why_not=None).isascii()


# --- a part, from an offset ---

def test_a_part_never_carries_the_token():
    """Guard 2: whatever its length, a read from an offset is a part, never the basis for replacing the file."""
    result = content.text_result({**BASE, "etag": GOOGLES}, text="abcdef", offset=2, etag=TOKEN, why_not=None)
    assert json.loads(result) == {**BASE, "text": "cdef", "replaceable": REASONS["PARTIAL"]}
    assert TOKEN not in result and GOOGLES not in result
    # A reason already given stays: it is about the file.
    result = content.text_result(BASE, text="abcdef", offset=1, etag=TOKEN, why_not=content.NoToken.SHORT)
    assert json.loads(result) == {**BASE, "text": "bcdef", "replaceable": REASONS["SHORT"]}
    # From the start the same text is whole.
    assert json.loads(content.text_result(BASE, text="abcdef", offset=0, etag=TOKEN, why_not=None))["etag"] == TOKEN


@pytest.mark.parametrize("offset", [6, 7, 1_000])
def test_an_offset_at_or_past_the_end_gives_an_empty_text_and_says_so(offset):
    result = content.text_result(BASE, text="ab\u03b1def", offset=offset, etag=TOKEN, why_not=None)
    assert json.loads(result) == {**BASE, "text": "", "end": content.PAST_THE_END.format(length=6),
                                  "replaceable": REASONS["PARTIAL"]}
    assert TOKEN not in result


def test_parts_from_offsets_cover_the_text_once():
    """Each cut part names where the next starts; together they are the text, with no gap and no overlap."""
    text = "".join(f"{n};caf\u00e9 \u03b1\u03b2;\U0001f600;{n * 7}\r\n" for n in range(4_000))
    parts, offset = [], 0
    while True:
        result = content.text_result(BASE, text=text, offset=offset, etag=TOKEN, why_not=None)
        got = json.loads(result)
        assert len(result.encode("utf-8")) <= LIMIT and TOKEN not in result and "etag" not in got
        parts.append(got["text"])
        if "more" not in got:
            break
        assert got["more"] == more(offset + len(got["text"])) and got["text"]
        assert got["total_bytes"] == len(text.encode("utf-8"))
        offset += len(got["text"])
    assert "".join(parts) == text and len(parts) > 3
    assert "truncated" not in got and got["replaceable"] == REASONS["PARTIAL"]


@pytest.mark.parametrize("offset", [2, 6, 9])
def test_a_part_of_text_that_is_not_all_of_the_file_never_claims_the_end(offset):
    """Codex r1, S2: the bytes did not match Drive's size, so the end of this text is not the file's."""
    result = content.text_result(BASE, text="abcdef", offset=offset, etag=TOKEN, why_not=content.NoToken.SHORT,
                                 complete=False)
    got = json.loads(result)
    assert got == {**BASE, "text": "abcdef"[offset:], "more": content.NOT_THE_END, "replaceable": REASONS["SHORT"]}
    # A cut part names its next offset either way.
    long = content.text_result(BASE, text="a" * LIMIT, offset=1, etag=None, why_not=content.NoToken.SHORT,
                               complete=False)
    assert json.loads(long)["more"] == more(1 + len(json.loads(long)["text"]))


@pytest.mark.parametrize("again", ["CHANGED_DURING", "UNCONFIRMED"])
@pytest.mark.parametrize("text, offset", [("abcdef", 2), ("abcdef", 6), ("a" * LIMIT, 0), ("a" * LIMIT, 5)],
                         ids=["a part", "past the end", "cut from the start", "cut from an offset"])
def test_a_part_whose_version_is_in_doubt_names_no_next_offset_and_claims_no_end(again, text, offset):
    sentence = getattr(content, again)
    result = content.text_result(BASE, text=text, offset=offset, etag=TOKEN, why_not=None, again=sentence)
    got = json.loads(result)
    assert got["more"] == sentence and "end" not in got and TOKEN not in result
    assert text[offset:].startswith(got["text"]) and len(result.encode("utf-8")) <= LIMIT
    assert got["replaceable"] == REASONS["PARTIAL"]


def test_whether_a_read_from_the_start_is_cut():
    fits = text_filling(LIMIT, etag=TOKEN, why_not=None)
    assert not content.is_cut(BASE, text=fits, etag=TOKEN, why_not=None)
    assert content.is_cut(BASE, text=fits + "a", etag=TOKEN, why_not=None)


def test_the_sentences_of_a_part():
    assert content.MORE_TEXT == ("The text goes on: read_file_content with offset {offset} gives the next part."
                                 " Every part must show the same modifiedTime and size; if one differs, the file"
                                 " changed, so read it again from offset 0.")
    assert content.PAST_THE_END == "The text has {length} characters, so there is nothing at this offset."
    assert content.NOT_THE_END == ("The bytes received do not match the size Drive reports, so the file may go on"
                                   " past this text. Read it again.")
    assert content.CHANGED_DURING == ("The file changed while this part was read (its modifiedTime or size changed),"
                                      " so the part may mix two versions. Read it again from offset 0.")
    assert content.UNCONFIRMED == ("Which version of the file this part comes from could not be checked after it was"
                                   " read. Read it again with the same offset.")


# --- edits ---

def test_an_edit_refusal_is_a_value_error():
    assert issubclass(content.EditRefused, ValueError)


@pytest.mark.parametrize("text, old_text, places", [
    ("one two three", "four", 0),
    ("", "a", 0),
    ("One", "one", 0),
    ("a\r\nb", "a\nb", 0),
    ("one two one", "one", 2),
    ("aaa", "aa", 2),
    ("aaaa", "aa", 3),
    ("abababa", "aba", 3),
    ("aaaa", "aaa", 2),
    ("aaaaa", "aaaa", 2),
    ("abcabcab", "abcab", 2),
])
def test_an_edit_needs_exactly_one_place(text, old_text, places):
    # Whatever is to be put there: another text, nothing (a deletion), or the same text again.
    for new_text in ("x", "", old_text, text):
        with pytest.raises(content.EditRefused) as refusal:
            content.edited(text, old_text=old_text, new_text=new_text)
        assert f" {places} times" in str(refusal.value)
        assert str(refusal.value) == (content.OLD_TEXT_ABSENT if places == 0
                                      else content.OLD_TEXT_REPEATED.format(places=places))


@pytest.mark.parametrize("text", ["", "abc"])
@pytest.mark.parametrize("new_text", ["x", ""])
def test_an_edit_needs_an_old_text(text, new_text):
    with pytest.raises(content.EditRefused) as refusal:
        content.edited(text, old_text="", new_text=new_text)
    assert str(refusal.value) == content.OLD_TEXT_EMPTY


@pytest.mark.parametrize("text, old_text, new_text, expected", [
    ("one two three", "two", "2", "one 2 three"),
    ("one two three", " two", "", "one three"),
    ("abab", "aba", "x", "xb"),
    ("aab", "aa", "a", "ab"),
    ("abc", "abc", "", ""),
    ("abc", "a", "aa", "aabc"),
    ("abc", "b", "b", "abc"),
])
def test_an_edit_replaces_the_one_place(text, old_text, new_text, expected):
    assert content.edited(text, old_text=old_text, new_text=new_text) == expected


@pytest.mark.parametrize("data", [
    b"first\r\nsecond line\r\nthird\r\n",
    b"\xef\xbb\xbffirst\nsecond line\nthird\n",
    b"first\nsecond line\nthird",
    b"\xef\xbb\xbfcaff\xc3\xa8\r\nsecond line\r\n\r\nthird \xf0\x9f\x98\x80",
    b"first\rsecond line\n\r\nthird\r",
])
def test_an_edit_keeps_every_other_byte(data):
    text = content.exact_text(data)
    old, new = "second line", "2nd\nline \u00e8"
    at = data.index(old.encode("utf-8"))
    after = data[at + len(old.encode("utf-8")):]

    assert content.edited(text, old_text=old, new_text=new).encode("utf-8") == data[:at] + new.encode("utf-8") + after
    assert content.edited(text, old_text=old, new_text="").encode("utf-8") == data[:at] + after
    assert content.edited(text, old_text=old, new_text=old).encode("utf-8") == data
    assert content.appended(text, "more").encode("utf-8") == data + b"more"
    assert content.appended(text, "\nmore\n").encode("utf-8") == data + b"\nmore\n"


def test_an_edit_can_span_a_windows_line_ending():
    data = b"first\r\nsecond line\r\nthird\r\n"
    got = content.edited(content.exact_text(data), old_text="first\r\nsecond", new_text="1st\r\n2nd")
    assert got.encode("utf-8") == b"1st\r\n2nd line\r\nthird\r\n"


def test_an_addition_goes_at_the_end_and_is_never_empty():
    assert content.appended("abc", "d") == "abcd"
    assert content.appended("", "d") == "d"
    assert content.appended("abc\n", " ") == "abc\n "
    with pytest.raises(content.EditRefused) as refusal:
        content.appended("abc", "")
    assert str(refusal.value) == content.ADDITION_EMPTY


# --- where a phrase is ---

def places(text, phrase, **kwargs):
    result = content.places_result({**BASE, "etag": GOOGLES}, text=text, phrase=phrase, **kwargs)
    assert GOOGLES not in result and len(result.encode("utf-8")) <= LIMIT
    got = json.loads(result)
    for place in got["places"]:
        assert place["text"] and text.startswith(place["text"], place["offset"])
    return got


def test_a_phrase_is_found_whatever_its_capitals_and_line_breaks():
    text = "one\ntwo\nthree\nThe Notice\r\n  period is six months.\nfive\nsix\nseven\n"
    for phrase in ("the notice period", "Notice\nPERIOD", "  notice \t period  "):
        got = places(text, phrase)
        assert got == {**BASE, "found": 1, "replaceable": REASONS["PLACES"], "places": [
            {"offset": 4, "text": "two\nthree\nThe Notice\r\n  period is six months.\nfive\nsix"}]}
    # A phrase is words, never a pattern, and the characters in it count.
    assert places("a.c abc", "a.c")["found"] == 1 and places("a(b", "a(b")["found"] == 1
    for absent in ("noticeperiod", "notice, period", "the note"):
        got = places(text, absent)
        assert (got["found"], got["places"], got["end"]) == (0, [], content.NOWHERE.format(where=""))


def test_the_sentence_of_a_phrase_not_found_is_true():
    assert content.NOWHERE == (
        "The phrase is not in the text{where}. Capitals, line breaks, how much space is between two words and a"
        " backslash before a sign make no difference; anything else does. Try a shorter piece, as a word can be split"
        " by a hyphen at the end of a line.")
    for text, phrase, found in (("A  b", "a b", 1), ("a\nb", "a b", 1), ("a\\.b", "a.b", 1), ("a b", "ab", 0),
                                ("ab", "a b", 0), ("a-\nb", "ab", 0), ("a,b", "a.b", 0)):
        assert places(text, phrase)["found"] == found, (text, phrase)


def test_places_at_the_edges_of_a_text_and_in_one_piece():
    assert places("word", "word")["places"] == [{"offset": 0, "text": "word"}]
    assert places("\nword\n", "word")["places"] == [{"offset": 0, "text": "\nword\n"}]
    assert places("", "word")["found"] == 0
    # Two in one piece: counted, shown once.
    assert places("word word\nword\nx\ny\nz", "word") == {
        **BASE, "found": 3, "replaceable": REASONS["PLACES"], "places": [{"offset": 0, "text": "word word\nword\nx"}]}


def test_a_text_without_lines_is_cut_around_the_phrase():
    text = "x" * 5_000 + "word" + "y" * 5_000
    assert places(text, "word")["places"] == [
        {"offset": 4_700, "text": "x" * 300 + "word" + "y" * 300}]
    long = "a" * 30_000
    (place,) = places(long, long)["places"]
    assert place == {"offset": 0, "text": "a" * content.LONGEST_PLACE, "phrase_ends_at": 30_000}


@pytest.mark.parametrize("line", ["word {n:05d}", "word {n:05d} " + "\u20ac" * 250, "word {n:05d} " + "\x01" * 250],
                         ids=["short lines", "three bytes a character", "six bytes a character"])
def test_many_places_come_in_results_that_cover_each_once(line):
    text = "".join(line.format(n=n) + "\n" * 5 for n in range(90))
    seen, offset, left = [], 0, 90
    for _ in range(90):
        got = places(text, "WORD", offset=offset)
        assert got["found"] == left and 1 <= len(got["places"]) <= content.MOST_PLACES
        numbers = [int(number) for place in got["places"] for number in re.findall(r"word (\d+)", place["text"])]
        seen += [n for n in numbers if not seen or n > max(seen)]
        if "more" not in got:
            break
        offset = text.index(f"word {len(seen):05d}")
        assert got["more"] == content.MORE_PLACES.format(offset=offset)
        left = 90 - len(seen)
    assert seen == list(range(90))


def test_a_search_of_a_text_in_doubt_never_claims_a_phrase_is_not_in_the_file():
    text = "word\n" * 5 + "x\n" * 400 + ("word" + "\n" * 9) * 40
    for complete, again, doubt in ((False, None, content.NOT_THE_END), (True, content.CHANGED_DURING,
                                                                        content.CHANGED_DURING)):
        absent = places(text, "absent", complete=complete, again=again)
        assert absent["more"] == doubt and absent["found"] == 0 and "end" not in absent
        assert places(text, "word", complete=complete, again=again)["more"].endswith(doubt)
    # A version in doubt names no next offset.
    assert places(text, "word", again=content.UNCONFIRMED)["more"] == content.UNCONFIRMED
    assert places(text, "absent", offset=3)["end"] == content.NOWHERE.format(where=" from offset 3 on")


def test_each_place_names_the_heading_it_is_under():
    pages = "".join(f"[p.{n}{' | scan' if n == 3 else ''}]\r\n" + "filler\r\n" * 9 + f"clause {n} of\r\nthe lease\r\n"
                    for n in range(1, 5))
    text = "cover: the lease\r\n" + "\r\n" * 5 + pages
    got = places(text, "the lease", heading="[p.")
    assert [place["heading"] for place in got["places"]] == [None, "[p.1]", "[p.2]", "[p.3 | scan]", "[p.4]"]
    assert list(got["places"][0]) == ["offset", "heading", "text"] and got["found"] == 5
    # From an offset on, the heading may stand before it.
    assert [p["heading"] for p in places(text, "the lease", heading="[P.", offset=text.index("clause 3"))["places"]] == [
        "[p.3 | scan]", "[p.4]"]
    # Its own line counts, and one that only holds the mark further on does not.
    assert places("# One\nsee # Two\nword", "word", heading="#")["places"][0]["heading"] == "# One"
    assert places("# One word", "word", heading="# ")["places"][0]["heading"] == "# One word"
    assert places("# One\n## Two\nword", "word", heading="# ")["places"][0]["heading"] == "# One"
    assert places("#\nword", "word", heading="# ")["places"][0]["heading"] is None
    assert "heading" not in places("# One word", "word")["places"][0]
    assert len(places("#" * 900 + "\nword", "word", heading="#")["places"][0]["heading"]) == content.LONGEST_HEADING


def test_the_backslashes_google_docs_adds_count_for_nothing():
    plain, saved = "[p.7 | scan]\nArt. 12. The rent_free term\n", "\\[p\\.7 \\| scan\\]\nArt. 12\\. The rent\\_free term\n"
    for text in (plain, saved):
        got = places(text, "12. the rent_free", heading="[p.7 |")
        assert got["found"] == 1 and got["places"] == [
            {"offset": 0, "heading": text.split("\n")[0], "text": text}]
    # One in the words looked for is looked for.
    assert places("C:\\new", "c:\\new")["found"] == 1 and places("C:new", "c:\\new")["found"] == 0


def test_the_largest_place_fits_beside_the_largest_details():
    # A lone surrogate makes every other character of the result an escape of up to twelve bytes.
    wide = "\U0001f600"
    base = {"title": "\ud800" + wide * 299, "link": "https://drive.example/" + "a" * 100}
    text = wide * 5_000 + "word" + wide * 5_000
    result = content.places_result(base, text=text, phrase=wide * 200, heading=wide, again=content.UNCONFIRMED)
    assert len(result.encode("utf-8")) <= LIMIT and json.loads(result)["places"]


def test_rows_of_backslashes_are_searched_at_once_and_counted_right():
    started = time.perf_counter()
    for count in (25, 100):
        row = "\\" * count
        assert places(row * 2 + "x\nword", row + "y")["found"] == 0
        assert places(row * 2 + "x\nword", "word", heading=row + "y")["places"][0]["heading"] is None
    assert time.perf_counter() - started < 2
    assert places("\\path\\" * 2, "\\path\\")["found"] == 2


def test_a_heading_mark_with_a_space_needs_the_space_on_its_line():
    for end in ("\n", "\r\n"):
        text = end.join(["# Good", "#", "more", "filler", "lines", "word"])
        assert places(text, "word", heading="# ")["places"][0]["heading"] == "# Good"


def test_a_place_longer_than_its_piece_says_where_it_ends():
    text = "a" + " " * 25_000 + "b"
    (place,) = places(text, "a b")["places"]
    assert place == {"offset": 0, "text": text[:content.LONGEST_PLACE], "phrase_ends_at": len(text)}
