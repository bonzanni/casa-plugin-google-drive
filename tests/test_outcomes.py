"""The outcome of a write: done on Google's receipt, not done when never taken, otherwise not confirmed."""
import asyncio
import dataclasses
import itertools
import json
import sys
from pathlib import Path

import pytest
from casa_google_signin import (ConfirmationRequired, GoogleQuotaExceeded, GoogleSignInNeeded, GoogleToolError,
                                GoogleUnavailable, GoogleWriteUnconfirmed)

import cli_run
import outcomes
from cli_run import CliRun, Refused
from drive_config import CONFIG
from helpers import run as run_async
from helpers import without_help
from outcomes import MADE, SIZE, WRONG, NotConfirmed, NotDone, Outcome, Written, held_to, of_tool_call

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
UNREADABLE = chr(0xFFFD)             # what the launcher's decoding leaves for a byte that is no UTF-8
STANDIN = (Path(__file__).parent / "cli_standin.py").read_text().split("\n", 1)[1]    # without its first line
ERROR_LINE = "Error: drive:upload_file_revision failed (status 400): "
OUT, ERR = 1, 2


def load(name):
    return json.loads((FIXTURES / f"{name}.json").read_text())


def cli(name=None, **changes) -> CliRun:
    """A run that reached the program and ended by itself: a recorded one, or one that printed nothing and exited 0."""
    recorded = load(name) if name else {"exit": 0, "stdout": "", "stderr": ""}
    run = CliRun(started=True, exit_code=recorded["exit"], stdout=recorded["stdout"], stderr=recorded["stderr"],
                 stdout_cut=False, stderr_cut=False, timed_out=False, reached=True, not_started="")
    return dataclasses.replace(run, **changes)


class AToken:
    """The library's access token as far as the launcher uses it."""

    def reveal(self) -> str:
        return "ya29.a-test-value"

    def scrub(self, text: str) -> str:
        return text.replace("ya29.a-test-value", "<Google access token>")


def launched(folder: Path, plan: list, command: str) -> CliRun:
    """A real run: the plugin's launcher starts the CLI's stand-in (never the CLI), which carries out `plan`."""
    folder.mkdir()
    program = folder / "gwscli"
    program.write_text(f"#!{sys.executable}\n" + STANDIN)
    program.chmod(0o700)
    Path(f"{program}.plan").write_text(json.dumps(plan))
    (folder / "run").mkdir(mode=0o700)
    return run_async(cli_run.run, program=program, command=command, flags={}, token=AToken(),
                     run_dir=folder / "run", timeout=20.0)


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
    assert outcomes.CHECK_LINE == outcomes.CHECK.format(look=outcomes.LOOK)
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


def test_a_judge_decides_what_a_receipt_is():
    ok = of_tool_call("x", result={"a": 1}, judge=lambda answer: None)
    no = of_tool_call("x", result={"a": 1}, judge=lambda answer: "Bad range")
    assert (ok.outcome, ok.receipt) == (Outcome.DONE, {"a": 1})
    assert (no.outcome, no.words, no.go_on) == (Outcome.NOT_CONFIRMED, "Bad range", True)
    assert of_tool_call("x", result={}, judge=lambda answer: answer["gone"]).outcome is Outcome.NOT_CONFIRMED
    # Whole, as the brief gives them: the receipt itself, Google's words, and "" for a judge that raised.
    assert ok == done({"a": 1}) and no == not_confirmed("Bad range", go_on=True)
    assert of_tool_call("x", result={}, judge=lambda answer: answer["gone"]) == not_confirmed(go_on=True)
    assert of_tool_call("x", result={}, judge=lambda answer: "") == not_confirmed(go_on=True)
    # The judge replaces Drive's receipt rules: a Drive receipt it refuses is not done, and anything it takes is.
    created = load("create_file")
    assert of_tool_call("create_file", result=created, judge=lambda answer: "No.") == not_confirmed("No.", go_on=True)
    assert of_tool_call("create_file", result={}, judge=lambda answer: None) == done({})
    # An exception (error=...) is decided as before, whatever the judge.
    for judge in (lambda answer: None, lambda answer: "Bad range"):
        asked = ConfirmationRequired("x", {}, ["ALLOW_ONCE"], "Google asks before this.")
        assert of_tool_call("x", error=asked, judge=judge) == not_done(ASKED, True, said_by="")
        assert of_tool_call("x", error=GoogleUnavailable("No answer."), judge=judge) == not_done("No answer.", False)
        assert of_tool_call("x", error=tool_error("error_stale_etag"), judge=judge) == not_confirmed(STALE, go_on=True)
        assert of_tool_call("x", error=RuntimeError("broke"), judge=judge) == not_confirmed()
    # Without one nothing changes.
    assert of_tool_call("x", result={"a": 1}) == of_tool_call("x", result={"a": 1}, judge=None) == not_confirmed()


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
    assert outcomes.of_cli_run("upload_file_revision", stale) == not_confirmed(
        without_help(stale.stderr), go_on=True, said_by=PROGRAM)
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
    # The same when the stream does not read as cut: an object that cannot be read is left out.
    for stderr in (cut_json, "\n  " + cut_json):
        assert outcomes.of_cli_run("upload_file_revision", cli(exit_code=1, stderr=stderr)) == not_confirmed()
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


