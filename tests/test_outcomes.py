"""The outcome of a write: done on Google's receipt, not done when never taken, otherwise not confirmed."""
import asyncio
import dataclasses
import itertools
import json
from pathlib import Path

import pytest
from casa_google_signin import (ConfirmationRequired, GoogleQuotaExceeded, GoogleSignInNeeded, GoogleToolError,
                                GoogleUnavailable, GoogleWriteUnconfirmed)

import cli_run
import outcomes
from cli_run import CliRun, Refused
from drive_config import CONFIG
from outcomes import NotConfirmed, NotDone, Outcome, Written

FIXTURES = Path(__file__).parent / "fixtures"
PROGRAM = "Google's file-transfer program"
NOT_STARTED = "Google's file-transfer program was not started."
ASKED = ("Google asked for a confirmation this plugin does not give; nothing was done."
         " It is the user's to do in Drive.")
CHECK = ("If those words say why Google refused, nothing was changed. Otherwise the change may have happened:"
         " look (read the file or its details, list the folder) before trying again.")
TWIN = "For a new file or a copy, not finding it proves nothing yet, and a second attempt may leave two files."
WRITES = ("create_file", "update_file", "copy_file", "upload_file_revision", "trash_file", "share_file",
          "share_file_by_link")
# The fields that make each recorded receipt that tool's receipt.
REQUIRED = {"create_file": ("id", "mimeType"), "update_file": ("id", "mimeType"), "copy_file": ("id", "mimeType"),
            "upload_file_revision": ("fileEtag", "id")}
STALE = "The provided etag does not match the item's current etag."
SENTINEL = "SENTINEL-TOKEN"
DEEP = "[" * 5_000 + "]" * 5_000     # JSON nested deeper than Python reads


def load(name):
    return json.loads((FIXTURES / f"{name}.json").read_text())


def cli(name=None, **changes) -> CliRun:
    """A run that reached the program and ended by itself: a recorded one, or one that printed nothing and exited 0."""
    recorded = load(name) if name else {"exit": 0, "stdout": "", "stderr": ""}
    run = CliRun(started=True, exit_code=recorded["exit"], stdout=recorded["stdout"], stderr=recorded["stderr"],
                 stdout_cut=False, stderr_cut=False, timed_out=False, reached=True, not_started="")
    return dataclasses.replace(run, **changes)


def done(receipt):
    return Written(Outcome.DONE, receipt, "", True)


def not_confirmed(words="", go_on=False, said_by="Google"):
    return Written(Outcome.NOT_CONFIRMED, None, words, go_on, said_by)


def not_done(words, go_on, said_by="Google"):
    return Written(Outcome.NOT_DONE, None, words, go_on, said_by)


def tool_error(name):
    """The recorded answer marked as an error, as the library raises it."""
    return GoogleToolError(load(name)["content"][0]["text"])


def too_large():
    recorded = load("http_413")
    return GoogleToolError(CONFIG.texts.mcp_tool_refused.format(tool="create_file", status=recorded["status"],
                                                                detail=recorded["body"]))


def both_routes(write, receipt, **kwargs):
    """The same receipt as a tool call's result and as what the CLI printed before it exited 0."""
    return [outcomes.of_tool_call(write, result=receipt, **kwargs),
            outcomes.of_cli_run(write, cli(stdout=json.dumps(receipt)), **kwargs)]


# --- the names and the fixed lines ---

def test_the_three_outcomes_and_the_fixed_lines():
    assert {outcome.name: outcome.value for outcome in Outcome} == {
        "DONE": "done", "NOT_DONE": "not done", "NOT_CONFIRMED": "not confirmed"}
    assert outcomes.CHECK_LINE == CHECK and outcomes.TWIN_LINE == TWIN
    assert issubclass(NotDone, ValueError) and issubclass(NotConfirmed, ValueError)
    assert not issubclass(NotDone, NotConfirmed) and not issubclass(NotConfirmed, NotDone)
    assert Written(Outcome.DONE, {}, "", True).said_by == "Google"
    with pytest.raises(dataclasses.FrozenInstanceError):
        done({}).outcome = Outcome.NOT_DONE


