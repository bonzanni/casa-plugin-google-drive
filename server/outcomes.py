"""The outcome of a write, decided from the write's own answer and nothing else (design 7.2).

Done only on Google's receipt for that write. Not done only when the write was never taken: the
rows of the two tables that say so, and no other. Everything else is not confirmed, with whatever
Google, the library or the CLI said, passed on as it came and never sorted by what it says."""
import json
import re
from collections.abc import Callable
from dataclasses import dataclass
from enum import StrEnum

from casa_google_signin import (ConfirmationRequired, GoogleQuotaExceeded, GoogleSignInNeeded, GoogleToolError,
                                GoogleUnavailable)

import content
import drive_shape
from cli_run import CliRun, Refused

# After a write that is not confirmed: where to look for it is the tool's to say (`look`), LOOK by default.
CHECK = ("If those words say why Google refused, nothing was changed. Otherwise the change may have happened:"
         " look ({look}) before trying again.")
LOOK = "read the file or its details, list the folder"
CHECK_LINE = CHECK.format(look=LOOK)
TWIN_LINE = "For a new file or a copy, not finding it proves nothing yet, and a second attempt may leave two files."

_PROGRAM = "Google's file-transfer program"
_ASKED = ("Google asked for a confirmation this plugin does not give; nothing was done."
          " It is the user's to do in Drive.")
_NOT_STARTED = "Google's file-transfer program was not started."
WRONG_TYPE = "Google made a file of type {made}, and {asked} was asked for."

# What makes an answer that tool's receipt: fields that are non-empty strings, or exactly `{}` (measured).
_RECEIPT_FIELDS = {
    "create_file": ("id", "mimeType"),
    "update_file": ("id", "mimeType"),
    "copy_file": ("id", "mimeType"),
    "upload_file_revision": ("fileEtag", "id"),
    "share_file_by_link": ("shareableLink",),
    "trash_file": (),
    "share_file": (),
    "add_comment_reply": ("postId",),
    "resolve_comment_thread": (),
}

# A Drive file ID, the one thing a receipt's `id` can be. What the launcher leaves for a byte it could not
# decode is not in it.
_DRIVE_ID = re.compile(r"[A-Za-z0-9_-]+")
_JSON = json.JSONDecoder()

# The CLI's own error line, the first of its stderr: `Error: ... failed (status N): ...`.
_STATUS_LINE = re.compile(r"Error: [^\n]*? failed \(status ([0-9]{1,9})\):")


class Outcome(StrEnum):
    DONE = "done"
    NOT_DONE = "not done"
    NOT_CONFIRMED = "not confirmed"


@dataclass(frozen=True)
class Written:
    outcome: Outcome
    receipt: dict | None    # Google's receipt, when the outcome is done; None otherwise
    words: str              # what Google or the library said, as it came; "" when nothing usable came
    go_on: bool             # whether update_files may go on to its next item
    said_by: str = "Google"  # "" for a sentence the plugin composed itself


# Given Google's answer to a write: None when it is that write's receipt, else the words to pass on ("" for none).
Judge = Callable[[dict], str | None]


class NotDone(ValueError):
    """The write was never taken. The text begins `Not done:`."""


class NotConfirmed(ValueError):
    """Nothing proves the write happened, and nothing proves it did not. The text begins `Not confirmed:`."""


def raise_unless_done(w: Written, *, what: str, twin_risk: bool = False, look: str = "") -> dict:
    """The receipt of a write that is done; anything else is raised, in its fixed words. A write that is not
    confirmed says where to look for it: `look`, or LOOK when that is empty."""
    if w.outcome is Outcome.DONE:
        return w.receipt
    if w.outcome is Outcome.NOT_DONE:
        raise NotDone(f"Not done: {what}. {w.words}")
    raise NotConfirmed(
        f"Not confirmed: {what}."
        + (f" {w.said_by} said: {w.words}" if w.words and w.said_by
           else f" {w.words}" if w.words else " Google gave no usable answer.")
        + " " + CHECK.format(look=look or LOOK) + (" " + TWIN_LINE if twin_risk else ""))


def is_receipt(write: str, result: dict) -> bool:
    """Whether `result` is the receipt the plugin's tool `write` gets from Google."""
    fields = _RECEIPT_FIELDS.get(write)
    if fields is None or not isinstance(result, dict):
        return False
    if not fields:
        return result == {}
    if "id" in fields and not _is_drive_id(result.get("id")):
        return False
    return all(isinstance(result.get(field), str) and result[field] for field in fields)


def _is_google_type(kind) -> bool:
    """Whether a type is one of Google's own, in any case: MIME types are case-insensitive."""
    return isinstance(kind, str) and drive_shape.is_google_file(kind.lower())