def test_held_to_is_the_table_in_any_case():
    doc, sheet, folder = ("application/vnd.google-apps.document", "application/vnd.google-apps.spreadsheet",
                          "application/vnd.google-apps.folder")
    # A Google type asked for: that type and nothing else, converted or not.
    for asked in (doc, doc.upper(), "Application/Vnd.Google-Apps.Document"):
        for convert in (False, True):
            for received in (doc, doc.upper(), "application/VND.google-apps.DOCUMENT"):
                assert held_to(asked, convert, received) == MADE, (asked, received)
            for received in (sheet, sheet.upper(), folder, "text/plain", "application/vnd.google-apps", None, 5):
                assert held_to(asked, convert, received) == WRONG, (asked, received)
    for asked in ("text/plain", "TEXT/Plain"):
        # Kept as it is: the type asked for, held to the size; any other type, a Google file included, is wrong.
        for received in ("text/plain", "Text/PLAIN"):
            assert held_to(asked, False, received) == held_to(asked, True, received) == SIZE, (asked, received)
        for received in ("application/pdf", "text/markdown", doc, doc.upper(), sheet, folder, None, 5):
            assert held_to(asked, False, received) == WRONG, (asked, received)
        # Converted: a Google file that is not a folder is made; a folder or any other type is wrong.
        for received in (doc, doc.upper(), sheet, "application/vnd.google-apps.presentation"):
            assert held_to(asked, True, received) == MADE, (asked, received)
        for received in (folder, folder.upper(), "Application/Vnd.Google-Apps.Folder", "application/pdf",
                         "application/vnd.google-apps", "application/vnd.google-earth.kml+xml", None, 5):
            assert held_to(asked, True, received) == WRONG, (asked, received)
    # Nothing asked for (a write that is no create of content): the size, which such a write does not carry.
    for received in (doc, "text/plain", None):
        assert held_to("", False, received) == SIZE


def test_a_create_asked_to_convert_is_held_to_its_size_unless_it_became_a_google_file():
    """The gate on Tasks 11 to 15, round 1, under held_to (review round 5 of the empty-text fix). Google
    converts only what it has a Google type for; anything else it keeps as it was sent, and a kept file is
    of the type asked for and as many bytes as were sent. Every create here asked for text/markdown."""
    created, converted = load("create_file"), load("create_file_converted")
    assert (created["mimeType"], created["fileSize"]) == ("text/markdown", "35")
    assert (converted["mimeType"], converted["fileSize"]) == ("application/vnd.google-apps.document", "1")
    differs = not_confirmed("The file's size reads {} bytes and 35 were sent.", go_on=True, said_by="")
    unreadable = not_confirmed("Google's receipt names no readable size; 35 bytes were sent.", go_on=True, said_by="")
    md = {"sent_bytes": 35, "asked_type": "text/markdown"}

    def says(written: Written, size: str) -> Written:
        return dataclasses.replace(written, words=written.words.format(size))

    def wrong(made: str) -> Written:
        return not_confirmed(outcomes.WRONG_TYPE.format(made=made, asked="text/markdown"), go_on=True, said_by="")

    # Asked, and it became a Google file: the size Google names is not the content's, and is not compared.
    assert both_routes("create_file", converted, convert_asked=True, **md) == [done(converted)] * 2
    for became in ("application/vnd.google-apps.spreadsheet", "application/vnd.google-apps.presentation"):
        for receipt in ({**converted, "mimeType": became},
                        {key: value for key, value in converted.items() if key != "fileSize"}):
            assert both_routes("create_file", receipt, convert_asked=True, **md) == [done(receipt)] * 2
    # Asked, and kept as it was: done at the size sent, and only there.
    assert both_routes("create_file", created, convert_asked=True, **md) == [done(created)] * 2
    for got in ("34", "36", "6", "0"):
        assert both_routes("create_file", {**created, "fileSize": got}, convert_asked=True, **md) == [
            says(differs, got)] * 2
    no_size = {key: value for key, value in created.items() if key != "fileSize"}
    assert both_routes("create_file", no_size, convert_asked=True, **md) == [unreadable] * 2
    # Asked, and neither a Google file nor the type sent, or a folder: not confirmed, whatever the size.
    for made in ("application/octet-stream", "application/pdf", "application/vnd.google-apps.folder"):
        for size in ("35", "6"):
            receipt = {**created, "mimeType": made, "fileSize": size}
            assert both_routes("create_file", receipt, convert_asked=True, **md) == [wrong(made)] * 2
    # A Google file is a type that begins with Google's prefix, dot included, in any case: MIME types are
    # case-insensitive (review round 4 of the empty-text fix; this was case-sensitive before).
    for spelled in ("Application/vnd.google-apps.document", "APPLICATION/VND.GOOGLE-APPS.DOCUMENT"):
        receipt = {**converted, "mimeType": spelled}
        assert both_routes("create_file", receipt, convert_asked=True, **md) == [done(receipt)] * 2
    for near in ("application/vnd.google-apps", "application/vnd.google-appsXdocument", "application/vnd.google-apps-document",
                 " application/vnd.google-apps.document", "text/application/vnd.google-apps.document",
                 "application/vnd.google.apps.document", "application/vnd.google-earth.kml+xml"):
        receipt = {**converted, "mimeType": near}
        assert both_routes("create_file", receipt, convert_asked=True, **md) == [wrong(near)] * 2, near
    # Not asked: the type sent, at its size; any other type, a Google file included, is not confirmed.
    for asked in ({}, {"convert_asked": False}):
        assert both_routes("create_file", converted, **asked, **md) == [wrong(converted["mimeType"])] * 2
        assert both_routes("create_file", {**converted, "fileSize": "35"}, **asked, **md) == [
            wrong(converted["mimeType"])] * 2
        assert both_routes("create_file", created, **asked, **md) == [done(created)] * 2
        assert both_routes("create_file", {**created, "mimeType": "TEXT/Markdown"}, **asked, **md) == [
            done({**created, "mimeType": "TEXT/Markdown"})] * 2
    # A write that is no create of content asks for no type: nothing to compare, converted or not.
    binary = {**created, "mimeType": "application/octet-stream", "fileSize": "6"}
    for asked in (False, True):
        assert both_routes("create_file", converted, convert_asked=asked) == [done(converted)] * 2
        assert both_routes("create_file", binary, convert_asked=asked) == [done(binary)] * 2
    # What is no receipt stays none.
    for broken in ({**converted, "mimeType": 5}, {**converted, "mimeType": ""}, {**converted, "id": UNREADABLE}):
        assert both_routes("create_file", broken, convert_asked=True, **md) == [not_confirmed()] * 2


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
        elif reached and stderr.strip() and not stderr.startswith("{"):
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
    assert by_cli.words == without_help(load("cli_stale_etag")["stderr"]) and f'"message": "{STALE}"' in by_cli.words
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
    assert outcomes.cli_words(cli(exit_code=1, stderr=kept[:700], stderr_cut=True)) == without_help(kept)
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