# --- the two tables ---

def test_each_row_of_the_tool_call_table():
    created, link = load("create_file"), load("share_file_link")
    # A receipt, and (when the bytes sent are given) the size sent.
    assert outcomes.of_tool_call("create_file", result=created) == done(created)
    assert outcomes.of_tool_call("create_file", result=created, sent_bytes=35) == done(created)
    assert outcomes.of_tool_call("trash_file", result=load("trash_file")) == done({})
    assert outcomes.of_tool_call("share_file", result=load("share_file_person")) == done({})
    assert outcomes.of_tool_call("share_file_by_link", result=link) == done(link)
    assert outcomes.of_tool_call("create_file", result=created).receipt is created
    # A receipt of another size.
    assert outcomes.of_tool_call("create_file", result=created, sent_bytes=34) == not_confirmed(
        "The file's size reads 35 bytes and 34 were sent.", go_on=True, said_by="")
    # A dict that is not the receipt, and nothing at all.
    assert outcomes.of_tool_call("create_file", result={}) == not_confirmed()
    assert outcomes.of_tool_call("create_file", result={"text": json.dumps(created)}) == not_confirmed()
    assert outcomes.of_tool_call("create_file") == not_confirmed()
    # Google asked.
    asked = ConfirmationRequired("trash_file", {"fileId": "a"}, ["ALLOW_ONCE"], "Google asks before this.")
    assert outcomes.of_tool_call("trash_file", error=asked) == not_done(ASKED, True, said_by="")
    # No attempt was made.
    assert outcomes.of_tool_call("update_file", error=GoogleSignInNeeded("Sign in again.")) == not_done(
        "Sign in again.", False)
    assert outcomes.of_tool_call("update_file", error=GoogleUnavailable("No answer.")) == not_done("No answer.", False)
    # Google's words.
    assert outcomes.of_tool_call("upload_file_revision", error=tool_error("error_stale_etag")) == not_confirmed(
        STALE, go_on=True)
    assert outcomes.of_tool_call("create_file", error=too_large()) == not_confirmed(str(too_large()), go_on=True)
    assert str(too_large()).startswith("Google refused create_file (HTTP 413): <!DOCTYPE html>")
    quota = GoogleQuotaExceeded(CONFIG.texts.mcp_quota)
    assert outcomes.of_tool_call("update_file", error=quota) == not_confirmed(CONFIG.texts.mcp_quota)
    # Nothing usable.
    unconfirmed = GoogleWriteUnconfirmed(CONFIG.mcp.unconfirmed_text)
    assert outcomes.of_tool_call("update_file", error=unconfirmed) == not_confirmed()
    assert outcomes.of_tool_call("update_file", error=RuntimeError("the connection broke")) == not_confirmed()
    # What was raised decides, whatever came with it.
    assert outcomes.of_tool_call("create_file", result=created, error=unconfirmed) == not_confirmed()
    assert outcomes.of_tool_call("create_file", result=created, error=Silent()) == not_confirmed()


