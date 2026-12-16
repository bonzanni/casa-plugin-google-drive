"""When a read may be the basis for replacing a file, and text edits: pure functions.

A replacement token is a file's `etag`. It leaves the plugin in a result only through
`text_result` and `result_with_token`, which write it last and only when the caller gives no
reason against it; `without_tokens` takes it out of everything else (section 7.6 of the design)."""
import json
import re
from bisect import bisect_right
from enum import StrEnum

# Bytes of the complete serialised result. The caller's transport is the Claude Code CLI, which
# runs Casa's plugin MCP servers (Casa pins @anthropic-ai/claude-code 2.1.293 in its Dockerfile
# and sets no MAX_MCP_OUTPUT_TOKENS: ha-casa-app, searched 2026-12-14). Its documentation
# (code.claude.com/docs/en/mcp, "MCP output limits and warnings", and docs/en/env-vars, read
# through Context7 on 2026-12-14): an MCP tool result over 25,000 tokens (MAX_MCP_OUTPUT_TOKENS'
# default), or a text result over 50,000 characters from a tool without the
# anthropic/maxResultSizeChars annotation, is saved to a file and replaced in the conversation
# by a message naming that file. The caller would then not hold the text as returned. The
# documentation does not say how the CLI counts tokens; not checked. The result is json.dumps
# without ensure_ascii and is counted as UTF-8 (`as_json`): a character is at least one byte (and
# never fewer bytes than UTF-16 units, should characters be counted that way), and a token
# covers at least one byte. So 24,000 bytes is at most 24,000 characters and at most 24,000
# tokens, under both limits however the text tokenises. The same holds for the escaped form a
# result falls back to (an escape is six ASCII bytes for one character). 40,000 was not: at one
# token per byte (digits, symbols) it passes 25,000 tokens.
WHOLE_TEXT_LIMIT = 24_000

_TOKEN_KEYS = ("etag", "fileEtag")

OLD_TEXT_EMPTY = "old_text is empty. Give the piece of text to replace, copied exactly from the file."
OLD_TEXT_ABSENT = ("old_text is in the file 0 times and has to be there exactly once."
                   " Read the file again and copy the piece to replace exactly.")
OLD_TEXT_REPEATED = ("old_text is in the file {places} times and has to be there exactly once."
                     " Give a longer piece, one that is there only once.")
ADDITION_EMPTY = "The text to add is empty."
MORE_TEXT = ("The text goes on: read_file_content with offset {offset} gives the next part. Every part must show the"
             " same modifiedTime and size; if one differs, the file changed, so read it again from offset 0.")
PAST_THE_END = "The text has {length} characters, so there is nothing at this offset."
NOT_THE_END = ("The bytes received do not match the size Drive reports, so the file may go on past this text."
               " Read it again.")
CHANGED_DURING = ("The file changed while this part was read (its modifiedTime or size changed), so the part may"
                  " mix two versions. Read it again from offset 0.")
UNCONFIRMED = ("Which version of the file this part comes from could not be checked after it was read. Read it"
               " again with the same offset.")

# A phrase looked for in a text: how many places one result shows, and how much of the text around each.
MOST_PLACES = 20
LINES_AROUND = 2
CHARACTERS_AROUND = 300
LONGEST_PLACE = 1_200
LONGEST_HEADING = 200
MORE_PLACES = ("There are more places: read_file_content with the same find and offset {offset} gives the next. Every"
               " result must show the same modifiedTime and size; if one differs, the file changed, so start again"
               " from offset 0.")
NOWHERE = ("The phrase is not in the text{where}. Capitals, line breaks, how much space is between two words and a"
           " backslash before a sign make no difference; anything else does. Try a shorter piece, as a word can be"
           " split by a hyphen at the end of a line.")


class NoToken(StrEnum):
    """Why a result carries no replacement token: the one line it gives instead."""
    PARTIAL = "Only part of the text is shown, so this read cannot be the basis for replacing the file."
    NOT_UTF8 = "This file's text is not valid UTF-8, so it cannot be edited as text."
    SIZE_UNKNOWN = "Drive did not report this file's size, so the read cannot be proven whole."
    # Either way: a file that grew between the two reads arrives longer, not shorter.
    SHORT = ("The number of bytes received differs from the size Drive reported, so this read cannot be the basis"
             " for replacing the file.")
    RENDERING = "This is Google's rendering of the file, not its content."
    PLACES = "These are pieces of the text, so this search cannot be the basis for replacing the file."
    EXPORT = ("This is an export, not the file itself, so the file cannot be replaced with it. A Google Doc or Sheet"
              " is changed in place, with the Docs and Sheets tools.")
    OLD_REVISION = "This is an older revision, not the current file."
    TOO_LARGE = "The file is larger than this plugin can upload here, so it cannot be replaced."
    NO_ETAG = "Google gave no version token for this file, so this read is not a basis for replacing it."


def is_whole(data: bytes, reported_size: int | None) -> bool:
    """Read whole is established, not assumed: as many bytes as Drive reports for the file."""
    return reported_size is not None and len(data) == reported_size