def _is_drive_id(value) -> bool:
    return isinstance(value, str) and _DRIVE_ID.fullmatch(value) is not None


def sizes_agree(result: dict, sent_bytes: int) -> bool:
    """Whether the receipt names, as a string of digits, exactly the number of bytes sent. Never raises."""
    digits = _size_digits(result)
    # Compared as written, not turned into a number: Python refuses to read a very long one.
    return digits is not None and (digits.lstrip("0") or "0") == str(sent_bytes)


def _size_digits(result) -> str | None:
    """The receipt's `fileSize` when it is a string of ASCII digits, the recorded shape; None for anything else."""
    size = result.get("fileSize") if isinstance(result, dict) else None
    return size if isinstance(size, str) and size.isascii() and size.isdigit() else None


# The help text the program prints after an error, from its first lines on. In JSON a line break is written as
# an escape, so no text of Google's inside its answer can look like this.
_HELP = re.compile(r"^Usage:\r?\n  gwscli .*", re.MULTILINE | re.DOTALL)


def cli_words(run: CliRun) -> str:
    """What a failed run said, from its standard error alone, without the program's help text.

    Standard output is never passed on: it is where the program prints receipts, which hold a
    file's new token, whole or broken off."""
    if not run.reached:
        return ""           # the text is then Python's or the launcher's, not the program's
    try:
        return _written_again(run.stderr, json.loads(run.stderr))
    except RecursionError:
        return ""           # JSON nested too deep to read through cannot be filtered either
    except ValueError:
        pass                # no JSON, or JSON with a \u escape in it: the program's own text
    if run.stderr_cut and run.stderr.lstrip().startswith(("{", "[")):
        return ""           # JSON that was cut cannot be filtered
    return _HELP.sub("", _objects_without_tokens(run.stderr))


def without_token_objects(text: str) -> str:
    """`text` that Google or its program said, for a result: see `_objects_without_tokens`."""
    return _objects_without_tokens(text)


def _objects_without_tokens(text: str) -> str:
    """The text with every JSON object in it written again without its tokens.

    The CLI prints Google's answer after its own error line and its help text after that. From
    an object that cannot be read, nothing is passed on: where it ends is not known. Nor from one
    with a `\\u` escape in it, nor what follows it."""
    kept, at = [], 0
    while (start := text.find("{", at)) != -1:
        kept.append(text[at:start])
        try:
            answer, at = _JSON.raw_decode(text, start)
            kept.append(_written_again(text[start:at], answer, indent=2))        # as the CLI prints it
        except (ValueError, RecursionError):
            return "".join(kept)
    return "".join(kept) + text[at:]


def _written_again(source: str, answer, **layout) -> str:
    """`answer`, which was read from `source`, written again as JSON without its tokens.

    Raises ValueError when the source holds a `\\u` escape. Reading turns one into the character it
    stands for, and writing would spell that character out: text the program never printed. The
    launcher takes the access token out of what was printed, as it was printed, and nothing after
    it may put one together. The other escapes stand for no character a token is made of (letters,
    digits, `.`, `_`, `-`), so a body with those is written again."""
    if "\\u" in source:
        raise ValueError("JSON with a \\u escape in it is not written again")
    return json.dumps(content.without_tokens(answer), **layout)


def cli_status(run: CliRun) -> int | None:
    """The status number in the CLI's own error line, None when there is none. Google's sentence is never read."""
    line = _STATUS_LINE.match(run.stderr) if run.reached else None
    return int(line.group(1)) if line else None


def _no_json(constant: str):
    """NaN, Infinity and -Infinity: Python reads them, JSON has no such thing."""
    raise ValueError(f"{constant} is not JSON")


_NOTHING_USABLE = Written(Outcome.NOT_CONFIRMED, None, "", False)


def of_tool_call(write: str, *, result: dict | None = None, error: BaseException | None = None,
                 sent_bytes: int | None = None, convert_asked: bool = False, asked_type: str = "",
                 judge: Judge | None = None) -> Written:
    """The outcome of a write sent as one tool call: what `GoogleMcp.call` returned or raised.

    `sent_bytes` is the size of the content a create carried, `convert_asked` whether Google was
    asked to make a Google file of it, and `asked_type` the type the create asked for ("" for a write
    that is no create of content): see `held_to`. `judge`, for a write to another server than Drive's,
    decides in their place whether an answer is the receipt: done when it returns None, otherwise not
    confirmed with its words; a judge that raises gives no words. What was raised is decided as always."""
    if error is not None:
        # By the exact class: one the plugin does not know says nothing about whether the write was taken.
        kind = type(error)
        if kind is ConfirmationRequired:
            return Written(Outcome.NOT_DONE, None, _ASKED, True, "")
        if kind in (GoogleSignInNeeded, GoogleUnavailable):
            return Written(Outcome.NOT_DONE, None, str(error), False)
        if kind is GoogleToolError:
            return Written(Outcome.NOT_CONFIRMED, None, str(error), True)
        if kind is GoogleQuotaExceeded:
            return Written(Outcome.NOT_CONFIRMED, None, str(error), False)
        return _NOTHING_USABLE
    if judge is not None:
        try:
            words = judge(result)
        except Exception:
            words = ""
        if words is None:
            return Written(Outcome.DONE, result, "", True)
        return Written(Outcome.NOT_CONFIRMED, None, words, True)
    return _of_answer(write, result, sent_bytes, convert_asked, asked_type)