def test_each_row_of_the_cli_table():
    revision, created = json.loads(load("cli_revision")["stdout"]), json.loads(load("cli_create")["stdout"])
    printed = load("cli_revision")["stdout"]
    # Never started: refused before anything, or the launcher's proof.
    for refused in (Refused("The value given for fileId is empty or begins with '-'."),
                    Refused("Google's file-transfer program is not run on an event loop in debug mode.")):
        assert outcomes.of_cli_run("upload_file_revision", None, refused=refused) == not_done(
            NOT_STARTED, True, said_by="")
    for why in ("exec", "parent", "launch"):
        never = cli("cli_revision", started=False, reached=False, not_started=why)
        assert outcomes.of_cli_run("upload_file_revision", never) == not_done(NOT_STARTED, True, said_by="")
    # The time limit, a signal, the plugin's own reading failed: whatever was printed.
    for run in (cli(timed_out=True, exit_code=-9, stdout="Uploading 1 of 3 parts\n"),
                cli(timed_out=True, exit_code=0, stdout=printed),
                cli(timed_out=True, exit_code=1, stderr="reading input"),
                cli(exit_code=-15, stdout=printed, stderr="Terminated"),
                cli(exit_code=None, stdout=printed)):
        assert outcomes.of_cli_run("upload_file_revision", run) == not_confirmed()
    # Exit status 0 and the receipt.
    assert outcomes.of_cli_run("upload_file_revision", cli("cli_revision")) == done(revision)
    assert outcomes.of_cli_run("create_file", cli("cli_create")) == done(created)
    assert outcomes.of_cli_run("create_file", cli("cli_create"), sent_bytes=6) == done(created)
    # Exit status 0 and a receipt of another size.
    assert outcomes.of_cli_run("create_file", cli("cli_create"), sent_bytes=7) == not_confirmed(
        "The file's size reads 6 bytes and 7 were sent.", go_on=True, said_by="")
    # Exit status 0 and anything else: no JSON, a receipt followed by more, a cut output, another tool's receipt.
    padded = printed + "x" * (cli_run.OUTPUT_CAP - len(printed))
    for run in (cli(stdout="Done.\n"), cli(stdout=""), cli(stdout=printed + "Done.\n"),
                cli(stdout=padded, stdout_cut=True), cli(stdout=printed, stdout_cut=True),
                cli(stdout=printed[:-2]), cli(stdout="[" + printed + "]"), cli(stdout="{}"), cli(stdout="5"),
                cli("cli_create"), cli(stdout=DEEP), cli(stdout="[" * 5_000 + printed + "]" * 5_000),
                cli(stdout='{"id": ' * 5_000 + '"a"' + "}" * 5_000)):
        assert run.ok
        assert outcomes.of_cli_run("upload_file_revision", run) == not_confirmed()
    # Exit status 0 and the receipt, from a run nothing says reached the program: that is not Google's receipt.
    for name, write in (("cli_revision", "upload_file_revision"), ("cli_create", "create_file")):
        unreached = cli(name, reached=False)
        assert not unreached.ok and unreached.started
        assert outcomes.of_cli_run(write, unreached) == not_confirmed()
        assert outcomes.of_cli_run(write, cli(name, reached=False, stderr="reading input")) == not_confirmed()
    assert outcomes.of_cli_run("create_file", cli("cli_create", reached=False), sent_bytes=6) == not_confirmed()
    assert outcomes.of_cli_run("create_file", cli("cli_create", reached=False), sent_bytes=7) == not_confirmed()
    # Another exit status, and the program's words on stderr.
    stale = cli("cli_stale_etag")
    assert outcomes.of_cli_run("upload_file_revision", stale) == not_confirmed(stale.stderr, go_on=True,
                                                                                said_by=PROGRAM)
    reading = outcomes.of_cli_run("create_file", cli(exit_code=1, stderr="reading input"))
    assert reading == not_confirmed("reading input", go_on=True, said_by=PROGRAM)
    with pytest.raises(NotConfirmed) as raised:
        outcomes.raise_unless_done(reading, what="Creating Report.pdf")
    assert "Google's file-transfer program said: reading input" in str(raised.value)
    assert "Google said" not in str(raised.value)
    # Another exit status and a stderr nothing can be passed on from (JSON that was cut): nothing usable came.
    cut_json = '{"error": {"message": "No.", "etag": "' + SENTINEL
    for stderr in (cut_json, "\n  " + cut_json, "[" + cut_json):
        assert outcomes.of_cli_run("upload_file_revision", cli(exit_code=1, stderr=stderr, stderr_cut=True)) == (
            not_confirmed())
    # The same text not cut is the program's own, and is passed on.
    assert outcomes.of_cli_run("upload_file_revision", cli(exit_code=1, stderr=cut_json)) == not_confirmed(
        cut_json, go_on=True, said_by=PROGRAM)
    # Another exit status and nothing on stderr, or a program that was not reached.
    for run in (cli(exit_code=1), cli(exit_code=1, stdout=printed), cli(exit_code=1, stdout=printed[:-2]),
                cli(exit_code=2, stdout="Done.\n"), cli(exit_code=1, stderr="Traceback", reached=False)):
        assert outcomes.of_cli_run("upload_file_revision", run) == not_confirmed()