def exact_text(data: bytes) -> str | None:
    """These bytes as text that encodes back to them, or None when they are not UTF-8.

    Line endings are not translated and a byte-order mark stays, as its character."""
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        return None


def as_data(answer: dict) -> dict:
    """An answer that came as text only, `{"text": <a JSON object>}`, as that object; any other unchanged."""
    if isinstance(answer, dict) and list(answer) == ["text"] and isinstance(answer["text"], str):
        try:
            parsed = json.loads(answer["text"])
        except (ValueError, RecursionError):
            return answer
        if isinstance(parsed, dict):
            return parsed
    return answer


def without_tokens(obj):
    """A copy of a JSON value without its `etag` and `fileEtag` keys, at any depth. For results only."""
    if isinstance(obj, dict):
        return {key: without_tokens(value) for key, value in obj.items() if key not in _TOKEN_KEYS}
    if isinstance(obj, (list, tuple)):  # json writes a tuple as a list
        return [without_tokens(item) for item in obj]
    return obj


def _ended(result: dict, etag: str | None, why_not: NoToken | None) -> str:
    """The one place a token is written into a result: last, and never beside a reason."""
    if why_not is not None:
        result["replaceable"] = why_not.value
    elif etag:
        result["etag"] = etag
    return as_json(result)


def as_json(value) -> str:
    """`value` as JSON with its text as itself, so that its size is counted in UTF-8, not in escapes; escaped
    when it holds a character UTF-8 cannot carry (a lone surrogate, which Google's JSON can hold)."""
    written = json.dumps(value, ensure_ascii=False)
    try:
        written.encode("utf-8")
    except UnicodeEncodeError:
        return json.dumps(value)
    return written


def result_with_token(base: dict, *, etag: str | None, why_not: NoToken | None) -> str:
    """`base` without Google's tokens and then, last, the token or the reason there is none."""
    return _ended(without_tokens(base), etag, why_not)


def is_cut(base: dict, *, text: str, etag: str | None, why_not: NoToken | None) -> bool:
    """Whether `text_result` would cut this read from the start: the whole of it is over the limit."""
    return _size(_ended({**without_tokens(base), "text": text}, etag, why_not)) > WHOLE_TEXT_LIMIT


def text_result(base: dict, *, text: str, etag: str | None, why_not: NoToken | None, offset: int = 0,
                complete: bool = True, again: str | None = None) -> str:
    """`base` without Google's tokens, the text from `offset` (in characters) and then, last, the token or
    the reason there is none.

    A read from an offset is a part, whatever its length: it carries no token. A part ends at the end of the
    file only when the text is `complete` (the bytes matched Drive's size); else where it stops says so.
    `again` is a part's doubt about its version: it then says that, and neither where to go on nor the end. A
    result that would be over
    WHOLE_TEXT_LIMIT with all of the text from `offset` gets as much of it as fits, no token, and the offset
    to read on from: what the caller holds is then not the file. No result is over the limit: details too
    long to leave room for any text are cut as well."""
    if offset or again:
        etag, why_not = None, why_not or NoToken.PARTIAL
    rest = text[offset:]
    shown = {**without_tokens(base), "text": rest}
    if again:
        shown["more"] = again
    elif offset and not complete:
        shown["more"] = NOT_THE_END             # what arrived ends here, not necessarily the file
    elif offset and not rest:
        shown["end"] = PAST_THE_END.format(length=len(text))
    whole = _ended(dict(shown), etag, why_not)
    if _size(whole) <= WHOLE_TEXT_LIMIT:
        return whole
    part = {**{key: value for key, value in shown.items() if key != "more"}, "text": "", "truncated": True,
            "total_bytes": len(text.encode("utf-8"))}

    def cut(key: str, value: str) -> dict:
        """The part with `key` set to `value` and, when its text stops short, where the next part starts."""
        candidate = {**part, key: value}
        if again:
            candidate["more"] = again
        elif len(candidate["text"]) < len(rest):
            candidate["more"] = MORE_TEXT.format(offset=offset + len(candidate["text"]))
        return candidate

    def fits(key: str, value: str) -> bool:
        return _size(_ended(cut(key, value), None, NoToken.PARTIAL)) <= WHOLE_TEXT_LIMIT

    # Details too long for the limit even with no text: the largest is cut to fit, or left out when it is no text.
    details = [key for key in part if key not in ("text", "truncated", "total_bytes")]
    while details and not fits("text", ""):
        key = max(details, key=lambda detail: _size(as_json(part[detail])))
        if isinstance(part[key], str) and part[key]:
            part[key] = _longest(part[key], len(part[key]), lambda piece: fits(key, piece))
        else:
            del part[key]
            details.remove(key)
    # As much of the text as fits. The whole of it is no cut.
    text_shown = _longest(rest, len(rest) - 1, lambda piece: fits("text", piece))
    return _ended(cut("text", text_shown), None, NoToken.PARTIAL)