def test_the_programs_help_text_is_left_out_and_nothing_else():
    for name in ("cli_stale_etag", "cli_not_found"):
        words = outcomes.cli_words(cli(name))
        assert words.endswith("}\n") and "gwscli" not in words and "Available Commands" not in words
        assert json.loads(words[words.index("{"):])["error"]["message"]
        assert len(words) < len(load(name)["stderr"]) / 5
    line, usage = "Error: required flag(s) \"fileId\" not set\n", "Usage:\n  gwscli drive copy_file [flags]\n\nFlags:\n"
    assert outcomes.cli_words(cli(exit_code=1, stderr=line + usage)) == line
    assert outcomes.cli_words(cli(exit_code=1, stderr=line + usage.replace("\n", "\r\n"))) == line
    # Google's own words may hold the same word: in its answer, or at the start of a line of plain text.
    for said in (ERROR_LINE + json.dumps({"error": {"message": "Usage:\n  gwscli is what it says"}}, indent=2) + "\n",
                 "Error: refused\nUsage: 100 % of the quota\nTry tomorrow.\n", "Error: refused\nUsage:\n  too high\n"):
        assert outcomes.cli_words(cli(exit_code=1, stderr=said)) == said
        assert outcomes.cli_words(cli(exit_code=1, stderr=said + usage)) == said
    # Help alone says nothing about why.
    assert outcomes.of_cli_run("upload_file_revision", cli(exit_code=1, stderr=usage)) == not_confirmed()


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


# --- the gate on Tasks 8 to 10, round 1 ---

def test_output_python_reads_and_json_does_not_is_no_receipt():
    created = json.loads(load("cli_create")["stdout"])
    whole = json.dumps(created)
    for constant in ("NaN", "Infinity", "-Infinity"):
        for printed in (f'{whole[:-1]}, "progress": {constant}}}',
                        f'{whole[:-1]}, "progress": {{"parts": [1, {constant}]}}}}',
                        f'{{"progress": {constant}, {whole[1:]}',
                        f'{{"id":"f","mimeType":"text/plain","fileSize":"6","progress":{constant}}}'):
            assert outcomes.is_receipt("create_file", json.loads(printed))      # Python reads it, as a receipt
            assert outcomes.of_cli_run("create_file", cli(stdout=printed)) == not_confirmed()
            assert outcomes.of_cli_run("create_file", cli(stdout=printed), sent_bytes=6) == not_confirmed()
    # A number JSON has, and those words as text, take nothing from a receipt.
    for printed in (f'{whole[:-1]}, "progress": 1.5e3}}', f'{whole[:-1]}, "note": "NaN", "Infinity": "-Infinity"}}'):
        assert outcomes.of_cli_run("create_file", cli(stdout=printed), sent_bytes=6) == done(json.loads(printed))