# --- done ---

def test_done_needs_that_tools_receipt():
    for write in ("trash_file", "share_file"):
        assert outcomes.of_tool_call(write, result={}) == done({})
        assert outcomes.of_tool_call(write, result={"id": "a"}) == not_confirmed()
    for write in ("create_file", "update_file", "copy_file", "upload_file_revision", "share_file_by_link"):
        assert outcomes.of_tool_call(write, result={}) == not_confirmed()
    for write in WRITES:
        assert outcomes.of_tool_call(write, result={"text": "x"}) == not_confirmed()
        assert outcomes.of_tool_call(write, result=None) == not_confirmed()
        for no_dict in ([], "", "{}", 0, True):
            assert outcomes.is_receipt(write, no_dict) is False
    for link in ("", None, 5, ["https://drive.example/a"], True):
        assert outcomes.of_tool_call("share_file_by_link", result={"shareableLink": link}) == not_confirmed()
    # A tool this module has no receipt for is never done.
    for write in ("edit_text_file", "update_files", "", "download_file"):
        for result in ({}, load("create_file"), load("upload_file_revision"), load("share_file_link")):
            assert outcomes.of_tool_call(write, result=result) == not_confirmed()
    # Another tool's receipt is not this tool's.
    assert outcomes.of_tool_call("upload_file_revision", result=load("create_file")) == not_confirmed()
    assert outcomes.of_tool_call("create_file", result=load("share_file_link")) == not_confirmed()
    assert outcomes.of_tool_call("share_file_by_link", result=load("create_file")) == not_confirmed()

    recorded = [("create_file", load("create_file")), ("create_file", load("create_folder")),
                ("create_file", load("create_file_converted")), ("update_file", load("update_file")),
                ("copy_file", load("copy_file")), ("upload_file_revision", load("upload_file_revision")),
                ("create_file", json.loads(load("cli_create")["stdout"])),
                ("upload_file_revision", json.loads(load("cli_revision")["stdout"]))]
    for write, receipt in recorded:
        assert both_routes(write, receipt) == [done(receipt), done(receipt)]
        for field in REQUIRED[write]:
            without = {key: value for key, value in receipt.items() if key != field}
            assert len(without) == len(receipt) - 1
            assert both_routes(write, without) == [not_confirmed(), not_confirmed()]
            for emptied in ("", None, 0, 5, True, [receipt[field]], {"value": receipt[field]}):
                assert both_routes(write, {**receipt, field: emptied}) == [not_confirmed(), not_confirmed()]