def _pattern(words: str, blank: str) -> str:
    """A pattern for `words` as they are, with `blank` for each run of white space. A backslash the text has before
    a sign counts for nothing: Google Docs puts them in Markdown it saves (`\\[p\\.7\\]`)."""
    # Never an optional backslash before a backslash: a row of them would match in countless ways.
    return "".join(blank if piece.isspace() else re.escape(piece) if piece.isalnum() or piece == "\\"
                   else r"\\?" + re.escape(piece) for piece in re.findall(r"\s+|[^\W_]+|.", words))


def places_result(base: dict, *, text: str, phrase: str, heading: str = "", offset: int = 0, complete: bool = True,
                  again: str | None = None) -> str:
    """`base` without Google's tokens and the places from `offset` on where `phrase` is in the text, each with
    the lines around it and the offset that piece starts at. Never a token: pieces are not the file.

    With `heading`, each place also names the nearest line that starts with it, at or above the place. Capitals
    make no difference, and any space or line break matches any other. A place inside a piece already shown is
    counted and not shown again; one with so much white space in it that its piece ends first says where it ends. `complete` and `again` are as in `text_result`."""
    wanted = re.compile(_pattern(phrase.strip(), r"\s+"), re.IGNORECASE)
    headings = [line.start() for line in re.finditer("^" + _pattern(heading, r"[^\S\r\n]+"), text,
                                                     re.IGNORECASE | re.MULTILINE)] if heading else []
    doubts = [again] if again else [] if complete else [NOT_THE_END]

    def result(found: int, places: list[dict], next_offset: int | None) -> str:
        shown = {**without_tokens(base), "found": found, "places": places}
        if not found and not doubts:            # what did not arrive, or changed, may hold it
            shown["end"] = NOWHERE.format(where=f" from offset {offset} on" if offset else "")
        going_on = [MORE_PLACES.format(offset=next_offset)] if next_offset is not None and not again else []
        if going_on or doubts:
            shown["more"] = " ".join(going_on + doubts)
        return _ended(shown, None, NoToken.PLACES)

    def place(match: re.Match, start: int, end: int) -> dict:
        above = bisect_right(headings, match.start())
        line = text[headings[above - 1]:headings[above - 1] + LONGEST_HEADING].split("\n")[0].rstrip() if above else None
        return {"offset": start, **({"heading": line} if heading else {}), "text": text[start:end],
                **({"phrase_ends_at": match.end()} if match.end() > end else {})}

    found, places, shown_to, next_offset = 0, [], 0, None
    for match in wanted.finditer(text, offset):
        found += 1
        if next_offset is not None or match.end() <= shown_to:
            continue
        start, end = _around(text, *match.span())
        longer = [*places, place(match, start, end)]
        # Weighed with the longest numbers the result can hold. One place always fits.
        if places and (len(longer) > MOST_PLACES or _size(result(len(text), longer, len(text))) > WHOLE_TEXT_LIMIT):
            next_offset = match.start()
        else:
            places, shown_to = longer, end
    return result(found, places, next_offset)


def _around(text: str, start: int, end: int) -> tuple[int, int]:
    """Where the piece shown for a match starts and ends: its own lines and LINES_AROUND on each side, within
    CHARACTERS_AROUND of the match and no longer than LONGEST_PLACE."""
    first = low = max(0, start - CHARACTERS_AROUND)
    at = start
    for _ in range(LINES_AROUND + 1):
        at = text.rfind("\n", low, at)
        if at == -1:
            first = low
            break
        first = at + 1
    last = high = min(len(text), end + CHARACTERS_AROUND, first + LONGEST_PLACE)
    at = end - 1
    for _ in range(LINES_AROUND + 1):
        at = text.find("\n", at + 1, high)
        if at == -1:
            last = high
            break
        last = at
    return first, last


def _longest(text: str, most: int, fits) -> str:
    """The longest start of `text`, of at most `most` characters, that fits; "" when none does.

    A str is cut between characters."""
    low, high = 0, most + 1
    while high - low > 1:
        middle = (low + high) // 2
        if fits(text[:middle]):
            low = middle
        else:
            high = middle
    return text[:low]


def _size(serialised: str) -> int:
    return len(serialised.encode("utf-8"))


class EditRefused(ValueError):
    """No edit was built; the text says why."""


def edited(text: str, *, old_text: str, new_text: str) -> str:
    """`text` with the one place `old_text` is at replaced by `new_text`, nothing else touched."""
    if not old_text:
        raise EditRefused(OLD_TEXT_EMPTY)
    places = _places(text, old_text)
    if not places:
        raise EditRefused(OLD_TEXT_ABSENT)
    if len(places) > 1:
        raise EditRefused(OLD_TEXT_REPEATED.format(places=len(places)))
    at = places[0]
    return text[:at] + new_text + text[at + len(old_text):]


def _places(text: str, piece: str) -> list[int]:
    """Every position at which `piece` starts in `text`, overlapping ones included: "aa" is in "aaa" twice."""
    places = []
    at = text.find(piece)
    while at != -1:
        places.append(at)
        at = text.find(piece, at + 1)
    return places


def appended(text: str, addition: str) -> str:
    """`text` with `addition` at its end, nothing put between."""
    if not addition:
        raise EditRefused(ADDITION_EMPTY)
    return text + addition