def test_done_needs_an_id_that_is_a_drive_id():
    not_ids = (UNREADABLE, "1Ab" + UNREADABLE + "cd", "a b", " a", "a ", "a\n", "\na", "a\t", "a/b", "../a", "a.b",
               "a+b", "a=b", "a%2Fb", "a?b", "a:b", "a,b", '"a"', chr(0xE9), "a" + chr(0xE9), chr(0xFF11), chr(0x0661),
               "a" + chr(0), "a" + chr(0x200B), chr(0x430))
    for write in REQUIRED:
        receipt = load(write)
        assert both_routes(write, receipt) == [done(receipt)] * 2
        for an_id in ("a", "0", "_", "-", "A-b_9", "Zz09_-" * 40):
            assert both_routes(write, {**receipt, "id": an_id}) == [done({**receipt, "id": an_id})] * 2
        for no_id in not_ids:
            assert both_routes(write, {**receipt, "id": no_id}) == [not_confirmed()] * 2
            assert outcomes.is_receipt(write, {**receipt, "id": no_id}) is False
    # With the size sent as well: what is no receipt is not asked for its size.
    created = load("create_file")
    assert both_routes("create_file", {**created, "id": UNREADABLE}, sent_bytes=35) == [not_confirmed()] * 2
    # A receipt that has no id to give is not asked for one.
    assert outcomes.of_tool_call("share_file_by_link", result=load("share_file_link")) == done(load("share_file_link"))
    assert outcomes.of_tool_call("trash_file", result={}) == done({})


def test_an_id_the_launcher_could_not_decode_is_not_done(tmp_path):
    def printed(an_id: bytes) -> list:
        receipt = b'{"id":"' + an_id + b'","mimeType":"text/plain","fileSize":"6"}\n'
        return [["write_hex", OUT, receipt.hex()], ["exit", 0]]

    for number, an_id in enumerate((b"\xff", b"1Ab\xffcd", b"1Ab\xc3", b"\xed\xa0\x80")):
        run = launched(tmp_path / str(number), printed(an_id), "create_file")
        assert run.ok and not run.stdout_cut and UNREADABLE in run.stdout
        assert json.loads(run.stdout)["mimeType"] == "text/plain"       # it reads as JSON, with every field
        assert outcomes.of_cli_run("create_file", run, sent_bytes=6) == not_confirmed()
        assert outcomes.of_cli_run("create_file", run) == not_confirmed()
    # The same run with an id that came whole is done.
    run = launched(tmp_path / "whole", printed(b"1Ab-cd_9"), "create_file")
    assert outcomes.of_cli_run("create_file", run, sent_bytes=6) == done(
        {"id": "1Ab-cd_9", "mimeType": "text/plain", "fileSize": "6"})


def with_tokens_in_its_body(stderr: str) -> str:
    """The recorded error with a token at the top of Google's answer and one further in."""
    for before, after in (('    "code": 400,\n', f'    "code": 400,\n    "etag": "{SENTINEL}-1",\n'),
                          ('        "reason": "CONDITION_NOT_MET",\n',
                           f'        "reason": "CONDITION_NOT_MET",\n        "fileEtag": "{SENTINEL}-2",\n')):
        assert stderr.count(before) == 1
        stderr = stderr.replace(before, after)
    return stderr


def test_a_token_in_the_programs_error_body_never_reaches_the_words():
    recorded = load("cli_stale_etag")["stderr"]
    stderr = with_tokens_in_its_body(recorded)
    assert stderr.count(SENTINEL) == 2 and json.loads(stderr[stderr.index("{"):stderr.index("Usage:")])
    run = cli(exit_code=1, stderr=stderr)
    # The status line and Google's answer without the two tokens: as recorded.
    assert outcomes.cli_words(run) == without_help(recorded)
    written = outcomes.of_cli_run("upload_file_revision", run)
    assert written == not_confirmed(without_help(recorded), go_on=True, said_by=PROGRAM)
    with pytest.raises(NotConfirmed) as raised:
        outcomes.raise_unless_done(written, what="Replacing Notes.md", twin_risk=True)
    assert SENTINEL not in str(raised.value) and STALE in str(raised.value)
    assert outcomes.cli_status(run) == 400

    # On one line, as the program may print it too.
    one_line = ERROR_LINE + json.dumps({"error": {"fileEtag": SENTINEL, "message": "refused"}}, separators=(",", ":"))
    assert outcomes.cli_words(cli(exit_code=1, stderr=one_line + "\n")) == (
        ERROR_LINE + json.dumps({"error": {"message": "refused"}}, indent=2) + "\n")
    # Every object in the text, wherever it stands, and whatever stands around it.
    tokens = json.dumps({"etag": SENTINEL, "fileEtag": SENTINEL, "kept": [{"etag": SENTINEL, "n": 1}]})
    kept = json.dumps({"kept": [{"n": 1}]}, indent=2)
    for stderr, words in ((f"a {tokens} b {tokens} c", f"a {kept} b {kept} c"),
                          (f"a [{tokens}, {tokens}] c", f"a [{kept}, {kept}] c"),
                          (f"{tokens}{tokens}", f"{kept}{kept}"),
                          (f"x{tokens}", f"x{kept}"),
                          ("reading input {} [command] {}\n", "reading input {} [command] {}\n"),
                          ("reading input\n", "reading input\n")):
        assert outcomes.cli_words(cli(exit_code=1, stderr=stderr)) == words
        # A cut stream that begins as JSON is passed on not at all, as before.
        assert outcomes.cli_words(cli(exit_code=1, stderr=stderr, stderr_cut=True)) == (
            "" if stderr.startswith("{") else words)
        assert outcomes.cli_words(cli(exit_code=1, stderr=stderr, reached=False)) == ""