def test_a_create_with_content_is_done_only_at_the_size_sent():
    created = load("create_file")
    assert created["fileSize"] == "35"
    assert both_routes("create_file", created, sent_bytes=35) == [done(created)] * 2
    for got in ("34", "0", "36", "350", "3"):
        differs = not_confirmed(f"The file's size reads {got} bytes and 35 were sent.", go_on=True, said_by="")
        assert both_routes("create_file", {**created, "fileSize": got}, sent_bytes=35) == [differs] * 2
    assert both_routes("create_file", created, sent_bytes=0) == [
        not_confirmed("The file's size reads 35 bytes and 0 were sent.", go_on=True, said_by="")] * 2

    no_size = {key: value for key, value in created.items() if key != "fileSize"}
    unreadable = not_confirmed("Google's receipt names no readable size; 35 bytes were sent.", go_on=True, said_by="")
    assert both_routes("create_file", no_size, sent_bytes=35) == [unreadable] * 2
    fullwidth = chr(0xFF13) + chr(0xFF15)   # "35" in full-width digits
    for got in (35, 35.9, 35.0, None, "?", "", " 35", "35 ", "35\n", "+35", "-35", "3_5", "35.0", "0x23", fullwidth,
                chr(0xB2), ["35"], {"bytes": "35"}):
        assert both_routes("create_file", {**created, "fileSize": got}, sent_bytes=35) == [unreadable] * 2
    one_byte = not_confirmed("Google's receipt names no readable size; 1 bytes were sent.", go_on=True, said_by="")
    assert both_routes("create_file", {**created, "fileSize": True}, sent_bytes=1) == [one_byte] * 2
    assert both_routes("create_file", {**created, "fileSize": 1}, sent_bytes=1) == [one_byte] * 2

    endless = "9" * 5_000   # digits, so it is read: more of them than Python turns into a number
    assert both_routes("create_file", {**created, "fileSize": endless}, sent_bytes=35) == [
        not_confirmed(f"The file's size reads {endless} bytes and 35 were sent.", go_on=True, said_by="")] * 2

    # An empty file is done at "0"; a number written with a leading zero is still that number.
    empty = {**created, "fileSize": "0"}
    assert both_routes("create_file", empty, sent_bytes=0) == [done(empty)] * 2
    assert outcomes.sizes_agree({"fileSize": "035"}, 35) is True
    # No size is asked of a folder or of a file Google converted: nothing says how many bytes they are.
    for name in ("create_folder", "create_file_converted"):
        assert both_routes("create_file", load(name)) == [done(load(name))] * 2
    assert both_routes("create_file", load("create_folder"), sent_bytes=0) == [
        not_confirmed("Google's receipt names no readable size; 0 bytes were sent.", go_on=True, said_by="")] * 2


def test_sizes_agree_never_raises():
    for result in ({}, {"fileSize": None}, {"fileSize": "9" * 100_000}, None, [], "35", 35):
        assert outcomes.sizes_agree(result, 35) is False
    assert outcomes.sizes_agree({"fileSize": "35"}, 35) is True


# --- not done ---

class Unknown(Exception):
    """An exception class the plugin has never heard of."""


class Silent(Exception):
    """One that reads as false when asked for its truth."""

    def __bool__(self):
        return False


class LaterKindOfUnavailable(GoogleUnavailable):
    """A class a later library might add: the plugin does not know what it would mean."""


class LaterKindOfSignIn(GoogleSignInNeeded):
    def __init__(self):
        super().__init__("Sign in again.")


def test_not_done_comes_only_from_the_closed_list():
    # Tool call: the three classes that say no attempt was made, and no other.
    asked = ConfirmationRequired("trash_file", {}, [], "Google asks before this.")
    for error in (asked, GoogleSignInNeeded("Sign in again."), GoogleUnavailable("No answer.")):
        assert outcomes.of_tool_call("trash_file", error=error).outcome is Outcome.NOT_DONE
    others = [GoogleToolError("Entity not found."), GoogleQuotaExceeded("Too many requests."),
              GoogleWriteUnconfirmed("Maybe."), Unknown("?"), Silent(), LaterKindOfUnavailable("No answer."),
              LaterKindOfSignIn(), RuntimeError("x"), ValueError("x"), KeyError("x"), OSError("x"),
              TimeoutError("x"), ConnectionRefusedError("x"), asyncio.CancelledError(), KeyboardInterrupt()]
    for error, write in itertools.product(others, WRITES):
        assert outcomes.of_tool_call(write, error=error).outcome is Outcome.NOT_CONFIRMED
        assert outcomes.of_tool_call(write, result={}, error=error).outcome is Outcome.NOT_CONFIRMED
    for write, result in itertools.product(WRITES, ({}, {"text": "x"}, None, load("create_file"))):
        assert outcomes.of_tool_call(write, result=result).outcome in (Outcome.DONE, Outcome.NOT_CONFIRMED)

    # CLI: a run that was refused or never started, and no other. Every other state is judged by an oracle
    # written from the table's own words.
    receipt = load("cli_revision")["stdout"]
    states = itertools.product((True, False), (True, False), (None, -9, -1, 0, 1, 2, 127), (True, False),
                               ("", receipt, receipt[:-2], "Done.\n"), (True, False),
                               ("", "reading input", '{"error": {"message": "No."', " \n"), (True, False))
    seen = set()
    for started, timed_out, exit_code, reached, stdout, stdout_cut, stderr, stderr_cut in states:
        run = cli(started=started, timed_out=timed_out, exit_code=exit_code, reached=reached, stdout=stdout,
                  stdout_cut=stdout_cut, stderr=stderr, stderr_cut=stderr_cut)
        written = outcomes.of_cli_run("upload_file_revision", run)
        if not started:
            expected = not_done(NOT_STARTED, True, said_by="")
        elif timed_out or exit_code is None or exit_code < 0:
            expected = not_confirmed()
        elif exit_code == 0 and reached:
            expected = done(json.loads(receipt)) if stdout == receipt and not stdout_cut else not_confirmed()
        elif reached and stderr.strip() and not (stderr_cut and stderr.startswith("{")):
            expected = not_confirmed(stderr, go_on=True, said_by=PROGRAM)
        else:
            expected = not_confirmed()
        assert written == expected, run
        assert (written.outcome is Outcome.NOT_DONE) == (not started)
        assert written.go_on == (written.outcome is not Outcome.NOT_CONFIRMED or written.words != "")
        seen.add(written.outcome)
    assert seen == set(Outcome)