def of_cli_run(write: str, run: CliRun | None, *, refused: Refused | None = None,
               sent_bytes: int | None = None, convert_asked: bool = False, asked_type: str = "") -> Written:
    """The outcome of a write carried by Google's CLI. The first condition that fits decides."""
    if refused is not None or not run.started:
        # Whatever a refusal says, and it can be about the plugin's own state, the words here are these.
        return Written(Outcome.NOT_DONE, None, _NOT_STARTED, True, "")
    if run.timed_out or run.exit_code is None or run.exit_code < 0:
        return _NOTHING_USABLE
    if run.reached and run.exit_code == 0:
        if run.stdout_cut:
            return _NOTHING_USABLE
        try:
            printed = json.loads(run.stdout, parse_constant=_no_json)
        except (ValueError, RecursionError):
            return _NOTHING_USABLE
        return _of_answer(write, printed, sent_bytes, convert_asked, asked_type)
    words = cli_words(run)
    if words.strip():
        return Written(Outcome.NOT_CONFIRMED, None, words, True, _PROGRAM)
    return _NOTHING_USABLE          # no words that can be passed on: none, blanks, JSON that cannot be filtered


# What `held_to` decides a receipt is held to.
MADE, WRONG, SIZE = "made", "wrong type", "size"


def held_to(asked_type: str, convert_asked: bool, received) -> str:
    """What a create's receipt is held to, by the type the create asked for, whether it asked Google to
    convert, and the type the receipt names. Every type is compared in lower case.

    | asked for       | conversion | the receipt names            | held to                         |
    |-----------------|------------|------------------------------|---------------------------------|
    | a Google type T | either     | T                            | MADE: done, size not compared   |
    | a Google type T | either     | any other type               | WRONG: not confirmed, any size  |
    | another type R  | no         | R                            | SIZE: done at the bytes sent    |
    | another type R  | no         | any other type               | WRONG: not confirmed, any size  |
    | another type R  | yes        | a Google type, not a folder  | MADE: done, size not compared   |
    | another type R  | yes        | R                            | SIZE: done at the bytes sent    |
    | another type R  | yes        | any other type, or a folder  | WRONG: not confirmed, any size  |
    | nothing         |            | any type                     | SIZE (a write that is no create)|

    A Google file's size is never the bytes sent, so a Google file that was asked for is not held to
    it. Asked to convert, Google keeps as it was sent what it has no Google type for, and that file
    is of the type and as many bytes as were sent. A folder holds no content, so it is never what
    content became. Only a write that carried content is held to the size (`_of_answer`)."""
    if not asked_type:
        return SIZE
    asked = asked_type.lower()
    kind = received.lower() if isinstance(received, str) else None
    if _is_google_type(asked):
        return MADE if kind == asked else WRONG
    if convert_asked and _is_google_type(received) and kind != drive_shape.FOLDER:
        return MADE
    return SIZE if kind == asked else WRONG


def _of_answer(write: str, answer, sent_bytes: int | None, convert_asked: bool, asked_type: str = "") -> Written:
    """Done on that tool's receipt, as `held_to` decides; not confirmed otherwise."""
    if not is_receipt(write, answer):
        return _NOTHING_USABLE
    held = held_to(asked_type, convert_asked, answer.get("mimeType"))
    if held == WRONG:
        return Written(Outcome.NOT_CONFIRMED, None,
                       WRONG_TYPE.format(made=answer.get("mimeType"), asked=asked_type.lower()), True, "")
    if held == SIZE and sent_bytes is not None and not sizes_agree(answer, sent_bytes):
        got = _size_digits(answer)
        words = (f"The file's size reads {got} bytes and {sent_bytes} were sent." if got is not None
                 else f"Google's receipt names no readable size; {sent_bytes} bytes were sent.")
        return Written(Outcome.NOT_CONFIRMED, None, words, True, "")
    return Written(Outcome.DONE, answer, "", True)