def test_an_error_body_that_cannot_be_read_is_left_out_and_the_line_before_it_kept():
    whole = json.dumps({"error": {"fileEtag": SENTINEL, "message": "refused"}})
    recorded = with_tokens_in_its_body(load("cli_stale_etag")["stderr"])
    first_line = recorded[:recorded.index("{")]
    assert first_line == "Error: drive:upload_file_revision Drive MCP upload failed (status 400): "
    for stderr_cut in (True, False):
        # Broken off anywhere inside the body.
        for end in range(1, len(whole)):
            run = cli(exit_code=1, stderr=ERROR_LINE + whole[:end], stderr_cut=stderr_cut)
            assert outcomes.cli_words(run) == ERROR_LINE
            assert outcomes.of_cli_run("upload_file_revision", run) == not_confirmed(ERROR_LINE, go_on=True,
                                                                                     said_by=PROGRAM)
            assert outcomes.cli_status(run) == 400
        for end in (recorded.index(SENTINEL) + len(SENTINEL) + 2, recorded.index("Usage:") - 2):
            assert outcomes.cli_words(cli(exit_code=1, stderr=recorded[:end], stderr_cut=stderr_cut)) == first_line
        # Nested too deep to read, or read and too deep to filter.
        for depth in (600, 5_000):
            deep = ERROR_LINE + '{"a":' * depth + whole + "}" * depth + "\nUsage:\n"
            assert outcomes.cli_words(cli(exit_code=1, stderr=deep, stderr_cut=stderr_cut)) == ERROR_LINE
        # Text that is no JSON after the brace, and what follows it: where it ends is not known.
        assert outcomes.cli_words(cli(exit_code=1, stderr=ERROR_LINE + "{etag: " + SENTINEL + "}\nUsage:\n",
                                      stderr_cut=stderr_cut)) == ERROR_LINE
        # A body that was read is kept, with what stands between it and the one that was not.
        assert outcomes.cli_words(cli(exit_code=1, stderr=f"a {whole} b {whole[:-2]}", stderr_cut=stderr_cut)) == (
            "a " + json.dumps({"error": {"message": "refused"}}, indent=2) + " b ")


def test_a_token_in_the_error_body_of_a_real_run_never_reaches_the_words(tmp_path):
    secret = "replacement-secret"
    body = '{"error":{"fileEtag":"' + secret + '","message":"refused"}}'
    filtered = json.dumps({"error": {"message": "refused"}}, indent=2)
    recorded = load("cli_stale_etag")["stderr"]
    runs = {
        "one line": ([["write", ERR, ERROR_LINE + body + "\n"], ["exit", 1]], False, ERROR_LINE + filtered + "\n"),
        "recorded": ([["write", ERR, with_tokens_in_its_body(recorded)], ["exit", 1]], False,
                     without_help(recorded)),
        "broken off": ([["write", ERR, ERROR_LINE + body[:-9]], ["exit", 1]], False, ERROR_LINE),
        "cut at the cap": ([["write", ERR, ERROR_LINE + body[:-2]], ["fill", ERR, 70_000], ["exit", 1]], True,
                           ERROR_LINE),
    }
    for name, (plan, is_cut, words) in runs.items():
        run = launched(tmp_path / name, plan, "upload_file_revision")
        assert (run.started, run.reached, run.exit_code, run.stderr_cut) == (True, True, 1, is_cut), name
        assert (secret in run.stderr) or (SENTINEL in run.stderr), name        # the launcher keeps what was printed
        written = outcomes.of_cli_run("upload_file_revision", run)
        assert written == not_confirmed(words, go_on=True, said_by=PROGRAM), name
        with pytest.raises(NotConfirmed) as raised:
            outcomes.raise_unless_done(written, what="Replacing Notes.md")
        assert secret not in str(raised.value) and SENTINEL not in str(raised.value), name
        assert outcomes.cli_status(run) == 400, name