def test_a_refusal_before_the_run_is_never_blamed_on_the_request():
    for words in ("The value given for fileId holds a NUL character.",
                  "Google's file-transfer program is not run on an event loop in debug mode."):
        written = outcomes.of_cli_run("create_file", None, refused=Refused(words))
        assert written == not_done(NOT_STARTED, True, said_by="")
        with pytest.raises(NotDone) as raised:
            outcomes.raise_unless_done(written, what="Creating Report.pdf")
        assert str(raised.value) == "Not done: Creating Report.pdf. Google's file-transfer program was not started."
    # Refused, whatever run came with it.
    assert outcomes.of_cli_run("create_file", cli("cli_create"), refused=Refused("x")).outcome is Outcome.NOT_DONE


# --- not confirmed, and the words ---

def test_a_stale_token_reads_not_confirmed_with_googles_words():
    by_tool_call = outcomes.of_tool_call("upload_file_revision", error=tool_error("error_stale_etag"))
    assert by_tool_call == not_confirmed(STALE, go_on=True)
    with pytest.raises(NotConfirmed) as raised:
        outcomes.raise_unless_done(by_tool_call, what="Replacing Notes.md")
    assert str(raised.value) == f"Not confirmed: Replacing Notes.md. Google said: {STALE} {CHECK}"

    by_cli = outcomes.of_cli_run("upload_file_revision", cli("cli_stale_etag"))
    assert by_cli.outcome is Outcome.NOT_CONFIRMED and by_cli.go_on is True and by_cli.said_by == PROGRAM
    assert by_cli.words == load("cli_stale_etag")["stderr"] and f'"message": "{STALE}"' in by_cli.words
    with pytest.raises(NotConfirmed) as raised:
        outcomes.raise_unless_done(by_cli, what="Replacing Notes.md")
    assert str(raised.value) == (f"Not confirmed: Replacing Notes.md. Google's file-transfer program said: "
                                 f"{by_cli.words} {CHECK}")


def test_the_words_are_passed_on_unsorted():
    # Two sentences that mean very different things: the outcome does not tell them apart.
    found, allowed = tool_error("error_not_found"), tool_error("error_no_permission")
    assert str(found) == "Entity not found." and str(allowed) != str(found)
    one, other = (outcomes.of_tool_call("update_file", error=error) for error in (found, allowed))
    assert (one.words, other.words) == (str(found), str(allowed))
    assert dataclasses.replace(one, words=other.words) == other

    one, other = (outcomes.of_cli_run("upload_file_revision", cli(name)) for name in ("cli_stale_etag",
                                                                                         "cli_not_found"))
    assert one.words != other.words and "Entity not found." in other.words
    assert dataclasses.replace(one, words=other.words) == other


def test_the_cli_status_is_read_from_its_own_line():
    assert outcomes.cli_status(cli("cli_stale_etag")) == 400
    assert outcomes.cli_status(cli("cli_not_found")) == 404
    assert outcomes.cli_status(cli("cli_revision")) is None
    assert outcomes.cli_status(cli(exit_code=1, stderr="reading input")) is None
    line = "Error: drive:download_file_content Drive MCP download failed (status 401): {\n"
    assert outcomes.cli_status(cli(exit_code=1, stderr=line)) == 401
    # Google's sentence is never read for it: a number further down, where the answer is, is not the status.
    below = 'Error: drive:download_file_content failed: {\n  "message": "the request failed (status 401): x"\n}\n'
    assert outcomes.cli_status(cli(exit_code=1, stderr=below)) is None
    assert outcomes.cli_status(cli(exit_code=1, stderr="Usage:\n" + line)) is None
    # Nor the text of a run that never became the program, nor a number no status has.
    assert outcomes.cli_status(cli(exit_code=1, stderr=line, reached=False)) is None
    for number in ("", "4" * 5_000, "-1", "4.01", chr(0xFF14) + "01"):
        assert outcomes.cli_status(cli(exit_code=1, stderr=line.replace("401", number))) is None


def test_the_words_of_a_failed_run():
    # Not the program's text when the program was never reached.
    assert outcomes.cli_words(cli(exit_code=1, stderr="Traceback (most recent call last):", reached=False)) == ""
    # Plain text as it came, cut or not.
    assert outcomes.cli_words(cli(exit_code=1, stderr="reading input\n")) == "reading input\n"
    kept = load("cli_stale_etag")["stderr"]
    assert outcomes.cli_words(cli(exit_code=1, stderr=kept[:700], stderr_cut=True)) == kept[:700]
    # JSON without its tokens, at any depth.
    printed = json.dumps({"error": {"message": "No.", "etag": SENTINEL, "files": [{"fileEtag": SENTINEL, "id": "a"}]}})
    assert outcomes.cli_words(cli(exit_code=1, stderr=printed)) == json.dumps(
        {"error": {"message": "No.", "files": [{"id": "a"}]}})
    assert outcomes.cli_words(cli(exit_code=1, stderr="\n  " + printed + "\n")) == json.dumps(
        {"error": {"message": "No.", "files": [{"id": "a"}]}})
    # JSON that was cut cannot be filtered: nothing of it is passed on.
    for broken in (printed[:-2], "\n " + printed[:-2], "[" + printed):
        assert outcomes.cli_words(cli(exit_code=1, stderr=broken, stderr_cut=True)) == ""
    assert outcomes.cli_words(cli(exit_code=1, stderr="", stderr_cut=True)) == ""
    # Nor JSON nested too deep to read through, cut or not: too deep to read (5,000), or read and too deep to
    # filter (600). The token inside would go out with it.
    for depth, stderr_cut in itertools.product((600, 5_000), (False, True)):
        nested = "[" * depth + json.dumps({"etag": SENTINEL}) + "]" * depth
        for stderr in (nested, DEEP, "\n " + nested):
            run = cli(exit_code=1, stderr=stderr, stderr_cut=stderr_cut)
            assert outcomes.cli_words(run) == ""
            assert outcomes.of_cli_run("upload_file_revision", run) == not_confirmed()
    # The same token in JSON Python does read through is taken out, and the rest is passed on.
    shallow = "[" * 50 + json.dumps({"etag": SENTINEL, "message": "No."}) + "]" * 50
    assert outcomes.cli_words(cli(exit_code=1, stderr=shallow)) == "[" * 50 + '{"message": "No."}' + "]" * 50