# --- an escape in the error body (the gate on Tasks 8 to 10, round 2) ----------------------------------

MARKER = "cafe receipt"
DOWNLOAD_LINE = "Error: drive:download_file_content failed (status 404): "
USAGE = "Usage:\n  gwscli drive [command]\n"
# A text and the same text with one character written as a `\u` escape. Read as JSON and written again, the
# second would come out as the first: text that was not there when the launcher looked for the access token.
U_ESCAPES = {
    "a letter by its number": ("cafe receipt", "caf\\u0065 receipt"),
    "the first character": ("cafe receipt", "\\u0063afe receipt"),
    "the last character": ("cafe receipt", "cafe receip\\u0074"),
    "a blank": ("cafe receipt", "cafe\\u0020receipt"),
    "a dot, in capital hex": ("cafe.receipt", "cafe\\u002Ereceipt"),
    "a letter that is not ASCII": ("café receipt", "caf\\u00e9 receipt"),
    "a character written as two": ("cafe \U0001f600 receipt", "cafe \\ud83d\\ude00 receipt"),
}
# The other escapes JSON has. None of them stands for a character an access token is made of (letters,
# digits, `.`, `_` and `-`), so a body with these is read and written again like any other.
OTHER_ESCAPES = ('cafe \\"receipt\\"', "cafe\\\\receipt", "cafe\\/receipt", "cafe\\nreceipt", "cafe\\treceipt",
                 "cafe\\rreceipt", "cafe\\breceipt", "cafe\\freceipt", 'a \\"cafe\\" \\\\ \\/ \\n receipt')


def as_printed(message: str, line: str = ERROR_LINE) -> str:
    """The reviewer's shape: the program's status line, Google's answer with `message` in it, the usage text."""
    return line + '{\n  "error": {\n    "code": 400,\n    "message": "' + message + '"\n  }\n}\n' + USAGE


def with_one_escape(text: str, at: int, digits: str = "04x") -> str:
    return f"{text[:at]}\\u{ord(text[at]):{digits}}{text[at + 1:]}"


def test_a_u_escape_in_the_error_body_of_a_real_run_is_never_written_as_its_character(tmp_path):
    for name, (plain, spelled) in U_ESCAPES.items():
        printed = as_printed(spelled)
        assert json.loads(printed[len(ERROR_LINE):-len(USAGE)])["error"]["message"] == plain and plain not in printed
        run = launched(tmp_path / name, [["write", ERR, printed], ["exit", 1]], "upload_file_revision")
        assert (run.started, run.reached, run.exit_code, run.stderr, run.stderr_cut) == (True, True, 1, printed, False)
        # The status line is kept; the body, and what follows it, is left out.
        written = outcomes.of_cli_run("upload_file_revision", run)
        assert written == not_confirmed(ERROR_LINE, go_on=True, said_by=PROGRAM), name
        with pytest.raises(NotConfirmed) as raised:
            outcomes.raise_unless_done(written, what="Replacing Notes.md")
        assert plain not in str(raised.value) and "(status 400)" in str(raised.value), name
        assert outcomes.cli_status(run) == 400, name


def test_a_token_echoed_with_one_escaped_character_never_reaches_the_words(tmp_path):
    token = AToken().reveal()
    assert token == "ya29.a-test-value"
    # Each character in turn, its number in small and in capital hex; alone in the message, and in quotes
    # that are themselves escaped.
    messages = ("Invalid credentials: {}", 'The token \\"{}\\" was refused.\\nSign in again.')
    for at, digits, message in itertools.product(range(len(token)), ("04x", "04X"), messages):
        spelled = with_one_escape(token, at, digits)
        assert json.loads(f'"{spelled}"') == token and token not in spelled
        assert token in json.loads('"' + message.format(spelled) + '"')
        for command, line in (("upload_file_revision", ERROR_LINE), ("download_file_content", DOWNLOAD_LINE)):
            printed = as_printed(message.format(spelled), line)
            folder = tmp_path / f"{command}-{at}-{digits}-{messages.index(message)}"
            run = launched(folder, [["write", ERR, printed], ["exit", 1]], command)
            # The launcher takes the token out as it is printed, and this is not how it is printed.
            assert (run.reached, run.exit_code, run.stderr, run.stderr_cut) == (True, 1, printed, False), at
            written = outcomes.of_cli_run(command, run)
            assert written == not_confirmed(line, go_on=True, said_by=PROGRAM), at
            with pytest.raises(NotConfirmed) as raised:
                outcomes.raise_unless_done(written, what="Replacing Notes.md", twin_risk=True)
            assert token not in written.words and token not in str(raised.value), at
            # The text a failed download is given (`DownloadFailed(outcomes.cli_words(run))` in file_bytes).
            assert outcomes.cli_words(run) == line and token not in outcomes.cli_words(run), at
    # Printed as it is, the launcher takes it out, and the body is passed on: with no escape, or with others.
    for message in messages:
        printed = as_printed(message.format(token))
        run = launched(tmp_path / f"as it is {messages.index(message)}", [["write", ERR, printed], ["exit", 1]],
                       "upload_file_revision")
        assert outcomes.cli_words(run) == without_help(as_printed(message.format("<Google access token>")))


def test_googles_words_with_quotes_and_line_breaks_are_kept_without_the_tokens(tmp_path):
    # What Google's answer looks like when its message names a file and runs over two lines.
    body = ('{\n  "error": {\n    "code": 404,\n    "etag": "' + SENTINEL + '",\n'
            '    "message": "File \\"Notes.md\\" was not found.\\nLook in the folder it was in.",\n'
            '    "details": [\n      {\n        "fileEtag": "' + SENTINEL + '",\n        "reason": "NOT_FOUND"\n'
            '      }\n    ]\n  }\n}\n')
    kept = ('{\n  "error": {\n    "code": 404,\n'
            '    "message": "File \\"Notes.md\\" was not found.\\nLook in the folder it was in.",\n'
            '    "details": [\n      {\n        "reason": "NOT_FOUND"\n      }\n    ]\n  }\n}\n')
    assert json.loads(body)["error"]["message"] == 'File "Notes.md" was not found.\nLook in the folder it was in.'
    assert body.count("\\") == 3 and "\\u" not in body
    run = launched(tmp_path / "run", [["write", ERR, DOWNLOAD_LINE + body + USAGE], ["exit", 1]], "upload_file_revision")
    assert (run.reached, run.exit_code, run.stderr, run.stderr_cut) == (True, 1, DOWNLOAD_LINE + body + USAGE, False)
    written = outcomes.of_cli_run("upload_file_revision", run)
    assert written == not_confirmed(DOWNLOAD_LINE + kept, go_on=True, said_by=PROGRAM)
    with pytest.raises(NotConfirmed) as raised:
        outcomes.raise_unless_done(written, what="Replacing Notes.md")
    assert 'File \\"Notes.md\\" was not found.\\nLook in the folder it was in.' in str(raised.value)
    assert SENTINEL not in str(raised.value) and outcomes.cli_status(run) == 404


def test_an_error_body_with_the_other_escapes_is_written_again_without_its_tokens():
    for spelled, stderr_cut in itertools.product(OTHER_ESCAPES, (False, True)):
        meant = json.loads(f'"{spelled}"')
        assert "\\" in spelled and "\\u" not in spelled and isinstance(meant, str)
        bodies = {
            "in a value": ('{"error": {"message": "%s", "fileEtag": "%s"}}' % (spelled, SENTINEL),
                           {"error": {"message": meant}}),
            "in a name": ('{"error": {"%s": "refused", "fileEtag": "%s"}}' % (spelled, SENTINEL),
                          {"error": {meant: "refused"}}),
            "in a list, further in": ('{"error": {"fileEtag": "%s", "details": [{"n": 1}, ["%s"]]}}' % (SENTINEL, spelled),
                                      {"error": {"details": [{"n": 1}, [meant]]}}),
            "in the token itself": ('{"error": {"message": "refused", "fileEtag": "%s"}}' % spelled,
                                    {"error": {"message": "refused"}}),
        }
        for where, (body, kept) in bodies.items():
            run = cli(exit_code=1, stderr=ERROR_LINE + body + "\n" + USAGE, stderr_cut=stderr_cut)
            words = ERROR_LINE + json.dumps(kept, indent=2) + "\n"
            assert outcomes.cli_words(run) == words, (where, spelled)
            assert outcomes.of_cli_run("upload_file_revision", run) == not_confirmed(words, go_on=True, said_by=PROGRAM)
            assert SENTINEL not in words
            # The whole of what was printed: written again on one line, as before.
            if not stderr_cut:
                assert outcomes.cli_words(cli(exit_code=1, stderr=body)) == json.dumps(kept), (where, spelled)