def test_a_stderr_of_blanks_is_nothing_usable():
    for stderr, stderr_cut in itertools.product(("\n", " ", "\r\n\t  \n"), (False, True)):
        run = cli(exit_code=1, stderr=stderr, stderr_cut=stderr_cut)
        assert outcomes.of_cli_run("upload_file_revision", run) == not_confirmed()
    # Words with blanks around them are passed on as they came.
    assert outcomes.of_cli_run("upload_file_revision", cli(exit_code=1, stderr="\n reading input\n")) == (
        not_confirmed("\n reading input\n", go_on=True, said_by=PROGRAM))


def test_standard_output_is_never_passed_on():
    receipt = json.dumps({"id": "a", "mimeType": "text/plain", "fileEtag": SENTINEL})
    states = itertools.product((None, -9, 0, 1), (True, False), (True, False), (receipt, receipt[:-1], receipt + "x"),
                               (True, False), ("", "reading input"))
    for exit_code, timed_out, reached, stdout, stdout_cut, stderr in states:
        run = cli(exit_code=exit_code, timed_out=timed_out, reached=reached, stdout=stdout, stdout_cut=stdout_cut,
                  stderr=stderr)
        assert SENTINEL not in outcomes.cli_words(run)
        written = outcomes.of_cli_run("upload_file_revision", run)
        assert SENTINEL not in written.words
        if written.outcome is not Outcome.DONE:
            assert written.receipt is None
            with pytest.raises(NotConfirmed) as raised:
                outcomes.raise_unless_done(written, what="Replacing Notes.md", twin_risk=True)
            assert SENTINEL not in str(raised.value)


# --- what is returned and what is raised ---

def test_only_done_returns_and_the_rest_is_raised_in_its_fixed_words():
    receipt = load("create_file")
    assert outcomes.raise_unless_done(done(receipt), what="Creating Draft.md") is receipt
    assert outcomes.raise_unless_done(done({}), what="Moving Draft.md to the bin", twin_risk=True) == {}

    cases = [
        (not_done(ASKED, True, said_by=""), False, NotDone, f"Not done: Creating Draft.md. {ASKED}"),
        (not_done("Sign in again.", False), True, NotDone, "Not done: Creating Draft.md. Sign in again."),
        (not_confirmed("Entity not found.", go_on=True), False, NotConfirmed,
         f"Not confirmed: Creating Draft.md. Google said: Entity not found. {CHECK}"),
        (not_confirmed("reading input", go_on=True, said_by=PROGRAM), False, NotConfirmed,
         f"Not confirmed: Creating Draft.md. Google's file-transfer program said: reading input {CHECK}"),
        (not_confirmed("The file's size reads 34 bytes and 35 were sent.", go_on=True, said_by=""), False,
         NotConfirmed, f"Not confirmed: Creating Draft.md. The file's size reads 34 bytes and 35 were sent. {CHECK}"),
        (not_confirmed(), False, NotConfirmed,
         f"Not confirmed: Creating Draft.md. Google gave no usable answer. {CHECK}"),
        (not_confirmed(), True, NotConfirmed,
         f"Not confirmed: Creating Draft.md. Google gave no usable answer. {CHECK} {TWIN}"),
        (not_confirmed("Entity not found.", go_on=True), True, NotConfirmed,
         f"Not confirmed: Creating Draft.md. Google said: Entity not found. {CHECK} {TWIN}"),
        # A receipt that came with another outcome is not handed over.
        (Written(Outcome.NOT_CONFIRMED, receipt, "", False), False, NotConfirmed,
         f"Not confirmed: Creating Draft.md. Google gave no usable answer. {CHECK}"),
        (Written(Outcome.NOT_DONE, receipt, "Sign in again.", False), False, NotDone,
         "Not done: Creating Draft.md. Sign in again."),
    ]
    for written, twin_risk, kind, text in cases:
        with pytest.raises(ValueError) as raised:
            outcomes.raise_unless_done(written, what="Creating Draft.md", twin_risk=twin_risk)
        assert type(raised.value) is kind and str(raised.value) == text