def test_an_error_body_with_a_u_escape_is_left_out_and_the_line_before_it_kept():
    plain_body = json.dumps({"error": {"message": 'refused "now"', "fileEtag": SENTINEL}})
    filtered = json.dumps({"error": {"message": 'refused "now"'}}, indent=2)
    assert "\\" in plain_body and "\\u" not in plain_body
    spellings = [spelled for _, spelled in U_ESCAPES.values()]
    spellings += ['a \\"quoted\\" \\u0063afe receipt', "cafe\\nreceip\\u0074"]      # among other escapes
    for spelled, stderr_cut in itertools.product(spellings, (False, True)):
        assert "\\u" in spelled and isinstance(json.loads(f'"{spelled}"'), str)
        bodies = {
            "in a value": '{"error": {"message": "%s", "fileEtag": "%s"}}' % (spelled, SENTINEL),
            "in a name": '{"error": {"%s": "refused", "fileEtag": "%s"}}' % (spelled, SENTINEL),
            "in a list, further in": '{"error": {"fileEtag": "%s", "details": [{"n": 1}, ["%s"]]}}' % (SENTINEL, spelled),
            "in the token itself": '{"error": {"message": "refused", "fileEtag": "%s"}}' % spelled,
        }
        for where, body in bodies.items():
            assert isinstance(json.loads(body), dict), (where, spelled)
            # After the program's line, with its usage text behind: the line is kept and nothing after it.
            run = cli(exit_code=1, stderr=ERROR_LINE + body + "\n" + USAGE, stderr_cut=stderr_cut)
            assert outcomes.cli_words(run) == ERROR_LINE, (where, spelled)
            assert outcomes.of_cli_run("upload_file_revision", run) == not_confirmed(ERROR_LINE, go_on=True,
                                                                                     said_by=PROGRAM)
            assert outcomes.cli_status(run) == 400
            # The whole of what was printed: nothing is left to pass on.
            for stderr in (body, "\n  " + body + "\n"):
                run = cli(exit_code=1, stderr=stderr, stderr_cut=stderr_cut)
                assert outcomes.cli_words(run).strip() == "", (where, spelled)
                assert outcomes.of_cli_run("upload_file_revision", run) == not_confirmed()
            # A body before it that has none is passed on, with what stands between them.
            run = cli(exit_code=1, stderr=f"a {plain_body} b {body} c {plain_body}", stderr_cut=stderr_cut)
            assert outcomes.cli_words(run) == f"a {filtered} b ", (where, spelled)
            # In a list: what stands before the body is kept, as before an unreadable one.
            if not stderr_cut:
                assert outcomes.cli_words(cli(exit_code=1, stderr=f"[{plain_body}, {body}]")) == f"[{filtered}, "
        # An escape that is in no object is the program's own text, and nothing reads it: it stays as it came.
        for stderr, words in ((f"{ERROR_LINE}{plain_body}\nUsage: {spelled}\n", f"{ERROR_LINE}{filtered}\nUsage: {spelled}\n"),
                              (f"at {spelled}: {plain_body}", f"at {spelled}: {filtered}"),
                              (f"reading {spelled}\n", f"reading {spelled}\n"),
                              (f'["{spelled}"]', f'["{spelled}"]'),
                              (f'"{spelled}"', f'"{spelled}"')):
            if stderr_cut and stderr.startswith("["):
                words = ""                      # a cut stream that begins as JSON is passed on not at all, as before
            assert outcomes.cli_words(cli(exit_code=1, stderr=stderr, stderr_cut=stderr_cut)) == words, (stderr, stderr_cut)
    # None of the words above ever held what an escape stands for.
    for plain, spelled in U_ESCAPES.values():
        for stderr in (as_printed(spelled), '{"message": "%s"}' % spelled, '[{"message": "%s"}]' % spelled,
                       f'["{spelled}"]', f'"{spelled}"', f"a {plain_body} b " + '{"m": "%s"}' % spelled):
            assert plain not in stderr and plain not in outcomes.cli_words(cli(exit_code=1, stderr=stderr)), stderr


def test_the_recorded_error_bodies_have_no_backslash_and_are_passed_on_as_recorded():
    for name, write, status in (("cli_stale_etag", "upload_file_revision", 400),
                                ("cli_not_found", "download_file_content", 404)):
        recorded = load(name)["stderr"]
        assert "\\" not in recorded[recorded.index("{"):recorded.index("Usage:")] and "Usage:" in recorded
        run = cli(name)
        assert outcomes.cli_words(run) == without_help(recorded) and outcomes.cli_status(run) == status
        assert outcomes.of_cli_run(write, run) == not_confirmed(without_help(recorded), go_on=True, said_by=PROGRAM)
    # JSON that is the whole of what was printed, without a backslash: written again without its tokens.
    printed = json.dumps({"error": {"message": "No.", "etag": SENTINEL}})
    assert outcomes.cli_words(cli(exit_code=1, stderr=printed)) == json.dumps({"error": {"message": "No."}})


def test_a_not_confirmed_write_says_where_to_look_for_it():
    w = Written(Outcome.NOT_CONFIRMED, None, "", False)
    for look in ("", outcomes.LOOK):
        with pytest.raises(NotConfirmed) as raised:
            outcomes.raise_unless_done(w, what="Doing it", look=look)
        assert str(raised.value) == f"Not confirmed: Doing it. Google gave no usable answer. {CHECK}"
    with pytest.raises(NotConfirmed) as raised:
        outcomes.raise_unless_done(w, what="Doing it", twin_risk=True, look="read the cells")
    assert str(raised.value) == ("Not confirmed: Doing it. Google gave no usable answer. If those words say why Google"
                                 " refused, nothing was changed. Otherwise the change may have happened: look (read the"
                                 f" cells) before trying again. {TWIN}")
