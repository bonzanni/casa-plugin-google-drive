"""Which route carries a file's bytes (design 6.1): `file_bytes.FileBytes` and `check_start`.

The build is tests/cli_standin.py with this interpreter on its first line, kept under the name
of its own hash, which the test's table lists. What the stand-in was started with is read from
its own notes: its arguments, its standard input, the file it was pointed at. Google's server is
`FakeGoogleMcp` and the sign-in a stand-in that counts what it is asked. Google's program is
never run, and nothing reaches the network.
"""
import asyncio
import base64
import dataclasses
import errno
import gc
import hashlib
import json
import logging
import os
import signal
import subprocess
import sys
import threading
import time
import tracemalloc
import warnings
import weakref
from contextlib import contextmanager, suppress
from pathlib import Path

import pytest
from casa_google_signin import (AccessToken, ConfirmationRequired, GoogleQuotaExceeded, GoogleSignInNeeded,
                                GoogleToolError, GoogleUnavailable)

import casa_handoff
import cli_builds
import cli_run
import drive_shape
import file_bytes
from builds_standin import Source, wait_for
from cli_builds import FETCH_FAILED, NO_PLATFORM, NO_START, UNLISTED, Build, Builds
from cli_run import RunDirs
from file_bytes import (EMPTY_FILE_NEEDS_CLI, EMPTY_TEXT_NEEDS_CLI, FALLBACK_NOTE, FOLDER_HOLDS_NO_CONTENT,
                        GOOGLE_TYPE_NEEDS_CONVERSION, NO_RUN_FOLDER, NOT_STAGED, OLD_REVISION_NEEDS_CLI,
                        TOOL_CALL_TEXT_DOWNLOAD_LIMIT, TOOL_CALL_UPLOAD_LIMIT, UPLOAD_LIMIT_FILE, UPLOAD_LIMIT_TEXT,
                        Downloaded, DownloadFailed, DownloadTooBig, FileBytes, TextTooLarge, check_start)
from helpers import run, without_help
from outcomes import WRONG_TYPE, Outcome, Written

HERE = Path(__file__).parent
PLATFORM = "linux-x86_64"
OUT, ERR = 1, 2
PLACEHOLDER = "<Google access token>"
ALLOW_ONCE = "ALLOW_ONCE\n"


def recorded(name: str):
    return json.loads((HERE / "fixtures" / name).read_text())


def standin(interpreter: str = sys.executable) -> bytes:
    """The stand-in as a build: its source behind a first line that names the interpreter."""
    first_line = f"#!{interpreter}\n"
    assert len(first_line) < 250, "this interpreter's path is too long for a first line"
    return (first_line + (HERE / "cli_standin.py").read_text().split("\n", 1)[1]).encode()


BUILD = standin()
CLI_CREATED = recorded("cli_create.json")["stdout"]         # the CLI's receipt for a create of 6 bytes
CLI_REVISED = recorded("cli_revision.json")["stdout"]
CLI_DOWNLOADED = recorded("cli_download.json")["stdout"]     # the CLI's receipt for a download of 43 bytes
CLI_EXPORTED = recorded("cli_export.json")["stdout"]        # and for an export of 36049 bytes
VERSION = recorded("cli_version.json")["stdout"]
NOT_FOUND = recorded("cli_not_found.json")["stderr"]
# Google's 401 through the CLI was not recorded: this is the recorded error line with that number.
UNAUTHORIZED = NOT_FOUND.replace("(status 404)", "(status 401)")
CREATED = recorded("create_file.json")                      # Google's receipt for a create of 35 bytes
# The same receipt for the type it was asked for: a receipt is held to the type asked (outcomes.held_to).
KEPT_BINARY = {**CREATED, "mimeType": "application/octet-stream"}
PLAIN_MADE = {**CREATED, "mimeType": "text/plain"}
REVISED = recorded("upload_file_revision.json")
CONVERTED = recorded("create_file_converted.json")          # Google's receipt for a create it made a Google Doc of
FOLDER_MADE = recorded("create_folder.json")                # and for a folder: no fileSize
CLI_CONVERTED = json.dumps({**json.loads(CLI_CREATED), "mimeType": CONVERTED["mimeType"], "fileSize": "1"}, indent=2)
DOWNLOAD_ANSWER = recorded("download_file_content_text.json")
NOTES = base64.b64decode(DOWNLOAD_ANSWER["content"])
SIX = b"6bytes"
OLD = (HERE / "fixtures" / "rev_old.md").read_bytes()       # two contents of 35 bytes each
CURRENT = (HERE / "fixtures" / "rev_current.md").read_bytes()
FACTS = drive_shape.facts(recorded("get_file_metadata_text.json"))
PARENT = "1wov_PwY4cOt48PqoBgx7GCra30AAmRLQ"
REVISION = "0B1vT8JIbGFfSEmVaNJYCCMzRKystPJk4INgXaTL0K9koj2QXLI"
WRITING = ("create_file", "upload_file_revision")

assert (len(SIX), len(OLD), len(CURRENT)) == (6, 35, 35) and OLD != CURRENT
assert json.loads(CLI_CREATED)["fileSize"] == "6" and CREATED["fileSize"] == "35"


class SignIn:
    """The library's `SignIn` as far as `FileBytes` uses it. Every token it gives has a value of
    its own, which the leak guard remembers."""

    def __init__(self, guard):
        self._guard = guard
        self.asked: list[bool] = []     # `refresh`, call by call
        self.values: list[str] = []     # the value given at each call that gave a token
        self.instead: list = []         # what the next calls give in place of a new token
        self.when_asked = None          # called with `refresh`, before the answer
        self.events: list | None = None

    def access_token(self, *, refresh: bool = False):
        self.asked.append(refresh)
        if self.events is not None:
            self.events.append("refresh" if refresh else "token")
        if self.when_asked is not None:
            self.when_asked(refresh)
        if self.instead:
            given = self.instead.pop(0)
            if isinstance(given, BaseException):
                raise given
            return given
        value = f"ya29.a0-Test_Value-{len(self.asked):02d}.0123456789abcdef"
        self._guard.remember(value)
        self.values.append(value)
        return AccessToken(value)


class Rig:
    """One data folder, with its builds, its run folders, a sign-in and Google, and the `FileBytes` over them."""

    def __init__(self, root: Path, google, guard, *, build: bytes = BUILD, on_disk: bool = True,
                 source=None, platform: str = PLATFORM, older: bool = False):
        root.mkdir()
        self.root = root
        self.data = root / "data"
        self.cli = self.data / "cli"
        self.cli.mkdir(parents=True)
        self.seen = root / "seen"       # what the stand-in notes about its starts
        self.seen.mkdir()
        self.sha = hashlib.sha256(build).hexdigest()
        self.program = self.cli / f"gwscli-{self.sha}"
        self.build = Build(self.program, self.sha, "9.9.9")
        self.source = Source(build) if source is None else source
        table = {self.sha: "9.9.9"}
        if older:           # a second build, listed after the first, on disk too: its `version` ends well
            data = build + b"\n# an older build\n"
            self.older = Build(self.cli / f"gwscli-{hashlib.sha256(data).hexdigest()}",
                               hashlib.sha256(data).hexdigest(), "1.1.1")
            self.older.path.write_bytes(data)
            self.older.path.chmod(0o600)
            Path(f"{self.older.path}.plan").write_text(json.dumps(
                [["args_add", str(self.seen / "older-starts")], ["write", OUT, VERSION]]))
            table[self.older.sha256] = "1.1.1"
        self.builds = Builds(self.data, table={PLATFORM: table}, platform=platform, fetch=self.source)
        self.run_dirs = RunDirs(self.data)
        self.signin = SignIn(guard)
        self.google = google
        self.files = FileBytes(self.signin, google, self.builds, self.run_dirs)
        if on_disk:
            self.program.write_bytes(build)
            self.program.chmod(0o600)
        self.plan()

    def plan(self, *transfer, version=None) -> None:
        """What the build does. At every start it notes its arguments and its standard input. For
        `version` it then prints a version and ends well, or does `version`'s steps; for anything
        else it does `transfer`'s."""
        steps = [["args_add", str(self.seen / "starts")],
                 ["on", "version",
                  [["stdin_add", str(self.seen / "version-stdins")],
                   *([["write", OUT, VERSION]] if version is None else version)],
                  [["stdin_add", str(self.seen / "stdins")], *transfer]]]
        Path(f"{self.program}.plan").write_text(json.dumps(steps))

    def known(self) -> None:
        """As after a `version` run this process saw end well."""
        self.builds.note_started(self.build)

    def _lines(self, name: str) -> list:
        path = self.seen / name
        return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []

    def starts(self) -> list[list[str]]:
        """The arguments of every start of the build, in order, as the stand-in itself noted them."""
        return self._lines("starts")

    def older_starts(self) -> list[list[str]]:
        return self._lines("older-starts")

    def transfers(self) -> list[list[str]]:
        return [args for args in self.starts() if args != ["version"]]

    def stdins(self) -> list[str]:
        """The standard input of every transfer's start, in order."""
        return self._lines("stdins")

    def version_stdins(self) -> list[str]:
        return self._lines("version-stdins")

    def end_survivor(self) -> None:
        """The test's own clean-up of a process the stand-in started outside its group."""
        survivor = self.seen / "grandchild.pid"
        if survivor.exists():
            wait_for(lambda: survivor.read_text().isdigit(), "the grandchild's process id")
            with suppress(ProcessLookupError):
                os.kill(int(survivor.read_text()), signal.SIGKILL)

    def holds_the_output(self) -> list:
        """A step: something the program starts leaves its group and holds its output open."""
        return ["grandchild", {"seconds": 6, "pid": str(self.seen / "grandchild.pid"), "leave_group": True}]

    def notes(self) -> list[str]:
        return sorted(path.name for path in self.cli.glob("nostart-*"))

    def folders(self) -> list[Path]:
        runs = self.data / "runs"
        return [path for path in runs.iterdir() if path.is_dir()] if runs.exists() else []

    def writes(self) -> list:
        """The calls of a writing tool Google received."""
        return [call for call in self.google.calls if call[0] in WRITING]

    def spy(self, monkeypatch) -> list:
        """One list, in order: every `ready`, every spawn (the program it names and its first two
        arguments) and every token asked for."""
        events: list = []
        ready, spawn = self.builds.ready, asyncio.create_subprocess_exec

        def spied_ready(build):
            events.append("ready")
            return ready(build)

        async def spied_spawn(*args, **kwargs):
            # python -I -S cli_launch.py <pid> <note fd> <go fd> <program> <arguments...>
            events.append(("start", args[7], *args[8:10]))
            return await spawn(*args, **kwargs)

        monkeypatch.setattr(self.builds, "ready", spied_ready)
        monkeypatch.setattr(asyncio, "create_subprocess_exec", spied_spawn)
        self.signin.events = events
        return events


@pytest.fixture
def rig_of(tmp_path, fake, leak_guard):
    made = []

    def make(**kwargs) -> Rig:
        made.append(Rig(tmp_path / f"rig-{len(made)}", fake, leak_guard, **kwargs))
        return made[-1]

    return make


@pytest.fixture
def rig(rig_of) -> Rig:
    return rig_of()


@pytest.fixture(autouse=True)
def nothing_left_behind(leak_guard, caplog, tmp_path):
    """Every test runs under the library's leak guard, with every log record made. Afterwards: no
    descriptor more than before, no child left running or uncollected, no run folder, and nothing
    the loop had to report as an error."""
    caplog.set_level(logging.DEBUG)
    before = len(os.listdir("/proc/self/fd"))
    yield
    gc.collect()
    assert len(os.listdir("/proc/self/fd")) == before
    with pytest.raises(ChildProcessError):
        os.waitpid(-1, os.WNOHANG)
    assert [path for path in tmp_path.glob("rig-*/data/runs/*") if path.is_dir()] == []
    logged = [*caplog.get_records("call"), *caplog.records]
    assert [record.getMessage() for record in logged if record.levelno >= logging.ERROR] == []


def kinds(events: list) -> list[str]:
    """The spied events without what each start named."""
    return [event if isinstance(event, str) else event[0] for event in events]


def flags(arguments: list[str]) -> dict[str, str]:
    return dict(argument[2:].split("=", 1) for argument in arguments if argument.startswith("--"))


def create(rig: Rig, data: bytes = SIX, **given):
    given = {"title": "Upload.bin", "parent_id": PARENT, "mime_type": "application/octet-stream",
             "convert": False, **given}
    return run(lambda: rig.files.create(data=data, **given))


def revise(rig: Rig, data: bytes = SIX, **given):
    given = {"file_id": FACTS.id, "etag": FACTS.etag, "mime_type": "text/markdown", **given}
    return run(lambda: rig.files.revise(data=data, **given))


def download(rig: Rig, facts=FACTS, **given) -> Downloaded:
    return run(lambda: rig.files.download(facts, **given))


# name: (the call, Google's tool, the CLI's receipt, Google's receipt, the data the tool-call receipt fits)
UPLOADS = {"create": (create, "create_file", CLI_CREATED, CREATED),
           "revise": (revise, "upload_file_revision", CLI_REVISED, REVISED)}
upload_kinds = pytest.mark.parametrize("kind", list(UPLOADS))


def takes(rig: Rig, receipt: str = CLI_CREATED) -> list:
    """Steps of an upload that ends well: the stand-in keeps a copy of the file it was pointed at."""
    return [["copy", "filePath", str(rig.seen / "uploaded")], ["write", OUT, receipt]]


def says(size, receipt: str = CLI_DOWNLOADED) -> str:
    """The CLI's recorded receipt for a download, naming `size` as what it wrote."""
    printed = json.loads(receipt)
    assert type(printed["sizeBytes"]) is int and printed["fileSize"] == printed["sizeBytes"]
    return json.dumps({**printed, "fileSize": size, "sizeBytes": size}, indent=2) + "\n"


def arrives(data: bytes, printed: str) -> list:
    """Steps of a download that ends well: the bytes it writes, and what it prints."""
    return [["put", "destinationPath", data.hex()], ["write", OUT, printed]]


def serves(data: bytes) -> list:
    """Steps of a download that ends well, with a receipt that names the size it wrote."""
    return arrives(data, says(len(data)))


def no_build(rig_of, why: str) -> Rig:
    """A session without a build, for the reason given."""
    if why == NO_PLATFORM:
        return rig_of(on_disk=False, platform="plan9-mips")
    if why == FETCH_FAILED:
        return rig_of(on_disk=False, source=Source(refuses=OSError("no route")))
    if why == UNLISTED:
        return rig_of(on_disk=False, source=Source(b"another build"))
    assert why == NO_START
    rig = rig_of()
    rig.builds.note_start_failure(rig.build, "noted by the test")
    return rig


def test_a_build_that_does_not_start_gives_way_to_the_next_one_on_disk_in_the_same_call(rig_of):
    rig = rig_of(older=True)
    assert run(rig.files.route) == (rig.build, "") and rig.older_starts() == []     # the first listed, when it starts
    rig.builds.forget_started(rig.build)
    rig.plan(version=[["exit", 3]])
    assert run(rig.files.route) == (rig.older, "")
    assert rig.starts() == [["version"], ["version"]] and rig.older_starts() == [["version"]]
    assert rig.notes() == [f"nostart-{rig.sha}.json"]
    # From then on the older one, with no further check of either.
    assert run(rig.files.route) == (rig.older, "") and len(rig.starts()) == 2 and len(rig.older_starts()) == 1


def test_a_build_ended_by_a_signal_gives_way_for_that_call_only(rig_of):
    """No note is written about it: the next call tries it again."""
    rig = rig_of(older=True)
    rig.plan(version=[["kill_self", signal.SIGKILL]])
    assert run(rig.files.route) == (rig.older, "") and rig.notes() == []
    rig.plan()
    assert run(rig.files.route) == (rig.build, "")


def test_a_transfer_does_not_try_a_build_noted_as_not_starting(rig_of):
    rig = rig_of(older=True)
    rig.builds.note_start_failure(rig.older, "noted by the test")
    rig.plan(version=[["exit", 3]])
    assert run(rig.files.route) == (None, NO_START) and rig.older_starts() == []
    assert run(rig.files.route) == (None, NO_START) and len(rig.starts()) == 1     # both noted: nothing is started


reasons = pytest.mark.parametrize("why", [NO_PLATFORM, FETCH_FAILED, UNLISTED, NO_START],
                                  ids=["no platform", "fetch failed", "unlisted", "does not start"])


# --- the fixed values --------------------------------------------------------------------------

def test_the_fixed_values():
    assert TOOL_CALL_UPLOAD_LIMIT == 7_000_000
    assert TOOL_CALL_TEXT_DOWNLOAD_LIMIT == 10 * 1024 * 1024 == 10_485_760
    assert issubclass(DownloadFailed, ValueError) and issubclass(DownloadTooBig, DownloadFailed)
    assert issubclass(TextTooLarge, ValueError) and not issubclass(TextTooLarge, DownloadFailed)
    assert DownloadTooBig(26_214_400).size == 26_214_400
    assert [field.name for field in dataclasses.fields(Downloaded)] == ["data", "route", "why_fallback"]
    with pytest.raises(dataclasses.FrozenInstanceError):
        Downloaded(b"", "cli", "").route = "tool call"
    assert UPLOAD_LIMIT_FILE == ("This file is {size} bytes. Without Google's file-transfer program a tool call takes"
                                 " at most 7,000,000 bytes, and {reason}. Run setup_google_drive to try installing it.")
    assert UPLOAD_LIMIT_TEXT == ("This text is {size} bytes and text given inline travels in the tool call, which"
                                 " takes at most 7,000,000 bytes. Put it in a file and pass handoff_path.")
    assert OLD_REVISION_NEEDS_CLI == ("An older version can only be downloaded with Google's file-transfer program,"
                                      " and {reason}.")
    assert FALLBACK_NOTE == ("Moved inside the tool call because {reason}; its limits apply (7,000,000 bytes up,"
                             " about 10 MB down, no older versions).")
    assert NOT_STAGED == "The file could not be prepared for upload on this machine ({error})."
    assert NO_RUN_FOLDER == "The folder for this download could not be made on this machine ({error})."
    assert EMPTY_TEXT_NEEDS_CLI == (
        "Google's tool call takes no empty content except for its own file types, so an empty file can only be"
        " made with Google's file-transfer program, and {reason}. Give some text, or for an empty Google Doc give"
        " contentMimeType application/vnd.google-apps.document and no textContent. Run setup_google_drive to try"
        " installing it.")
    assert GOOGLE_TYPE_NEEDS_CONVERSION == (
        "Google makes a Google file of content only by converting it: give the content's own type as"
        " contentMimeType (such as text/plain, text/csv or text/markdown, or leave it empty) and"
        " convertToGoogleType true.")
    assert FOLDER_HOLDS_NO_CONTENT == ("A folder holds no content. To make a folder, give neither textContent nor"
                                       " handoff_path.")
    assert EMPTY_FILE_NEEDS_CLI == (
        "This file is empty, and Google's tool call takes no empty content except for its own file types, so it can"
        " only be uploaded with Google's file-transfer program, and {reason}. Run setup_google_drive to try"
        " installing it.")


# --- with a build: the CLI carries a handoff file ----------------------------------------------

def test_a_handoff_file_goes_through_the_cli_when_there_is_a_build(rig):
    pdf_made = json.dumps({**json.loads(CLI_CREATED), "mimeType": "application/pdf"}, indent=2)
    rig.plan(*takes(rig, pdf_made))
    written, why = create(rig, title="Report.pdf", mime_type="application/pdf")
    assert (written.outcome, written.receipt, why) == (Outcome.DONE, json.loads(pdf_made), "")
    assert rig.google.calls == []                       # nothing in a tool call, so no base64Content
    (arguments,) = rig.transfers()
    staged = Path(flags(arguments)["filePath"])
    assert arguments == ["drive", "create_file", f"--filePath={staged}", "--title=Report.pdf",
                         f"--parentId={PARENT}", "--contentMimeType=application/pdf",
                         "--disableConversionToGoogleType=true", f"--oauth_token={rig.signin.values[0]}"]
    # The file was inside the run folder, which is gone, and held exactly the bytes.
    assert staged.name == "upload" and staged.parent.parent == rig.data / "runs" and not staged.parent.exists()
    assert (rig.seen / "uploaded").read_bytes() == SIX
    assert rig.stdins() == [ALLOW_ONCE] and rig.signin.asked == [False]

    # A revision; a create that Google may convert, at the top of My Drive.
    rig.plan(*takes(rig, CLI_REVISED))
    written, why = revise(rig, CURRENT)
    assert (written.outcome, written.receipt, why) == (Outcome.DONE, json.loads(CLI_REVISED), "")
    arguments = rig.transfers()[-1]
    assert arguments == ["drive", "upload_file_revision", f"--filePath={flags(arguments)['filePath']}",
                         f"--fileId={FACTS.id}", f"--etag={FACTS.etag}", "--contentMimeType=text/markdown",
                         f"--oauth_token={rig.signin.values[1]}"]
    assert (rig.seen / "uploaded").read_bytes() == CURRENT
    rig.plan(*takes(rig, CLI_CONVERTED))
    written, why = create(rig, CURRENT, parent_id="", convert=True)
    # Converted: the size Google names is not compared with the bytes sent.
    assert (written.outcome, written.receipt, why) == (Outcome.DONE, json.loads(CLI_CONVERTED), "")
    arguments = rig.transfers()[-1]
    assert "parentId" not in flags(arguments) and flags(arguments)["disableConversionToGoogleType"] == "false"
    assert rig.google.calls == [] and rig.stdins() == [ALLOW_ONCE] * 3
    assert [args for args in rig.starts() if args == ["version"]] == [["version"]]


def test_an_unconverted_create_is_done_only_at_the_size_sent(rig):
    # The CLI's receipt names 6 bytes.
    rig.plan(*takes(rig))
    written, _ = create(rig, CURRENT)
    assert written.outcome is Outcome.NOT_CONFIRMED and written.receipt is None
    assert written.words == "The file's size reads 6 bytes and 35 were sent."
    assert (written.go_on, written.said_by) == (True, "") and len(rig.transfers()) == 1 and rig.google.calls == []
    assert len(rig.transfers()) == 1 and rig.google.calls == []


# How the content is sent: a handoff file by the CLI, a handoff file by tool call, text.
CREATES = ["a handoff file by the CLI", "a handoff file by tool call", "text"]
# What Google answers to a create it was asked to convert: (its receipt, the outcome, the words).
MIXED_DOC = "Application/VND.Google-Apps.Document"     # MIME types are case-insensitive
MIXED_FOLDER = "Application/Vnd.Google-Apps.FOLDER"
ASKED_TO_CONVERT = {
    "it became a Google file": (CONVERTED, Outcome.DONE, ""),
    "it became a Google file and no size is named": (
        {key: value for key, value in CONVERTED.items() if key != "fileSize"}, Outcome.DONE, ""),
    "kept as it was, at the size sent": (KEPT_BINARY, Outcome.DONE, ""),
    "kept as it was, at another size": (
        {**KEPT_BINARY, "fileSize": "6"}, Outcome.NOT_CONFIRMED, "The file's size reads 6 bytes and 35 were sent."),
    "kept as it was, and no size is named": (
        {key: value for key, value in KEPT_BINARY.items() if key != "fileSize"}, Outcome.NOT_CONFIRMED,
        "Google's receipt names no readable size; 35 bytes were sent."),
}


def created_as(rig_of, how: str, receipt: dict, convert: bool, mime_type: str | None = None,
               data: bytes = CURRENT) -> tuple[Rig, Written]:
    """A create of `data` (35 bytes) sent `how`, to which Google answers `receipt`."""
    typed = {"mime_type": mime_type} if mime_type else {}
    if how == "a handoff file by the CLI":
        rig = rig_of()
        rig.known()
        rig.plan(*takes(rig, json.dumps(receipt, indent=2)))
        written, why = create(rig, data, convert=convert, **typed)
        assert why == "" and (rig.seen / "uploaded").read_bytes() == data
    else:
        rig = no_build(rig_of, NO_PLATFORM)
        rig.google.answers["create_file"] = [receipt]
        if how == "text":
            # The type every route asks for by default, so one receipt kept as it was fits all three.
            written = run(lambda: rig.files.create_text(title="Draft.md", parent_id=PARENT,
                                                        mime_type=mime_type or "application/octet-stream",
                                                        convert=convert, text=data.decode()))
        else:
            written, why = create(rig, data, convert=convert, **typed)
            assert why == NO_PLATFORM
    return rig, written


@pytest.mark.parametrize("how", CREATES)
@pytest.mark.parametrize("answer", list(ASKED_TO_CONVERT))
def test_a_create_asked_to_convert_is_held_to_its_size_unless_it_became_a_google_file(rig_of, how, answer):
    """Guard 3 (the gate on Tasks 11 to 15, round 1). Google converts only a type it has a Google type for.
    What it keeps as it was is as many bytes as were sent, whatever was asked."""
    receipt, outcome, words = ASKED_TO_CONVERT[answer]
    rig, written = created_as(rig_of, how, receipt, convert=True)
    assert (written.outcome, written.words, written.go_on) == (outcome, words, True)
    assert written.receipt == (receipt if outcome is Outcome.DONE else None)
    # Sent once, by the one route, whatever came back.
    by_cli = how == "a handoff file by the CLI"
    assert len(rig.transfers()) == (1 if by_cli else 0) and len(rig.google.calls) == (0 if by_cli else 1)
    if by_cli:
        assert flags(rig.transfers()[0])["disableConversionToGoogleType"] == "false"
    else:
        assert rig.google.calls[0][1]["disableConversionToGoogleType"] is False


@pytest.mark.parametrize("how", CREATES)
def test_a_create_not_asked_to_convert_that_became_a_google_file_is_not_confirmed(rig_of, how):
    # The receipt names a Google file, and nothing asked for that: another type than was asked for, whatever
    # its size (held_to's "kept as it is" rows, which hold this case that once had its own rule).
    for size in ("1", "35"):
        rig, written = created_as(rig_of, how, dict(CONVERTED, fileSize=size), convert=False)
        assert (written.outcome, written.receipt) == (Outcome.NOT_CONFIRMED, None)
        assert written.words == WRONG_TYPE.format(made=CONVERTED["mimeType"], asked="application/octet-stream")
        assert written.go_on is True
    rig, written = created_as(rig_of, how, KEPT_BINARY, convert=False)
    assert (written.outcome, written.receipt) == (Outcome.DONE, KEPT_BINARY)


# A create of a Google type is empty (content of one is refused), and an empty one never goes by the CLI.
@pytest.mark.parametrize("how", [how for how in CREATES if how != "a handoff file by the CLI"])
def test_a_create_of_a_google_type_is_not_held_to_its_size(rig_of, how):
    data = b""
    """Asking for a Google type asks Google to make a Google file, whose size is never the bytes sent (seen
    live: an empty Doc's receipt named 1 byte). Unless Google kept the content as it came."""
    receipt = dict(CONVERTED, fileSize="1")
    for mime_type in (drive_shape.GOOGLE_DOC, MIXED_DOC):
        rig, written = created_as(rig_of, how, receipt, convert=False, mime_type=mime_type, data=data)
        assert (written.outcome, written.receipt) == (Outcome.DONE, receipt)
    # What came back is not the type asked for: not confirmed, whatever its size.
    for size in ("6", str(len(data))):
        rig, written = created_as(rig_of, how, {**KEPT_BINARY, "fileSize": size}, convert=False,
                                  mime_type=drive_shape.GOOGLE_DOC, data=data)
        assert written.outcome is Outcome.NOT_CONFIRMED
        assert written.words == WRONG_TYPE.format(made=KEPT_BINARY["mimeType"], asked=drive_shape.GOOGLE_DOC)
    # Not a Google type: a size mismatch is still not confirmed.
    rig, written = created_as(rig_of, how, {**KEPT_BINARY, "fileSize": "6"}, convert=False, data=data or b"x")
    assert written.outcome is Outcome.NOT_CONFIRMED
    # A Google file of another type than was asked for is no answer to the request, converted or not.
    sheet = dict(CONVERTED, mimeType=drive_shape.GOOGLE_SHEET, fileSize="1")
    for convert in (False, True):
        rig, written = created_as(rig_of, how, sheet, convert=convert, mime_type=drive_shape.GOOGLE_DOC, data=data)
        assert written.outcome is Outcome.NOT_CONFIRMED
        assert written.words == WRONG_TYPE.format(made=drive_shape.GOOGLE_SHEET, asked=drive_shape.GOOGLE_DOC)
    # The receipt's type is compared in any case.
    shouting = dict(CONVERTED, mimeType=drive_shape.GOOGLE_DOC.upper(), fileSize="1")
    rig, written = created_as(rig_of, how, shouting, convert=False, mime_type=MIXED_DOC, data=data)
    assert written.outcome is Outcome.DONE


# --- one decision: what a create's receipt is held to, by what was asked (outcomes.held_to) ------------

REQUESTED = {"text/markdown": "text/markdown", "TEXT/Markdown": "TEXT/Markdown", "a Doc": drive_shape.GOOGLE_DOC,
             "a Doc, mixed case": MIXED_DOC}
RECEIVED = {"a Doc": drive_shape.GOOGLE_DOC, "a DOC, upper case": drive_shape.GOOGLE_DOC.upper(),
            "a Sheet": drive_shape.GOOGLE_SHEET, "a folder": MIXED_FOLDER, "text/markdown": "text/markdown",
            "TEXT/MARKDOWN": "TEXT/MARKDOWN", "application/pdf": "application/pdf"}
# The route, and the content it carries: 35 bytes, or an empty text (by the CLI unless the type is Google's).
ROUTES = {"text by tool call": CURRENT, "a handoff file by tool call": CURRENT, "a handoff file by the CLI": CURRENT,
          "an empty text": b"", "an empty handoff file by tool call": b""}


def google(kind: str) -> bool:
    return kind.lower().startswith(drive_shape.GOOGLE_PREFIX)


def expected(requested: str, convert: bool, received: str, data: bytes, by_cli: bool) -> str:
    """The table, written out apart from the code that decides it: "made" (done whatever the size),
    "size" (done only at the size sent), "wrong" (not confirmed whatever the size), or refused before
    anything is written: "convert" (content of a Google type) or "no cli" (an empty file without the CLI)."""
    asked, got = requested.lower(), received.lower()
    if data and google(asked):
        return "convert"
    if not data and not google(asked) and not by_cli:
        return "no cli"
    if google(asked):
        return "made" if got == asked else "wrong"
    if convert and google(got) and got != drive_shape.FOLDER:
        return "made"
    return "size" if got == asked else "wrong"      # kept as it was sent: the type asked for, at its size


@pytest.mark.parametrize("same_size", [True, False], ids=["the size sent", "another size"])
@pytest.mark.parametrize("received", list(RECEIVED))
@pytest.mark.parametrize("convert", [False, True], ids=["kept", "convert"])
@pytest.mark.parametrize("requested", list(REQUESTED))
@pytest.mark.parametrize("route", list(ROUTES))
def test_a_creates_receipt_is_held_to_what_was_asked(rig_of, route, requested, convert, received, same_size):
    data, mime_type, kind = ROUTES[route], REQUESTED[requested], RECEIVED[received]
    size = len(data) if same_size else len(data) + 1
    receipt = dict(CONVERTED, mimeType=kind, fileSize=str(size))
    by_cli = route == "a handoff file by the CLI" or (route == "an empty text" and not google(mime_type))
    held = expected(mime_type, convert, kind, data, by_cli)
    if by_cli:
        rig = rig_of()
        rig.known()
        rig.plan(*takes(rig, json.dumps(receipt, indent=2)))
    else:
        rig = no_build(rig_of, NO_PLATFORM)
        rig.google.answers["create_file"] = [receipt]
    if "handoff" in route:
        written, _ = create(rig, data, mime_type=mime_type, convert=convert)
    else:
        written = create_text(rig, data.decode(), mime_type=mime_type, convert=convert)
    if held in ("convert", "no cli"):
        assert (written.outcome, written.receipt, written.said_by) == (Outcome.NOT_DONE, None, "")
        assert written.words == (GOOGLE_TYPE_NEEDS_CONVERSION if held == "convert" else
                                 EMPTY_FILE_NEEDS_CLI.format(reason=NO_PLATFORM))
        assert rig.transfers() == [] and rig.google.calls == [] and rig.signin.asked == []
        return
    if held == "made" or (held == "size" and same_size):
        assert (written.outcome, written.receipt) == (Outcome.DONE, receipt)
    else:
        assert (written.outcome, written.receipt) == (Outcome.NOT_CONFIRMED, None)
        assert written.words == (WRONG_TYPE.format(made=kind, asked=mime_type.lower()) if held == "wrong" else
                                 f"The file's size reads {size} bytes and {len(data)} were sent.")
    # One write, by the one route.
    assert (len(rig.transfers()), len(rig.google.calls)) == ((1, 0) if by_cli else (0, 1))


@pytest.mark.parametrize("convert", [False, True], ids=["kept", "convert"])
@pytest.mark.parametrize("given", ["a handoff file, with a build", "a handoff file, without a build",
                                   "text, with a build", "text, without a build"])
def test_content_of_a_google_type_is_not_done_before_anything_is_written(rig_of, given, convert):
    """Google refuses content given a Google type (seen live: "Creating a first party item with content
    requires an external mime type."); it makes a Google file of content only by converting it."""
    rig = rig_of()
    if "without" in given:
        rig.builds.note_start_failure(rig.build, "noted by the test")
    else:
        rig.known()
    for mime_type in (drive_shape.GOOGLE_DOC, MIXED_DOC, drive_shape.GOOGLE_SHEET):
        if given.startswith("text"):
            written = create_text(rig, "Hello from Casa", mime_type=mime_type, convert=convert)
        else:
            written, why = create(rig, CURRENT, mime_type=mime_type, convert=convert)
            assert why == ""
        assert (written.outcome, written.receipt, written.said_by, written.go_on) == (Outcome.NOT_DONE, None, "", True)
        assert written.words == GOOGLE_TYPE_NEEDS_CONVERSION
    assert rig.google.calls == [] and rig.starts() == [] and rig.signin.asked == []


# How content of the folder type is given: (the route, the content).
FOLDER_CONTENT = {"a handoff file, with a build": (True, CURRENT), "an empty handoff file, with a build": (True, b""),
                  "a handoff file, without a build": (False, CURRENT),
                  "an empty handoff file, without a build": (False, b""),
                  "text, with a build": (True, "x"), "text, without a build": (False, "x")}


@pytest.mark.parametrize("given", list(FOLDER_CONTENT))
def test_content_of_the_folder_type_is_not_done_before_anything_is_written(rig_of, given):
    """A folder holds no content: a receipt for the folder would confirm bytes that went nowhere."""
    with_build, content = FOLDER_CONTENT[given]
    rig = rig_of()
    if with_build:
        rig.known()
    else:
        rig.builds.note_start_failure(rig.build, "noted by the test")
    for mime_type in (drive_shape.FOLDER, MIXED_FOLDER):
        if isinstance(content, str):
            written = create_text(rig, content, mime_type=mime_type)
        else:
            written, why = create(rig, content, mime_type=mime_type)
            assert why == ""
        assert (written.outcome, written.receipt, written.said_by, written.go_on) == (Outcome.NOT_DONE, None, "", True)
        assert written.words == FOLDER_HOLDS_NO_CONTENT
    assert rig.google.calls == [] and rig.starts() == [] and rig.signin.asked == []


@pytest.mark.parametrize("cli", ["available", "unavailable"])
def test_an_empty_text_of_the_folder_type_makes_the_folder_by_tool_call(rig_of, cli):
    rig = rig_of()
    if cli == "available":
        rig.known()
    else:
        rig.builds.note_start_failure(rig.build, "noted by the test")
    rig.google.answers["create_file"] = [FOLDER_MADE]
    written = create_text(rig, "", title="Archive", mime_type=MIXED_FOLDER)
    assert (written.outcome, written.receipt) == (Outcome.DONE, FOLDER_MADE)
    assert rig.google.calls == [("create_file", {
        "title": "Archive", "parentId": PARENT, "contentMimeType": drive_shape.FOLDER,
        "disableConversionToGoogleType": True, "textContent": ""}, "once")]
    assert rig.starts() == []


def test_an_upload_reads_the_plugins_copy_not_the_handoff_path(rig, tmp_path):
    handoff = tmp_path / "Report.pdf"
    handoff.write_bytes(b"%PDF-1.7 captured")
    data = handoff.read_bytes()                         # the capture
    rig.signin.when_asked = lambda refresh: handoff.unlink()    # gone before the run
    rig.plan(*takes(rig, CLI_REVISED))
    written, _ = revise(rig, data)
    assert written.outcome is Outcome.DONE and not handoff.exists()
    (arguments,) = rig.transfers()
    assert flags(arguments)["filePath"] != str(handoff) and str(handoff) not in arguments
    assert (rig.seen / "uploaded").read_bytes() == b"%PDF-1.7 captured"


def test_with_a_build_no_size_is_too_large_for_an_upload(rig):
    rig.plan(*takes(rig, CLI_REVISED))
    data = b"\0" * (TOOL_CALL_UPLOAD_LIMIT + 1)
    written, why = revise(rig, data)
    assert (written.outcome, why) == (Outcome.DONE, "") and rig.google.calls == []
    assert (rig.seen / "uploaded").stat().st_size == TOOL_CALL_UPLOAD_LIMIT + 1


# --- no token before this process saw the build start -------------------------------------------

@pytest.mark.parametrize("where", ["fetched by this transfer", "already on disk"])
def test_no_build_gets_a_token_before_this_process_saw_it_start(rig_of, where):
    rig = rig_of(on_disk=where == "already on disk")
    rig.plan(*takes(rig))
    at_the_token = []
    rig.signin.when_asked = lambda refresh: at_the_token.append((rig.starts(), rig.builds.has_started(rig.build)))
    assert not rig.builds.has_started(rig.build)
    written, why = create(rig)
    assert (written.outcome, why) == (Outcome.DONE, "")
    assert rig.source.fetches == (0 if where == "already on disk" else 1)
    version, transfer = rig.starts()
    assert version == ["version"]                       # no token argument, and nothing else
    assert transfer[:2] == ["drive", "create_file"] and transfer[-1] == f"--oauth_token={rig.signin.values[0]}"
    # When the token was asked for, the version run was over and had ended well.
    assert at_the_token == [([["version"]], True)]
    assert rig.stdins() == [ALLOW_ONCE] and rig.version_stdins() == [""]
    # A second transfer starts no further version.
    written, _ = create(rig)
    assert written.outcome is Outcome.DONE
    assert [args[0] for args in rig.starts()] == ["version", "drive", "drive"] and rig.signin.asked == [False, False]
    assert rig.notes() == []


def test_a_build_whose_version_run_fails_gets_no_token_and_a_note(rig):
    rig.plan(*takes(rig), version=[["write", ERR, "cannot run here\n"], ["exit", 1]])
    rig.google.answers.update(create_file=[KEPT_BINARY], download_file_content=[DOWNLOAD_ANSWER])
    written, why = create(rig, CURRENT)
    # Carried by the tool call instead, and it says why.
    assert (written.outcome, why) == (Outcome.DONE, NO_START)
    assert rig.signin.asked == [] and rig.starts() == [["version"]]
    assert rig.notes() == [f"nostart-{rig.sha}.json"] and not rig.builds.has_started(rig.build)
    # From now on the note answers, without a start.
    written, why = create(rig, b"\0" * (TOOL_CALL_UPLOAD_LIMIT + 1))
    assert written.outcome is Outcome.NOT_DONE and why == NO_START
    assert written.words == UPLOAD_LIMIT_FILE.format(size=7_000_001, reason=NO_START) and written.said_by == ""
    assert written.go_on is True                        # it concerns this file alone
    got = download(rig)
    assert got == Downloaded(NOTES, "tool call", NO_START)
    with pytest.raises(DownloadFailed) as failed:
        download(rig, revision_id=REVISION)
    assert str(failed.value) == OLD_REVISION_NEEDS_CLI.format(reason=NO_START)
    assert rig.signin.asked == [] and rig.starts() == [["version"]] and len(rig.google.calls) == 2


def spawn_fails_once(monkeypatch) -> None:
    real, failed = asyncio.create_subprocess_exec, []

    async def spawn(*args, **kwargs):
        if not failed:
            failed.append(True)
            raise OSError(errno.EAGAIN, os.strerror(errno.EAGAIN))
        return await real(*args, **kwargs)

    monkeypatch.setattr(asyncio, "create_subprocess_exec", spawn)


def launcher(monkeypatch, tmp_path, source: str | None) -> None:
    """Another launcher in place of the plugin's first lines; None for one that is not there."""
    path = tmp_path / "launcher.py"
    if source is not None:
        path.write_text(source)
    monkeypatch.setattr(cli_run, "LAUNCHER", path)


KILLED = "import os, signal\nos.kill(os.getpid(), signal.SIGKILL)\n"
GONE_PARENT = "import os, sys\nos.write(int(sys.argv[2]), b'G')\nos._exit(111)\n"
OWN_STEP_FAILED = "import os, sys\nos.write(int(sys.argv[2]), b'L')\nos._exit(111)\n"
SILENT = "print('{\"id\": \"looks-like-a-receipt\", \"mimeType\": \"text/plain\", \"fileEtag\": \"x\"}')\n"
SLOW = "import time\ntime.sleep(30)\n"


@pytest.mark.parametrize("how", ["the spawn fails", "killed before it becomes the program", "the launcher is missing"])
def test_a_version_run_that_failed_for_a_passing_reason_is_run_again_before_any_token(rig, monkeypatch, tmp_path, how):
    rig.plan(*takes(rig))
    rig.google.answers["create_file"] = [KEPT_BINARY]
    with monkeypatch.context() as patched:
        if how == "the spawn fails":
            spawn_fails_once(patched)
        else:
            launcher(patched, tmp_path, KILLED if how == "killed before it becomes the program" else None)
        written, why = create(rig, CURRENT)
    # This call goes without the CLI; nothing is held against the build.
    assert (written.outcome, why) == (Outcome.DONE, NO_START) and len(rig.google.calls) == 1
    assert rig.signin.asked == [] and rig.starts() == [] and rig.notes() == []
    assert not rig.builds.has_started(rig.build)
    # The next transfer runs `version` again, takes its token only once that ended well, and goes through the CLI.
    at_the_token = []
    rig.signin.when_asked = lambda refresh: at_the_token.append((rig.starts(), rig.builds.has_started(rig.build)))
    written, why = create(rig)
    assert (written.outcome, why) == (Outcome.DONE, "") and len(rig.google.calls) == 1
    assert at_the_token == [([["version"]], True)]
    assert [args[0] for args in rig.starts()] == ["version", "drive"]


def test_two_transfers_at_once_each_see_the_build_start_before_their_token(rig):
    # The version run takes a while and leaves a mark at its end: a token asked for while one is
    # still running, with none over yet, would find no mark.
    ended = rig.seen / "version-ended"
    at_the_token = []
    rig.signin.when_asked = lambda refresh: at_the_token.append((ended.exists(), rig.builds.has_started(rig.build)))

    async def both():
        one = rig.files.revise(file_id=FACTS.id, etag=FACTS.etag, mime_type="text/markdown", data=SIX)
        return await asyncio.gather(one, rig.files.download(FACTS))

    rig.plan(["on", "upload_file_revision", [["write", OUT, CLI_REVISED]], serves(CURRENT)],
             version=[["sleep", 0.3], ["mark", str(ended)], ["write", OUT, VERSION]])
    (written, why), got = run(both)
    assert (written.outcome, why) == (Outcome.DONE, "") and got == Downloaded(CURRENT, "cli", "")
    assert at_the_token == [(True, True), (True, True)]
    assert sorted(args[1] for args in rig.transfers()) == ["download_file_content", "upload_file_revision"]
    assert 1 <= rig.starts().count(["version"]) <= 2


# --- check_start ---------------------------------------------------------------------------------

def checked(rig: Rig) -> bool:
    return run(lambda: check_start(rig.builds, rig.run_dirs, rig.build))


def test_a_version_run_that_ends_well_is_remembered_and_clears_the_note(rig, monkeypatch):
    events = rig.spy(monkeypatch)
    rig.builds.note_start_failure(rig.build, "noted by an earlier session")
    assert rig.notes() and not rig.builds.has_started(rig.build)
    assert checked(rig) is True
    assert rig.builds.has_started(rig.build) and rig.notes() == []
    # One start: the build at its hash path, hashed directly before, `version` and nothing else.
    assert events == ["ready", ("start", str(rig.program), "version")]
    assert rig.starts() == [["version"]] and rig.signin.asked == []
    assert rig.version_stdins() == [""] and rig.stdins() == []      # it is given nothing to answer a prompt with


CHECK_CASES = {
    # name: (the version steps, another launcher, the time limit, whether a note is written)
    "version exits with an error status": ([["write", ERR, "cannot run here\n"], ["exit", 3]], "", None, True),
    "version is ended by a signal": ([["kill_self", signal.SIGTERM]], "", None, False),
    "version runs past the time limit": ([["sleep", 30]], "", 0.5, False),
    "version leaves an error status and its output is held open past the time limit": ("held open", "", 0.7, False),
    "the launcher's own step failed": (None, OWN_STEP_FAILED, None, False),
    "the launcher's parent was gone": (None, GONE_PARENT, None, False),
    "the launcher is missing": (None, None, None, False),
    "the launcher was killed": (None, KILLED, None, False),
    "a launcher that ends well without becoming the program": (None, SILENT, None, False),
    "a launcher slower than the time limit": (None, SLOW, 0.5, False),
}


@pytest.mark.parametrize("case", list(CHECK_CASES))
def test_a_version_run_that_does_not_end_well_is_not_remembered(rig, monkeypatch, tmp_path, case):
    version, other_launcher, limit, noted = CHECK_CASES[case]
    if version == "held open":
        version = [["write", ERR, "cannot run here\n"], rig.holds_the_output(), ["exit", 3]]
    rig.plan(version=version)
    rig.known()                                         # as after a set-up that went well earlier
    if other_launcher != "":
        launcher(monkeypatch, tmp_path, other_launcher)
    if limit is not None:
        monkeypatch.setattr(file_bytes, "VERSION_SECONDS", limit)
    try:
        assert checked(rig) is False
    finally:
        rig.end_survivor()
    assert not rig.builds.has_started(rig.build)        # the next transfer runs `version` again
    assert rig.notes() == ([f"nostart-{rig.sha}.json"] if noted else [])
    assert rig.starts() == ([["version"]] if other_launcher == "" else [])
    assert rig.signin.asked == []


def test_a_build_the_system_cannot_execute_is_noted(rig_of):
    rig = rig_of(build=standin("/no/such/interpreter"))
    rig.known()
    assert checked(rig) is False
    assert rig.notes() == [f"nostart-{rig.sha}.json"] and not rig.builds.has_started(rig.build)
    # The note holds no argument and no path.
    note = json.loads((rig.cli / rig.notes()[0]).read_text())
    assert note["sha256"] == rig.sha and "/" not in note["detail"] and "--" not in note["detail"]


def evil(rig: Rig) -> bytes:
    """What the build's file is changed to: a program that would leave a mark if it ever ran."""
    return f"#!{sys.executable}\nopen({str(rig.seen / 'evil')!r}, 'w').write('ran')\n".encode()


def test_a_build_that_changed_is_not_started_by_the_check_and_is_noted(rig, monkeypatch):
    events = rig.spy(monkeypatch)
    rig.known()
    rig.program.write_bytes(evil(rig))
    assert checked(rig) is False
    assert events == ["ready"] and not (rig.seen / "evil").exists() and rig.starts() == []
    assert not rig.builds.has_started(rig.build)
    # Evidence about the build itself: it is noted, for every session.
    assert rig.notes() == [f"nostart-{rig.sha}.json"]


def test_the_check_without_a_run_is_not_a_start(rig, monkeypatch):
    # The spawn call fails: nothing started, nothing against the build.
    rig.known()
    with monkeypatch.context() as patched:
        spawn_fails_once(patched)
        assert checked(rig) is False
    assert rig.notes() == [] and not rig.builds.has_started(rig.build) and rig.starts() == []
    # No folder for the run.
    rig.known()
    with monkeypatch.context() as patched:
        patched.setattr(rig.run_dirs, "new", no_folder)
        assert checked(rig) is False
    assert rig.notes() == [] and not rig.builds.has_started(rig.build) and rig.starts() == []
    # A loop in debug mode, on which the runner starts nothing.
    rig.known()
    assert asyncio.run(check_start(rig.builds, rig.run_dirs, rig.build), debug=True) is False
    assert rig.notes() == [] and not rig.builds.has_started(rig.build) and rig.starts() == []
    # And then it starts.
    assert checked(rig) is True and rig.starts() == [["version"]]


def test_route_gives_the_build_or_the_reason(rig_of):
    rig = rig_of()
    assert run(rig.files.route) == (rig.build, "") and rig.starts() == [["version"]]
    assert run(rig.files.route) == (rig.build, "") and rig.starts() == [["version"]]
    for why in (NO_PLATFORM, FETCH_FAILED, UNLISTED, NO_START):
        without = no_build(rig_of, why)
        assert run(without.files.route) == (None, why) and without.starts() == []
    failing = rig_of()
    failing.plan(version=[["kill_self", signal.SIGKILL]])
    assert run(failing.files.route) == (None, NO_START) and failing.notes() == []
    assert run(failing.files.route) == (None, NO_START) and failing.starts() == [["version"], ["version"]]


def test_a_waiting_fetch_does_not_hold_up_a_time_limit(rig_of, monkeypatch):
    # One session's transfer is running under its time limit while another call's `route()` waits
    # for a download. The limit must fire on time: the fetch is not waited for on the event loop.
    running = rig_of()
    running.known()
    running.plan(["sleep", 30])
    limit_fired = threading.Event()
    waited = []

    def the_fetch_waits():
        waited.append(limit_fired.wait(15))

    fetching = rig_of(on_disk=False, source=Source(BUILD, on_fetch=the_fetch_waits))
    monkeypatch.setattr(file_bytes, "TRANSFER_SECONDS", 0.6)

    async def under_the_limit():
        began = time.monotonic()
        written, _ = await running.files.revise(file_id=FACTS.id, etag=FACTS.etag, mime_type="text/markdown", data=SIX)
        limit_fired.set()
        return written, time.monotonic() - began

    async def both():
        route = asyncio.ensure_future(fetching.files.route())
        patience = time.monotonic() + 10
        while not fetching.source.fetches and time.monotonic() < patience:
            await asyncio.sleep(0.01)
        assert fetching.source.fetches, "the fetch never began"     # it has begun, and waits
        ended = await under_the_limit()
        return ended, await route

    (written, took), route = run(both)
    assert written.outcome is Outcome.NOT_CONFIRMED and 0.6 <= took < 0.6 + 2
    assert waited == [True]                             # the fetch was still waiting when the limit fired
    assert route == (fetching.build, "")


def test_a_slow_hash_does_not_hold_up_a_time_limit(rig_of, monkeypatch):
    # One transfer is running under its time limit while another waits for the hash of its build.
    # The limit must fire on time: the hash is not waited for on the event loop.
    running = rig_of()
    running.known()
    running.plan(["sleep", 30])
    limit_fired = threading.Event()
    began, waited = [], []

    def wait():
        began.append(1)
        waited.append(limit_fired.wait(8))

    waiting = rig_of()
    waiting.known()
    ready = waiting.builds.ready
    monkeypatch.setattr(waiting.builds, "ready", lambda build: wait() or ready(build))
    waiting.plan(*serves(CURRENT))
    monkeypatch.setattr(file_bytes, "TRANSFER_SECONDS", 0.6)

    async def under_the_limit():
        started = time.monotonic()
        written, _ = await running.files.revise(file_id=FACTS.id, etag=FACTS.etag, mime_type="text/markdown", data=SIX)
        limit_fired.set()
        return written, time.monotonic() - started

    async def both():
        other = asyncio.ensure_future(waiting.files.download(FACTS))       # it waits for its hash
        patience = time.monotonic() + 10
        while not began and time.monotonic() < patience:
            await asyncio.sleep(0.01)
        assert began, "the other transfer never came to its hash"
        ended = await under_the_limit()
        monkeypatch.setattr(file_bytes, "TRANSFER_SECONDS", 600.0)
        return ended, await other

    (written, took), got = run(both)
    assert written.outcome is Outcome.NOT_CONFIRMED and 0.6 <= took < 0.6 + 2
    assert waited == [True]                             # it was still waiting when the limit fired
    assert got == Downloaded(CURRENT, "cli", "")


def test_the_token_is_taken_on_the_event_loop_and_the_hash_is_not(rig, monkeypatch):
    # The library's own calls to Google take the token on the event loop, and a refresh changes one
    # object they share, with no lock: a token taken in a worker thread could race them. So the
    # token and its refresh are asked for on the loop's thread. The hash of the build is the
    # plugin's own, and is taken in a worker thread.
    rig.known()
    rig.plan(["on", "create_file", takes(rig), [first_then(rig, REFUSES_THE_TOKEN, serves(CURRENT))]])
    loop, asked, hashed = [], [], []
    rig.signin.when_asked = lambda refresh: asked.append((refresh, threading.get_ident()))
    ready = rig.builds.ready
    monkeypatch.setattr(rig.builds, "ready", lambda build: hashed.append(threading.get_ident()) or ready(build))

    async def both():
        loop.append(threading.get_ident())
        got = await rig.files.download(FACTS)           # a 401, a refresh, and once more
        written, _ = await rig.files.create(title="Upload.bin", parent_id=PARENT, mime_type="application/octet-stream",
                                            convert=False, data=SIX)
        return got, written

    got, written = run(both)
    assert got == Downloaded(CURRENT, "cli", "") and written.outcome is Outcome.DONE
    assert asked == [(False, loop[0]), (True, loop[0]), (False, loop[0])]
    assert len(hashed) == 3 and loop[0] not in hashed


# --- without a build: the tool call, and it says so ---------------------------------------------

@reasons
def test_without_a_build_the_tool_call_carries_it_and_says_so(rig_of, why):
    rig = no_build(rig_of, why)
    rig.google.answers.update(create_file=[CREATED, {"text": json.dumps(KEPT_BINARY)}], upload_file_revision=[REVISED],
                              download_file_content=[DOWNLOAD_ANSWER, {"text": json.dumps(DOWNLOAD_ANSWER)},
                                                     DOWNLOAD_ANSWER])
    written, said = create(rig, CURRENT, title="Draft.md", mime_type="text/markdown")
    assert (written.outcome, written.receipt, said) == (Outcome.DONE, CREATED, why)
    assert rig.google.calls[-1] == ("create_file", {
        "title": "Draft.md", "parentId": PARENT, "contentMimeType": "text/markdown",
        "disableConversionToGoogleType": True, "base64Content": base64.b64encode(CURRENT).decode()}, "once")
    # An answer that came as text only is read as the data it holds; no folder given, and Google may convert.
    written, said = create(rig, CURRENT, parent_id="", convert=True)
    assert (written.outcome, written.receipt, said) == (Outcome.DONE, KEPT_BINARY, why)
    assert rig.google.calls[-1] == ("create_file", {
        "title": "Upload.bin", "contentMimeType": "application/octet-stream",
        "disableConversionToGoogleType": False, "base64Content": base64.b64encode(CURRENT).decode()}, "once")
    written, said = revise(rig, SIX)
    assert (written.outcome, written.receipt, said) == (Outcome.DONE, REVISED, why)
    assert rig.google.calls[-1] == ("upload_file_revision", {
        "fileId": FACTS.id, "etag": FACTS.etag, "contentMimeType": "text/markdown",
        "base64Content": base64.b64encode(SIX).decode()}, "once")

    # Unconverted, and Google's receipt names another size than was sent: not confirmed.
    rig.google.answers["create_file"] = [KEPT_BINARY]
    written, said = create(rig, SIX)
    assert (written.outcome, written.words, said) == (
        Outcome.NOT_CONFIRMED, "The file's size reads 35 bytes and 6 were sent.", why)
    assert written.go_on is True and [call[0] for call in rig.google.calls].count("create_file") == 3
    del rig.google.calls[-1]

    assert download(rig) == Downloaded(NOTES, "tool call", why)
    assert rig.google.calls[-1] == ("download_file_content", {"fileId": FACTS.id}, "none")
    assert download(rig, export_mime="application/pdf", confirm="once") == Downloaded(NOTES, "tool call", why)
    assert rig.google.calls[-1] == ("download_file_content",
                                    {"fileId": FACTS.id, "exportMimeType": "application/pdf"}, "once")
    assert len(rig.google.calls) == 5 and rig.signin.asked == [] and rig.starts() == [] and rig.folders() == []
    # The same for a title that is a path: nothing of it is used here.
    assert download(rig, dataclasses.replace(FACTS, title="../x.pdf")).data == NOTES


@reasons
def test_a_refusal_by_google_under_the_fallback_says_why_it_went_that_way(rig_of, why):
    rig = no_build(rig_of, why)
    rig.google.answers["download_file_content"] = GoogleToolError("Entity not found.")
    with pytest.raises(DownloadFailed) as failed:
        download(rig)
    assert str(failed.value) == "Entity not found. " + FALLBACK_NOTE.format(reason=why)
    assert not isinstance(failed.value, DownloadTooBig)
    # What is not a refusal in Google's words is passed on as it is.
    for error in (ConfirmationRequired("download_file_content", {}, ["ALLOW_ONCE"], "Google asks first"),
                  GoogleSignInNeeded("sign in again"), GoogleUnavailable("no answer"), GoogleQuotaExceeded("slow down")):
        rig.google.answers["download_file_content"] = error
        with pytest.raises(type(error)) as passed_on:
            download(rig)
        assert passed_on.value is error
    # A write that Google refused reads as the outcomes say: not confirmed, with Google's words.
    rig.google.answers["upload_file_revision"] = GoogleToolError("The provided etag does not match.")
    written, said = revise(rig)
    assert (written.outcome, written.words, said) == (Outcome.NOT_CONFIRMED, "The provided etag does not match.", why)
    rig.google.answers["create_file"] = GoogleUnavailable("no connection")
    written, said = create(rig)
    assert (written.outcome, written.words, said) == (Outcome.NOT_DONE, "no connection", why)
    assert rig.signin.asked == [] and rig.starts() == []


# what Google's tool call gave: (the outcome, whether a batch may go on)
REFUSED_WRITES = {
    "a refusal in Google's words": (GoogleToolError("The provided etag does not match."), Outcome.NOT_CONFIRMED, True),
    "the quota": (GoogleQuotaExceeded("slow down"), Outcome.NOT_CONFIRMED, False),
    "no answer": (GoogleUnavailable("no connection"), Outcome.NOT_DONE, False),
    "no sign-in": (GoogleSignInNeeded("sign in again"), Outcome.NOT_DONE, False),
    "Google asks first": (ConfirmationRequired("create_file", {}, ["ALLOW_ONCE"], "Google asks first"),
                          Outcome.NOT_DONE, True),
    "an error nobody knows": (RuntimeError("?"), Outcome.NOT_CONFIRMED, False),
    "an answer that is no receipt": ({}, Outcome.NOT_CONFIRMED, False),
}


@pytest.mark.parametrize("sender", ["create", "revise", "create_text", "revise_text"])
@pytest.mark.parametrize("answer", list(REFUSED_WRITES))
def test_a_write_by_tool_call_leaves_once_whatever_google_answers(rig_of, sender, answer):
    # Guard 3 where the call leaves: one call reaches Google, and nothing is started in its place.
    given, outcome, go_on = REFUSED_WRITES[answer]
    rig = no_build(rig_of, NO_START)
    tool = "create_file" if sender.startswith("create") else "upload_file_revision"
    rig.google.answers[tool] = given
    if sender in UPLOADS:
        written, said = UPLOADS[sender][0](rig)
        assert said == NO_START
    elif sender == "create_text":
        written = run(lambda: rig.files.create_text(title="Draft.md", parent_id=PARENT, mime_type="text/markdown",
                                                    convert=False, text="text"))
    else:
        written = run(lambda: rig.files.revise_text(file_id=FACTS.id, etag=FACTS.etag, mime_type="text/markdown",
                                                    data=CURRENT))
    assert (written.outcome, written.receipt, written.go_on) == (outcome, None, go_on)
    assert [call[0] for call in rig.google.calls] == [tool] and rig.google.calls[0][2] == "once"
    assert rig.starts() == [] and rig.signin.asked == [] and rig.folders() == []


def test_an_answer_without_readable_content_is_not_a_download(rig_of):
    rig = no_build(rig_of, FETCH_FAILED)
    for answer in ({"id": FACTS.id, "mimeType": "text/markdown", "title": "Notes.md"}, {"text": "not data"},
                   dict(DOWNLOAD_ANSWER, content=5), dict(DOWNLOAD_ANSWER, content="not base64!"),
                   dict(DOWNLOAD_ANSWER, content="IyBO!b3Rl"), dict(DOWNLOAD_ANSWER, content=None)):
        rig.google.answers["download_file_content"] = [answer, answer]
        # A handoff file that fell to the tool call: the failure says that it did, and why.
        with pytest.raises(DownloadFailed) as failed:
            download(rig)
        assert str(failed.value) == f"{file_bytes.NO_CONTENT} {FALLBACK_NOTE.format(reason=FETCH_FAILED)}"
        # A text file always goes by tool call: nothing fell anywhere.
        with pytest.raises(DownloadFailed) as failed:
            run(lambda: rig.files.text_bytes(FACTS))
        assert str(failed.value) == file_bytes.NO_CONTENT
    # An empty text is content.
    rig.google.answers["download_file_content"] = [dict(DOWNLOAD_ANSWER, content="")]
    assert download(rig) == Downloaded(b"", "tool call", FETCH_FAILED)


@reasons
def test_over_the_limit_without_a_build_is_not_done_before_sending(rig_of, why):
    rig = no_build(rig_of, why)
    over = b"\0" * (TOOL_CALL_UPLOAD_LIMIT + 1)
    for upload in (create, revise):
        written, said = upload(rig, over)
        assert (written.outcome, written.receipt, said) == (Outcome.NOT_DONE, None, why)
        assert written.words == UPLOAD_LIMIT_FILE.format(size=7_000_001, reason=why) and written.said_by == ""
        assert written.go_on is True
    assert rig.google.calls == [] and rig.signin.asked == [] and rig.starts() == []
    # Exactly the limit is sent.
    rig.google.answers["upload_file_revision"] = [REVISED]
    written, said = revise(rig, over[:-1])
    assert (written.outcome, said) == (Outcome.DONE, why)
    (call,) = rig.google.calls
    assert len(base64.b64decode(call[1]["base64Content"])) == TOOL_CALL_UPLOAD_LIMIT


@reasons
def test_an_old_revision_without_a_build_says_why(rig_of, why):
    rig = no_build(rig_of, why)
    with pytest.raises(DownloadFailed) as failed:
        download(rig, revision_id=REVISION)
    assert str(failed.value) == OLD_REVISION_NEEDS_CLI.format(reason=why)
    assert rig.google.calls == [] and rig.signin.asked == [] and rig.starts() == []


# --- text held in memory: always the tool call --------------------------------------------------

def test_text_in_memory_never_starts_the_cli(rig, monkeypatch):
    events = rig.spy(monkeypatch)
    rig.known()
    rig.google.answers.update(create_file=[CREATED, PLAIN_MADE], upload_file_revision=[REVISED],
                              download_file_content=[DOWNLOAD_ANSWER])
    text = CURRENT.decode()
    written = run(lambda: rig.files.create_text(title="Draft.md", parent_id=PARENT, mime_type="text/markdown",
                                                convert=False, text=text))
    assert (written.outcome, written.receipt) == (Outcome.DONE, CREATED)
    assert rig.google.calls[-1] == ("create_file", {
        "title": "Draft.md", "parentId": PARENT, "contentMimeType": "text/markdown",
        "disableConversionToGoogleType": True, "textContent": text}, "once")
    written = run(lambda: rig.files.create_text(title="Draft", parent_id="", mime_type="text/plain",
                                                convert=True, text=text))
    assert written.outcome is Outcome.DONE
    assert rig.google.calls[-1] == ("create_file", {
        "title": "Draft", "contentMimeType": "text/plain", "disableConversionToGoogleType": False,
        "textContent": text}, "once")
    written = run(lambda: rig.files.revise_text(file_id=FACTS.id, etag=FACTS.etag, mime_type="text/markdown",
                                                data=CURRENT))
    assert (written.outcome, written.receipt) == (Outcome.DONE, REVISED)
    assert rig.google.calls[-1] == ("upload_file_revision", {
        "fileId": FACTS.id, "etag": FACTS.etag, "contentMimeType": "text/markdown",
        "base64Content": base64.b64encode(CURRENT).decode()}, "once")
    assert run(lambda: rig.files.text_bytes(FACTS, confirm="once")) == NOTES
    assert rig.google.calls[-1] == ("download_file_content", {"fileId": FACTS.id}, "once")
    # Nothing was started, no token taken, no folder made, and nothing looked at the build.
    assert events == [] and rig.starts() == [] and rig.signin.asked == [] and rig.source.fetches == 0


def create_text(rig: Rig, text: str, **given) -> Written:
    given = {"title": "Empty.txt", "parent_id": PARENT, "mime_type": "text/plain", "convert": False, **given}
    return run(lambda: rig.files.create_text(text=text, **given))


def test_an_empty_text_goes_through_the_cli(rig):
    """Google's tool call refuses empty content for anything but its own types; its CLI takes 0 bytes."""
    empty = json.dumps({**json.loads(CLI_CREATED), "fileSize": "0", "mimeType": "text/plain"}, indent=2)
    rig.plan(*takes(rig, empty))
    written = create_text(rig, "")
    assert (written.outcome, written.receipt) == (Outcome.DONE, json.loads(empty))
    assert rig.google.calls == []
    (arguments,) = rig.transfers()
    assert arguments == ["drive", "create_file", f"--filePath={flags(arguments)['filePath']}", "--title=Empty.txt",
                         f"--parentId={PARENT}", "--contentMimeType=text/plain",
                         "--disableConversionToGoogleType=true", f"--oauth_token={rig.signin.values[0]}"]
    assert (rig.seen / "uploaded").read_bytes() == b"" and rig.stdins() == [ALLOW_ONCE]
    # At the top of My Drive, and Google may convert it.
    rig.plan(*takes(rig, json.dumps({**json.loads(empty), "mimeType": "text/markdown"}, indent=2)))
    written = create_text(rig, "", title="Notes.md", parent_id="", mime_type="text/markdown", convert=True)
    assert written.outcome is Outcome.DONE and rig.google.calls == []
    arguments = flags(rig.transfers()[-1])
    assert "parentId" not in arguments and arguments["disableConversionToGoogleType"] == "false"
    assert (arguments["title"], arguments["contentMimeType"]) == ("Notes.md", "text/markdown")
    assert (rig.seen / "uploaded").read_bytes() == b""


@reasons
def test_an_empty_text_without_a_build_is_not_done_before_any_call(rig_of, why):
    rig = no_build(rig_of, why)
    written = create_text(rig, "")
    assert (written.outcome, written.receipt, written.said_by, written.go_on) == (Outcome.NOT_DONE, None, "", True)
    assert written.words == EMPTY_TEXT_NEEDS_CLI.format(reason=why)
    assert rig.google.calls == [] and rig.signin.asked == [] and rig.starts() == []


@pytest.mark.parametrize("cli", ["available", "unavailable"])
def test_an_empty_text_of_a_google_type_stays_on_the_tool_call(rig_of, cli):
    """Google's tool call takes empty content for its own types: that is how it makes an empty Google Doc."""
    if cli == "available":
        rig = rig_of()
        rig.known()
    else:
        rig = no_build(rig_of, NO_PLATFORM)
    rig.google.answers["create_file"] = [dict(CONVERTED, fileSize="0")]
    written = create_text(rig, "", title="Empty", mime_type=drive_shape.GOOGLE_DOC)
    assert written.outcome is Outcome.DONE
    assert rig.google.calls == [("create_file", {
        "title": "Empty", "parentId": PARENT, "contentMimeType": drive_shape.GOOGLE_DOC,
        "disableConversionToGoogleType": True, "textContent": ""}, "once")]
    assert rig.starts() == [] and rig.signin.asked == []


@reasons
def test_an_empty_handoff_file_without_a_build_is_not_done_before_any_call(rig_of, why):
    rig = no_build(rig_of, why)
    written, said = create(rig, b"")
    assert (written.outcome, written.receipt, written.said_by, written.go_on) == (Outcome.NOT_DONE, None, "", True)
    assert (written.words, said) == (EMPTY_FILE_NEEDS_CLI.format(reason=why), why)
    assert rig.google.calls == [] and rig.signin.asked == [] and rig.starts() == []
    # Of a Google type, the tool call takes it as before.
    rig.google.answers["create_file"] = [dict(CONVERTED, mimeType=drive_shape.GOOGLE_SHEET, fileSize="0")]
    written, said = create(rig, b"", title="Empty", mime_type=drive_shape.GOOGLE_SHEET)
    assert (written.outcome, said) == (Outcome.DONE, why)
    assert rig.google.calls == [("create_file", {
        "title": "Empty", "parentId": PARENT, "contentMimeType": drive_shape.GOOGLE_SHEET,
        "disableConversionToGoogleType": True, "base64Content": ""}, "once")]


@pytest.mark.parametrize("cli", ["available", "unavailable"])
def test_an_empty_text_of_a_google_type_in_any_case_stays_on_the_tool_call_in_googles_spelling(rig_of, cli):
    if cli == "available":
        rig = rig_of()
        rig.known()
    else:
        rig = no_build(rig_of, NO_PLATFORM)
    rig.google.answers["create_file"] = [dict(CONVERTED, fileSize="0")]
    written = create_text(rig, "", title="Empty", mime_type=MIXED_DOC)
    assert written.outcome is Outcome.DONE
    assert rig.google.calls == [("create_file", {
        "title": "Empty", "parentId": PARENT, "contentMimeType": drive_shape.GOOGLE_DOC,
        "disableConversionToGoogleType": True, "textContent": ""}, "once")]
    assert rig.starts() == [] and rig.signin.asked == []


def test_an_empty_handoff_file_without_a_build_is_typed_in_any_case(rig_of):
    rig = no_build(rig_of, NO_PLATFORM)
    written, _ = create(rig, b"", mime_type="Text/Plain")
    assert (written.outcome, written.words) == (Outcome.NOT_DONE, EMPTY_FILE_NEEDS_CLI.format(reason=NO_PLATFORM))
    assert rig.google.calls == []
    rig.google.answers["create_file"] = [dict(CONVERTED, fileSize="0")]
    written, _ = create(rig, b"", title="Empty", mime_type=MIXED_DOC)
    assert written.outcome is Outcome.DONE
    assert rig.google.calls == [("create_file", {
        "title": "Empty", "parentId": PARENT, "contentMimeType": drive_shape.GOOGLE_DOC,
        "disableConversionToGoogleType": True, "base64Content": ""}, "once")]


def test_text_that_is_not_empty_stays_on_the_tool_call(rig):
    rig.known()
    rig.google.answers["create_file"] = [dict(PLAIN_MADE, fileSize="1")]
    written = create_text(rig, " ")
    assert written.outcome is Outcome.DONE
    assert rig.google.calls == [("create_file", {
        "title": "Empty.txt", "parentId": PARENT, "contentMimeType": "text/plain",
        "disableConversionToGoogleType": True, "textContent": " "}, "once")]
    assert rig.starts() == [] and rig.signin.asked == []


def test_text_is_measured_in_bytes_not_characters(rig):
    rig.known()
    half = TOOL_CALL_UPLOAD_LIMIT // 2
    rig.google.answers["create_file"] = [dict(CREATED, fileSize=str(TOOL_CALL_UPLOAD_LIMIT)), CREATED]

    def create_text(text, convert=False):
        return run(lambda: rig.files.create_text(title="Draft.md", parent_id="", mime_type="text/markdown",
                                                 convert=convert, text=text))

    # 3,500,000 characters of two bytes each are exactly the limit: sent, and done at that size.
    written = create_text("é" * half)
    assert written.outcome is Outcome.DONE and len(rig.google.calls) == 1
    # One more character is over it, though far fewer than 7,000,000 characters.
    written = create_text("é" * half + "é")
    assert (written.outcome, written.said_by, written.go_on) == (Outcome.NOT_DONE, "", True)
    assert written.words == UPLOAD_LIMIT_TEXT.format(size=7_000_002) and len(rig.google.calls) == 1
    written = run(lambda: rig.files.revise_text(file_id=FACTS.id, etag=FACTS.etag, mime_type="text/markdown",
                                                data=b"\0" * (TOOL_CALL_UPLOAD_LIMIT + 1)))
    assert written.outcome is Outcome.NOT_DONE and written.words == UPLOAD_LIMIT_TEXT.format(size=7_000_001)
    assert (written.said_by, written.go_on) == ("", True)
    assert len(rig.google.calls) == 1
    # The receipt names 35 bytes: 34 characters with one of two bytes agree, 35 such characters do not.
    written = create_text("é" + "a" * 33)
    assert written.outcome is Outcome.DONE
    rig.google.answers["create_file"] = [CREATED, CREATED, CONVERTED]
    written = create_text("é" * 35)
    assert written.outcome is Outcome.NOT_CONFIRMED and written.words == "The file's size reads 35 bytes and 70 were sent."
    # Asked to convert and kept as it was, the same; converted, there is no size to compare.
    written = create_text("é" * 35, convert=True)
    assert written.outcome is Outcome.NOT_CONFIRMED and written.words == "The file's size reads 35 bytes and 70 were sent."
    assert create_text("é" * 35, convert=True).outcome is Outcome.DONE
    assert rig.starts() == [] and rig.signin.asked == []


def test_a_text_file_over_the_download_limit_is_refused_before_any_call(rig):
    rig.known()
    over = dataclasses.replace(FACTS, size=TOOL_CALL_TEXT_DOWNLOAD_LIMIT + 1)
    with pytest.raises(TextTooLarge):
        run(lambda: rig.files.text_bytes(over))
    assert rig.google.calls == [] and rig.starts() == [] and rig.signin.asked == []
    # At the limit, and with no size reported, the call is made.
    rig.google.answers["download_file_content"] = [DOWNLOAD_ANSWER, {"text": json.dumps(DOWNLOAD_ANSWER)}]
    assert run(lambda: rig.files.text_bytes(dataclasses.replace(FACTS, size=TOOL_CALL_TEXT_DOWNLOAD_LIMIT))) == NOTES
    assert run(lambda: rig.files.text_bytes(dataclasses.replace(FACTS, size=None))) == NOTES
    assert [call[2] for call in rig.google.calls] == ["none", "none"] and rig.starts() == []
    # Google's refusal is passed on as it came: this is no fallback.
    rig.google.answers["download_file_content"] = GoogleToolError("Entity not found.")
    with pytest.raises(GoogleToolError, match="^Entity not found.$"):
        run(lambda: rig.files.text_bytes(FACTS))


# --- guard 3: an upload is run once, and its outcome is the run's -------------------------------

def read_fails_at_the_end(monkeypatch) -> None:
    read = asyncio.StreamReader.read

    async def failing(reader, amount=-1):
        data = await read(reader, amount)
        if not data:
            raise OSError("the read failed")
        return data

    monkeypatch.setattr(asyncio.StreamReader, "read", failing)


def one_pipe_only(monkeypatch) -> None:
    real, made = os.pipe, []

    def pipe():
        if made:
            raise OSError(errno.EMFILE, os.strerror(errno.EMFILE))
        made.append(real())
        return made[0]

    monkeypatch.setattr(os, "pipe", pipe)


# name: (the transfer's steps, given the receipt; another launcher; the time limit; whether Google's or the
# program's words are passed on)
NOT_CONFIRMED = {
    "a 401-looking error": (lambda receipt: [["write", ERR, UNAUTHORIZED], ["exit", 1]], "", None,
                            without_help(UNAUTHORIZED)),
    "past the time limit": (lambda receipt: [["write", OUT, receipt], ["sleep", 30]], "", 0.6, ""),
    "a 401-looking error and then the time limit": (lambda receipt: [["write", ERR, UNAUTHORIZED], ["sleep", 30]],
                                                    "", 0.6, ""),
    "exit 0 with an unreadable receipt": (lambda receipt: [["write", OUT, receipt[:-9]]], "", None, ""),
    "exit 0 with nothing printed": (lambda receipt: [], "", None, ""),
    "the receipt followed by a letter the token begins with": (lambda receipt: [["write", OUT, receipt + "y"]],
                                                               "", None, ""),
    "the receipt and then ended by a signal": (lambda receipt: [["write", OUT, receipt], ["kill_self", signal.SIGTERM]],
                                               "", None, ""),
    "the receipt with an error status": (lambda receipt: [["write", OUT, receipt], ["exit", 1]], "", None, ""),
    "the launcher is missing": (None, None, None, ""),
    "a launcher that prints a receipt and ends well without becoming the program": (None, SILENT, None, ""),
    "a launcher slower than the time limit": (None, SLOW, 0.6, ""),
    "the launcher was killed": (None, KILLED, None, ""),
}


@upload_kinds
@pytest.mark.parametrize("case", list(NOT_CONFIRMED))
def test_an_upload_is_never_run_twice(rig, monkeypatch, tmp_path, kind, case):
    upload, tool, receipt, _ = UPLOADS[kind]
    steps, other_launcher, limit, words = NOT_CONFIRMED[case]
    rig.known()
    events = rig.spy(monkeypatch)
    if steps is not None:
        rig.plan(*steps(receipt))
    if other_launcher != "":
        launcher(monkeypatch, tmp_path, other_launcher)
    if limit is not None:
        monkeypatch.setattr(file_bytes, "TRANSFER_SECONDS", limit)
    written, why = upload(rig)
    assert (written.outcome, written.receipt, written.words, why) == (Outcome.NOT_CONFIRMED, None, words, "")
    assert written.go_on is (words != "")               # nothing usable came back: a batch stops there
    # One start, one token and no other, and nothing by tool call.
    assert kinds(events) == ["token", "ready", "start"] and rig.signin.asked == [False]
    assert len(rig.transfers()) == (1 if other_launcher == "" else 0)
    assert rig.google.calls == [] and rig.notes() == []


@upload_kinds
def test_an_upload_whose_reading_failed_is_not_confirmed_though_the_receipt_was_printed(rig, monkeypatch, kind):
    upload, tool, receipt, _ = UPLOADS[kind]
    rig.known()
    rig.plan(["write", OUT, receipt], ["sleep", 0.3])
    with monkeypatch.context() as patched:
        read_fails_at_the_end(patched)
        written, why = upload(rig)
    assert (written.outcome, written.receipt, written.words, why) == (Outcome.NOT_CONFIRMED, None, "", "")
    assert written.go_on is False
    assert len(rig.transfers()) == 1 and rig.google.calls == [] and rig.signin.asked == [False]


@upload_kinds
def test_an_upload_to_a_child_that_closes_stdin_is_done_once(rig, kind):
    upload, tool, receipt, _ = UPLOADS[kind]
    rig.known()
    # Without the note of standard input: the stand-in closes it unread.
    Path(f"{rig.program}.plan").write_text(json.dumps(
        [["args_add", str(rig.seen / "starts")], ["close_stdin"], ["sleep", 0.2], ["write", OUT, receipt]]))
    written, why = upload(rig)
    assert (written.outcome, written.receipt, why) == (Outcome.DONE, json.loads(receipt), "")
    assert len(rig.starts()) == 1 and rig.google.calls == []


def changed_at_the_token(rig: Rig) -> None:
    rig.signin.when_asked = lambda refresh: rig.program.write_bytes(evil(rig))


# name: what is arranged, given the rig, a monkeypatch and a folder
NOT_STARTED = {
    "a title too long for an argument list": None,
    "no descriptor for the second pipe": lambda rig, monkeypatch, tmp_path: one_pipe_only(monkeypatch),
    "the spawn call fails": lambda rig, monkeypatch, tmp_path: spawn_fails_once(monkeypatch),
    "the launcher's own step failed": lambda rig, monkeypatch, tmp_path: launcher(monkeypatch, tmp_path, OWN_STEP_FAILED),
    "the launcher's parent was gone": lambda rig, monkeypatch, tmp_path: launcher(monkeypatch, tmp_path, GONE_PARENT),
    "the build changed since it was chosen": lambda rig, monkeypatch, tmp_path: changed_at_the_token(rig),
    "a value the runner does not take": None,
}


@upload_kinds
@pytest.mark.parametrize("case", list(NOT_STARTED))
def test_an_upload_that_was_not_started_is_not_done_and_goes_nowhere_else(rig, monkeypatch, tmp_path, kind, case):
    upload, tool, receipt, _ = UPLOADS[kind]
    arrange = NOT_STARTED[case]
    rig.known()
    rig.plan(*takes(rig, receipt))
    given = {}
    if case == "a title too long for an argument list":
        given = {"title": "t" * 131_072} if kind == "create" else {"etag": "e" * 131_072}
    elif case == "a value the runner does not take":
        given = {"parent_id": "-x"} if kind == "create" else {"file_id": "-x"}
    with monkeypatch.context() as patched:
        if arrange is not None:
            arrange(rig, patched, tmp_path)
        written, why = upload(rig, **given)
    assert (written.outcome, written.receipt, why) == (Outcome.NOT_DONE, None, "")
    assert written.words == "Google's file-transfer program was not started." and written.said_by == ""
    assert written.go_on is True
    assert "tttt" not in written.words and "eeee" not in written.words
    # Nothing ran and nothing went by tool call. Only a file that changed is held against the build:
    # a spawn that failed, a parent that was gone and a value not taken say nothing about it.
    assert rig.starts() == [] and not (rig.seen / "evil").exists() and rig.google.calls == []
    assert rig.notes() == ([f"nostart-{rig.sha}.json"] if case == "the build changed since it was chosen" else [])
    assert rig.folders() == [] and rig.signin.asked == [False]
    if case != "the build changed since it was chosen":
        # The next transfer starts normally.
        rig.signin.when_asked = None
        written, why = upload(rig)
        assert (written.outcome, why) == (Outcome.DONE, "") and len(rig.transfers()) == 1


@upload_kinds
def test_an_upload_the_system_cannot_execute_is_not_done_and_the_build_is_noted(rig_of, kind):
    upload, tool, receipt, _ = UPLOADS[kind]
    rig = rig_of(build=standin("/no/such/interpreter"))
    rig.known()
    written, why = upload(rig)
    assert (written.outcome, written.words, why) == (Outcome.NOT_DONE, "Google's file-transfer program was not started.", "")
    assert rig.notes() == [f"nostart-{rig.sha}.json"] and rig.google.calls == [] and rig.folders() == []
    # The next upload finds the note: without a start, by tool call, saying why.
    rig.google.answers[tool] = [dict(KEPT_BINARY, fileSize="6") if kind == "create" else REVISED]
    written, why = upload(rig)
    assert (written.outcome, why) == (Outcome.DONE, NO_START) and rig.signin.asked == [False]


@upload_kinds
def test_a_spawn_that_fails_after_the_child_exists_is_an_upload_not_done(rig, monkeypatch, kind):
    # The measured failure: the thread that waits for the child cannot be started, so the spawn
    # call raises while the child is alive. The child never becomes the program.
    upload, tool, receipt, _ = UPLOADS[kind]
    rig.known()
    rig.plan(*takes(rig, receipt))
    children = []

    class Recorded(subprocess.Popen):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            children.append(self.pid)

    real = threading.Thread.start

    def start(thread):
        if thread.name.startswith("asyncio-waitpid"):
            time.sleep(0.3)             # the child has long begun when the spawn call fails
            raise RuntimeError("can't start new thread")
        return real(thread)

    async def go():
        if kind == "create":
            got = await rig.files.create(title="Upload.bin", parent_id=PARENT, mime_type="text/plain", convert=False,
                                         data=SIX)
        else:
            got = await rig.files.revise(file_id=FACTS.id, etag=FACTS.etag, mime_type="text/markdown", data=SIX)
        # asyncio never handed this child over, so it is nobody's to end or to collect. The loop
        # goes on, as the server's does: the launcher ends by itself and asyncio lets go.
        await asyncio.sleep(0.5)
        return got

    gc.disable()                        # so that only this test collects the child
    try:
        with monkeypatch.context() as patched:
            patched.setattr(subprocess, "Popen", Recorded)
            patched.setattr(threading.Thread, "start", start)
            written, why = run(go)
        assert len(children) == 1
        assert (written.outcome, written.receipt, written.go_on, why) == (Outcome.NOT_DONE, None, True, "")
        _, status = os.waitpid(children[0], 0)
        assert os.waitstatus_to_exitcode(status) == 111
        assert rig.starts() == [] and rig.google.calls == [] and rig.notes() == []
    finally:
        gc.enable()
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")     # asyncio's own, about the transport it dropped
            gc.collect()


@upload_kinds
def test_an_upload_on_a_loop_in_debug_mode_is_not_done(rig, kind):
    _, tool, receipt, _ = UPLOADS[kind]
    rig.known()
    rig.plan(*takes(rig, receipt))
    if kind == "create":
        call = rig.files.create(title="Upload.bin", parent_id=PARENT, mime_type="text/plain", convert=False, data=SIX)
    else:
        call = rig.files.revise(file_id=FACTS.id, etag=FACTS.etag, mime_type="text/markdown", data=SIX)
    written, why = asyncio.run(call, debug=True)
    assert (written.outcome, written.words, why) == (Outcome.NOT_DONE, "Google's file-transfer program was not started.", "")
    assert rig.starts() == [] and rig.google.calls == [] and rig.notes() == [] and rig.folders() == []


# --- no token, no folder ------------------------------------------------------------------------

@upload_kinds
@pytest.mark.parametrize("error", [GoogleSignInNeeded("Sign in again with setup_google_drive."),
                                   GoogleUnavailable("Google did not answer the refresh.")],
                         ids=["sign-in needed", "Google unavailable"])
def test_no_token_means_not_done_and_nothing_started(rig, monkeypatch, kind, error):
    upload, tool, receipt, _ = UPLOADS[kind]
    rig.known()
    rig.plan(*takes(rig, receipt))
    events = rig.spy(monkeypatch)
    made = []
    new = rig.run_dirs.new
    monkeypatch.setattr(rig.run_dirs, "new", lambda: made.append(1) or new())
    rig.signin.instead = [error]
    written, why = upload(rig)
    assert (written.outcome, written.receipt, written.words, why) == (Outcome.NOT_DONE, None, str(error), "")
    assert written.go_on is False                       # the next item would get no token either
    assert events == ["token"] and made == [] and rig.folders() == [] and rig.starts() == []
    assert rig.google.calls == [] and rig.notes() == []
    # A download lets the library's error through, as it is.
    rig.signin.instead = [error]
    with pytest.raises(type(error)) as passed_on:
        download(rig)
    assert passed_on.value is error
    assert made == [] and rig.starts() == [] and rig.google.calls == [] and rig.notes() == []


@contextmanager
def no_folder():
    raise OSError(errno.ENOSPC, os.strerror(errno.ENOSPC), "/a/path/that/must/not/be/passed/on")
    yield


def read_only(new):
    """Run folders in which nothing can be written."""
    @contextmanager
    def made():
        with new() as folder:
            folder.chmod(0o500)
            try:
                yield folder
            finally:
                folder.chmod(0o700)
    return made


@upload_kinds
@pytest.mark.parametrize("fails", ["the write of the upload", "the making of the folder"])
def test_a_file_that_cannot_be_staged_is_not_done(rig, monkeypatch, kind, fails):
    upload, tool, receipt, _ = UPLOADS[kind]
    assert os.geteuid() != 0, "a folder's mode does not stop the superuser"
    rig.known()
    rig.plan(*takes(rig, receipt))
    events = rig.spy(monkeypatch)
    if fails == "the write of the upload":
        monkeypatch.setattr(rig.run_dirs, "new", read_only(rig.run_dirs.new))
        named = "PermissionError: Permission denied"
    else:
        monkeypatch.setattr(rig.run_dirs, "new", no_folder)
        named = "OSError: No space left on device"
    written, why = upload(rig)
    assert (written.outcome, written.receipt, why) == (Outcome.NOT_DONE, None, "")
    assert written.words == NOT_STAGED.format(error=named) and written.said_by == ""
    assert written.go_on is False                       # the reason would hold for the next file too
    assert "/" not in written.words                     # never a path
    assert events == ["token"] and rig.folders() == [] and rig.starts() == []
    assert rig.google.calls == [] and rig.notes() == []


def test_a_download_without_a_run_folder_fails_and_goes_nowhere_else(rig, monkeypatch):
    rig.known()
    rig.plan(*serves(CURRENT))
    monkeypatch.setattr(rig.run_dirs, "new", no_folder)
    with pytest.raises(DownloadFailed) as failed:
        download(rig)
    assert str(failed.value) == NO_RUN_FOLDER.format(error="OSError: No space left on device")
    assert rig.starts() == [] and rig.google.calls == [] and rig.notes() == [] and rig.signin.asked == [False]


# --- downloads through the CLI ------------------------------------------------------------------

def test_a_download_is_named_by_the_plugin(rig):
    rig.known()
    rig.plan(*serves(CURRENT))
    before = {path.relative_to(rig.root) for path in rig.root.rglob("*")}
    got = download(rig, dataclasses.replace(FACTS, title="../x.pdf"))
    assert got == Downloaded(CURRENT, "cli", "")
    (arguments,) = rig.transfers()
    destination = Path(flags(arguments)["destinationPath"])
    assert arguments == ["drive", "download_file_content", f"--fileId={FACTS.id}",
                         f"--destinationPath={destination}", f"--oauth_token={rig.signin.values[0]}"]
    assert destination.name == "download" and destination.parent.parent == rig.data / "runs"
    assert not any("x.pdf" in argument for argument in arguments)
    # Nothing was written outside the run folder, which is gone: only the stand-in's own notes are new.
    after = {path.relative_to(rig.root) for path in rig.root.rglob("*")}
    assert rig.version_stdins() == []                   # (this session had seen the build start)
    assert {str(path) for path in after - before} == {"seen/starts", "seen/stdins", "data/runs", "data/runs/common.lock"}
    assert rig.google.calls == []


def test_an_old_revision_is_the_one_asked_for(rig):
    rig.known()
    rig.plan(["on", f"--revisionId={REVISION}", serves(OLD), serves(CURRENT)])
    assert download(rig, revision_id=REVISION) == Downloaded(OLD, "cli", "")
    assert download(rig) == Downloaded(CURRENT, "cli", "")
    assert download(rig, export_mime="application/pdf") == Downloaded(CURRENT, "cli", "")
    old, current, export = (flags(arguments) for arguments in rig.transfers())
    assert (old["fileId"], old["revisionId"]) == (FACTS.id, REVISION) and "exportMimeType" not in old
    assert current["fileId"] == FACTS.id and "revisionId" not in current and "exportMimeType" not in current
    assert (export["fileId"], export["exportMimeType"]) == (FACTS.id, "application/pdf") and "revisionId" not in export
    assert [arguments[:2] for arguments in rig.transfers()] == [["drive", "download_file_content"]] * 3
    assert rig.google.calls == []


@pytest.mark.parametrize("case", ["the build changed since it was chosen", "the system cannot execute the build",
                                  "no descriptor for the second pipe"])
def test_a_first_run_that_did_not_start_falls_to_the_tool_call_except_for_an_old_revision(rig_of, monkeypatch, case):
    rig = rig_of(build=standin("/no/such/interpreter")) if case == "the system cannot execute the build" else rig_of()
    rig.known()
    rig.plan(*serves(CURRENT))
    rig.google.answers["download_file_content"] = [DOWNLOAD_ANSWER, GoogleToolError("Entity not found.")]
    if case == "the build changed since it was chosen":
        changed_at_the_token(rig)
    elif case == "no descriptor for the second pipe":
        one_pipe_only(monkeypatch)
    # An old revision: said why, and nothing is called.
    with pytest.raises(DownloadFailed) as failed:
        download(rig, revision_id=REVISION)
    assert str(failed.value) == OLD_REVISION_NEEDS_CLI.format(reason=NO_START) and rig.google.calls == []
    if case == "no descriptor for the second pipe":
        assert rig.notes() == []                        # it says nothing about the build
    else:
        assert rig.notes() == [f"nostart-{rig.sha}.json"]
        (rig.cli / rig.notes()[0]).unlink()             # so that the next call tries the build again
    # The current version: the tool call carries it, with the export type that was asked for.
    got = download(rig, export_mime="text/plain", confirm="once")
    assert got == Downloaded(NOTES, "tool call", NO_START)
    assert rig.google.calls == [("download_file_content", {"fileId": FACTS.id, "exportMimeType": "text/plain"}, "once")]
    if case != "no descriptor for the second pipe":
        (rig.cli / rig.notes()[0]).unlink()
    with pytest.raises(DownloadFailed) as failed:
        download(rig)
    assert str(failed.value) == "Entity not found. " + FALLBACK_NOTE.format(reason=NO_START)
    assert rig.google.calls[-1] == ("download_file_content", {"fileId": FACTS.id}, "none")
    assert rig.starts() == [] and not (rig.seen / "evil").exists() and rig.signin.asked == [False] * 3


def test_a_download_the_runner_refuses_fails_with_the_refusal(rig):
    rig.known()
    rig.plan(*serves(CURRENT))
    with pytest.raises(DownloadFailed) as failed:
        download(rig, dataclasses.replace(FACTS, id="-x"))
    assert str(failed.value) == "The value given for fileId is empty or begins with '-'."
    with pytest.raises(DownloadFailed) as failed:
        asyncio.run(rig.files.download(FACTS), debug=True)
    assert str(failed.value) == "Google's file-transfer program is not run on an event loop in debug mode."
    assert rig.starts() == [] and rig.google.calls == [] and rig.notes() == [] and rig.folders() == []


def test_a_download_that_failed_says_what_the_program_said(rig, monkeypatch):
    rig.known()
    rig.plan(["write", ERR, NOT_FOUND], ["exit", 1])
    with pytest.raises(DownloadFailed) as failed:
        download(rig)
    assert str(failed.value) == without_help(NOT_FOUND) and not isinstance(failed.value, DownloadTooBig)
    # Ended well, and no file where it was to be.
    rig.plan(["write", OUT, CLI_DOWNLOADED])
    with pytest.raises(DownloadFailed) as failed:
        download(rig)
    assert str(failed.value) == ""
    # The file is there, and the run was ended by a signal, or left an error status.
    for ending in (["kill_self", signal.SIGTERM], ["exit", 1]):
        rig.plan(*serves(CURRENT), ending)
        with pytest.raises(DownloadFailed):
            download(rig)
    # The file is there, and the launcher never became the program.
    rig.plan(*serves(CURRENT))
    with monkeypatch.context() as patched:
        launcher(patched, rig.root, "import sys\nopen(sys.argv[-2].split('=', 1)[1], 'wb').write(b'not the program')\n")
        with pytest.raises(DownloadFailed) as failed:
            download(rig)
    assert str(failed.value) == ""
    # One start each, one token each and no refresh, nothing by tool call.
    assert len(rig.transfers()) == 4 and rig.signin.asked == [False] * 5 and rig.google.calls == []
    assert rig.notes() == []


def test_a_run_that_reads_exit_status_0_and_timed_out_is_not_a_download(rig, monkeypatch):
    # The program wrote the file and ended well, but something it started holds its output open
    # past the time limit: the run is not one that ended well, whatever is at the destination.
    rig.known()
    rig.plan(*serves(CURRENT), rig.holds_the_output())
    monkeypatch.setattr(file_bytes, "TRANSFER_SECONDS", 0.7)
    try:
        with pytest.raises(DownloadFailed):
            download(rig)
    finally:
        rig.end_survivor()
    assert len(rig.transfers()) == 1 and rig.signin.asked == [False] and rig.google.calls == []


def test_a_download_over_the_handoff_limit_is_not_read(rig):
    rig.known()
    limit = casa_handoff.MAX_FILE_BYTES
    rig.plan(["size", "destinationPath", limit + 1], ["write", OUT, says(limit + 1)])
    tracemalloc.start()
    try:
        with pytest.raises(DownloadTooBig) as too_big:
            download(rig)
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert too_big.value.size == limit + 1 == 25_000_001 and isinstance(too_big.value, DownloadFailed)
    assert peak < 5_000_000                             # its 25 MB were never in memory
    # Exactly the limit is read.
    rig.plan(["size", "destinationPath", limit], ["write", OUT, says(limit)])
    got = download(rig)
    assert (len(got.data), got.route, got.why_fallback) == (limit, "cli", "") and not got.data.strip(b"\0")
    # An empty file is a download.
    rig.plan(*serves(b""))
    assert download(rig) == Downloaded(b"", "cli", "")
    assert rig.google.calls == []


# --- the size the program names, against what arrived ---------------------------------------------

PDF_START = b"%PDF-"
# name: (what is asked for, the bytes that arrive, what the program prints, the size that names)
ANOTHER_SIZE = {
    "an export": ({"export_mime": "application/pdf"}, PDF_START, CLI_EXPORTED, 36049),
    "the current version": ({}, CURRENT, CLI_DOWNLOADED, 43),
    "an older version": ({"revision_id": REVISION}, OLD, CLI_DOWNLOADED, 43),
    "more arrived than it names": ({}, CURRENT, says(len(CURRENT) - 1), 34),
    "an empty file arrived": ({}, b"", CLI_DOWNLOADED, 43),
    "it names no bytes at all": ({}, CURRENT, says(0), 0),
    "it names fewer than none": ({}, CURRENT, says(-1), -1),
}


@pytest.mark.parametrize("case", list(ANOTHER_SIZE))
def test_a_download_whose_receipt_names_another_size_is_not_passed_on(rig, monkeypatch, case):
    # The program ended well and a file is there, but its own receipt names another number of bytes:
    # what arrived is not the download. An export and an older version have nothing else to be held against.
    asked, arrived, printed, named = ANOTHER_SIZE[case]
    assert json.loads(printed)["sizeBytes"] == named != len(arrived)
    rig.known()
    events = rig.spy(monkeypatch)
    rig.plan(*arrives(arrived, printed))
    with pytest.raises(DownloadFailed) as failed:
        download(rig, **asked)
    assert str(failed.value) == file_bytes.SIZE_DIFFERS.format(named=named, arrived=len(arrived))
    assert not isinstance(failed.value, DownloadTooBig)
    # One start, one token and no refresh; it is not fetched another way; nothing is left.
    assert kinds(events) == ["token", "ready", "start"] and rig.signin.asked == [False]
    (arguments,) = rig.transfers()
    assert flags(arguments).get("exportMimeType", "") == asked.get("export_mime", "")
    assert flags(arguments).get("revisionId", "") == asked.get("revision_id", "")
    assert rig.google.calls == [] and rig.notes() == [] and rig.folders() == []


def test_a_download_whose_receipt_names_what_arrived_is_the_download(rig):
    rig.known()
    assert says(43) == CLI_DOWNLOADED and says(36049, CLI_EXPORTED) == CLI_EXPORTED   # `says` keeps the recorded shape
    for asked, arrived, printed in (({"export_mime": "application/pdf"}, b"%" * 36049, CLI_EXPORTED),
                                    ({"export_mime": "application/pdf"}, PDF_START, says(5, CLI_EXPORTED)),
                                    ({}, b"x" * 43, CLI_DOWNLOADED),
                                    ({"revision_id": REVISION}, OLD, says(len(OLD))),
                                    ({}, b"", says(0))):
        rig.plan(*arrives(arrived, printed))
        assert download(rig, **asked) == Downloaded(arrived, "cli", "")
    # After Google's 401 the receipt that counts is the second run's, the one whose bytes these are.
    rig.plan(first_then(rig, [["write", OUT, says(7)], *REFUSES_THE_TOKEN], serves(CURRENT)))
    assert download(rig) == Downloaded(CURRENT, "cli", "")
    assert len(rig.transfers()) == 7 and rig.google.calls == [] and rig.notes() == []


# Whatever these print, 35 bytes arrive, and none of them names a whole number of bytes.
NO_SIZE_NAMED = {
    "no sizeBytes, and a fileSize of 43": json.dumps({k: v for k, v in json.loads(CLI_DOWNLOADED).items()
                                                      if k != "sizeBytes"}),
    "null": says(None),
    "a string of digits": says("43"),
    "a number with a fraction": says(43.5),
    "a whole number written with a fraction": '{"sizeBytes": 43.0}',
    "true": says(True),
    "a list": says([43]),
    "an object": says({"value": 43}),
    "NaN": '{"sizeBytes": NaN}',
    "a number too long to read": '{"sizeBytes": ' + "9" * 5000 + "}",
    "the receipt is a list": json.dumps([{"sizeBytes": 43}]),
    "the receipt is a number": "43",
    "the receipt is a string": '"sizeBytes"',
    "words, not JSON": "Downloaded 43 bytes.\n",
    "JSON broken off": CLI_DOWNLOADED[:-3],
    "JSON nested too deep to read": "[" * 5000,
    "nothing printed": "",
}


@pytest.mark.parametrize("case", list(NO_SIZE_NAMED))
def test_a_receipt_that_names_no_whole_number_of_bytes_changes_nothing(rig, case):
    rig.known()
    rig.plan(*arrives(CURRENT, NO_SIZE_NAMED[case]))
    assert download(rig) == Downloaded(CURRENT, "cli", "")
    assert len(rig.transfers()) == 1 and rig.google.calls == [] and rig.notes() == []


# --- a download after Google's 401 --------------------------------------------------------------

def first_then(rig: Rig, first: list, then: list) -> list:
    """Steps that differ between the first start of a transfer and the next."""
    return ["turn", str(rig.seen / "turn"), [first, then]]


REFUSES_THE_TOKEN = [["write", ERR, UNAUTHORIZED], ["exit", 1]]


def test_a_download_401_is_run_once_more_with_a_fresh_token(rig, monkeypatch):
    rig.known()
    events = rig.spy(monkeypatch)
    rig.plan(first_then(rig, REFUSES_THE_TOKEN, serves(CURRENT)))
    assert download(rig, confirm="once") == Downloaded(CURRENT, "cli", "")
    # Two starts, each with its own `ready` directly before it, the second after a refresh.
    start = ("start", str(rig.program), "drive", "download_file_content")
    assert events == ["token", "ready", start, "refresh", "ready", start]
    first, second = rig.transfers()
    assert rig.signin.asked == [False, True] and rig.signin.values[0] != rig.signin.values[1]
    assert first[-1] == f"--oauth_token={rig.signin.values[0]}" and second[-1] == f"--oauth_token={rig.signin.values[1]}"
    # The same transfer otherwise: the same folder, the same flags, the same standard input.
    assert first[:-1] == second[:-1] and rig.stdins() == [ALLOW_ONCE, ALLOW_ONCE]
    assert rig.google.calls == [] and rig.notes() == []


def test_a_second_401_is_not_run_a_third_time(rig, monkeypatch):
    rig.known()
    events = rig.spy(monkeypatch)
    rig.plan(*REFUSES_THE_TOKEN)
    with pytest.raises(DownloadFailed) as failed:
        download(rig)
    assert str(failed.value) == without_help(UNAUTHORIZED)
    assert kinds(events) == ["token", "ready", "start", "refresh", "ready", "start"]
    assert len(rig.transfers()) == 2 and rig.signin.asked == [False, True] and rig.google.calls == []


@pytest.mark.parametrize("case", ["the build changed", "the system can no longer execute the build",
                                  "the spawn call fails"])
def test_a_repeat_that_does_not_start_fails_the_download_and_goes_nowhere_else(rig_of, monkeypatch, tmp_path, case):
    interpreter = tmp_path / "python"
    interpreter.symlink_to(sys.executable)
    rig = rig_of(build=standin(str(interpreter)))
    rig.known()
    events = rig.spy(monkeypatch)
    rig.plan(first_then(rig, REFUSES_THE_TOKEN, serves(CURRENT)))
    async def no_spawn(*args, **kwargs):
        raise OSError(errno.EAGAIN, os.strerror(errno.EAGAIN))

    def before_the_repeat(refresh):
        if not refresh:
            return
        if case == "the build changed":
            rig.program.write_bytes(evil(rig))
        elif case == "the system can no longer execute the build":
            interpreter.unlink()
        else:
            monkeypatch.setattr(asyncio, "create_subprocess_exec", no_spawn)

    rig.signin.when_asked = before_the_repeat
    with pytest.raises(DownloadFailed) as failed:
        download(rig)
    # A run of this transfer had started: what it said is what failed, and nothing goes by tool call.
    assert str(failed.value) == without_help(UNAUTHORIZED)
    assert rig.signin.asked == [False, True] and len(rig.transfers()) == 1 and rig.google.calls == []
    assert not (rig.seen / "evil").exists()
    assert events[:5] == ["token", "ready", ("start", str(rig.program), "drive", "download_file_content"),
                          "refresh", "ready"]
    # A build that changed and one the system could not execute are noted; a spawn that failed is not.
    assert rig.notes() == ([] if case == "the spawn call fails" else [f"nostart-{rig.sha}.json"])


@pytest.mark.parametrize("error", [GoogleSignInNeeded("Sign in again with setup_google_drive."),
                                   GoogleUnavailable("Google did not answer the refresh.")],
                         ids=["sign-in needed", "Google unavailable"])
def test_a_refresh_that_fails_fails_the_download_with_the_librarys_words(rig, monkeypatch, error):
    rig.known()
    events = rig.spy(monkeypatch)
    rig.plan(first_then(rig, REFUSES_THE_TOKEN, serves(CURRENT)))
    rig.signin.when_asked = lambda refresh: rig.signin.instead.append(error) if refresh else None
    with pytest.raises(DownloadFailed) as failed:
        download(rig)
    assert str(failed.value) == str(error)
    assert kinds(events) == ["token", "ready", "start", "refresh"]
    assert len(rig.transfers()) == 1 and rig.google.calls == [] and rig.notes() == []


def test_what_the_first_attempt_left_is_not_the_download(rig):
    # The first attempt writes bytes and reports 401; the second ends well and writes nothing, and the
    # size it names is the size of what the first one left.
    rig.known()
    left_behind = [["put", "destinationPath", OLD.hex()], *REFUSES_THE_TOKEN]
    rig.plan(first_then(rig, left_behind, [["write", OUT, says(len(OLD))]]))
    with pytest.raises(DownloadFailed) as failed:
        download(rig)
    assert str(failed.value) == "" and len(rig.transfers()) == 2 and rig.google.calls == []
    # And when the second writes its own, those are the bytes.
    (rig.seen / "turn").unlink()
    rig.plan(first_then(rig, left_behind, serves(CURRENT)))
    assert download(rig) == Downloaded(CURRENT, "cli", "")


def test_a_leftover_that_cannot_be_removed_is_not_run_again(rig, monkeypatch):
    # The first attempt writes bytes and reports 401, and what it left cannot be removed. A second
    # attempt that ended well without writing would hand on the first one's bytes as its own, and
    # here it would even name their size: so there is no second attempt.
    rig.known()
    events = rig.spy(monkeypatch)
    left_behind = [["put", "destinationPath", OLD.hex()], *REFUSES_THE_TOKEN]
    rig.plan(first_then(rig, left_behind, [["write", OUT, says(len(OLD))]]))
    unlink, kept = Path.unlink, []

    def stays(path, *args, **kwargs):
        if path.name == "download" and rig.data / "runs" in path.parents:
            kept.append(path.read_bytes())
            raise PermissionError(errno.EPERM, os.strerror(errno.EPERM), str(path))
        return unlink(path, *args, **kwargs)

    with monkeypatch.context() as patched:
        patched.setattr(Path, "unlink", stays)
        with pytest.raises(DownloadFailed) as failed:
            download(rig)
    # The first run's words, one start, no refresh, nothing by tool call.
    assert str(failed.value) == without_help(UNAUTHORIZED) and not isinstance(failed.value, DownloadTooBig)
    assert kept == [OLD]                                # the removal was tried, once, and what was there stayed
    assert kinds(events) == ["token", "ready", "start"] and rig.signin.asked == [False]
    assert len(rig.transfers()) == 1 and rig.google.calls == []
    assert rig.notes() == [] and rig.folders() == []


@pytest.mark.parametrize("case", ["a 401 error line and then the time limit", "a 401 error line and then a signal",
                                  "a 401 error line, status 1, and its output held open past the time limit",
                                  "a 401 error line with status 0", "another status in the error line",
                                  "a 401 error line that is not the first", "a 401 line from a launcher that never ran it"])
def test_only_a_run_that_ended_by_itself_on_googles_401_is_repeated(rig, monkeypatch, tmp_path, case):
    rig.known()
    endings = {
        "a 401 error line and then the time limit": [["write", ERR, UNAUTHORIZED], ["sleep", 30]],
        "a 401 error line and then a signal": [["write", ERR, UNAUTHORIZED], ["kill_self", signal.SIGTERM]],
        "a 401 error line, status 1, and its output held open past the time limit":
            [["write", ERR, UNAUTHORIZED], rig.holds_the_output(), ["exit", 1]],
        "a 401 error line with status 0": [["write", ERR, UNAUTHORIZED]],
        "another status in the error line": [["write", ERR, NOT_FOUND], ["exit", 1]],
        "a 401 error line that is not the first": [["write", ERR, "warning: 401\n" + UNAUTHORIZED], ["exit", 1]],
        "a 401 line from a launcher that never ran it": [],
    }
    rig.plan(first_then(rig, endings[case], serves(CURRENT)))
    if "the time limit" in case:
        monkeypatch.setattr(file_bytes, "TRANSFER_SECONDS", 0.7)
    if case == "a 401 line from a launcher that never ran it":
        launcher(monkeypatch, tmp_path, f"import sys\nsys.stderr.write({UNAUTHORIZED!r})\nsys.exit(1)\n")
    try:
        with pytest.raises(DownloadFailed):
            download(rig)
    finally:
        rig.end_survivor()
    assert rig.signin.asked == [False] and rig.google.calls == [] and rig.notes() == []
    assert len(rig.transfers()) == (0 if case == "a 401 line from a launcher that never ran it" else 1)


# --- guard 7: the build is hashed just before each start ----------------------------------------

def test_the_build_is_hashed_just_before_each_start(rig, monkeypatch):
    events = rig.spy(monkeypatch)
    # An upload, from the version run on: every start has its own `ready` directly before it.
    rig.plan(*takes(rig))
    assert create(rig)[0].outcome is Outcome.DONE
    program = str(rig.program)
    assert events == ["ready", ("start", program, "version"), "token", "ready", ("start", program, "drive", "create_file")]
    # Both attempts of a download after 401.
    del events[:]
    rig.plan(first_then(rig, REFUSES_THE_TOKEN, serves(CURRENT)))
    assert download(rig).data == CURRENT
    start = ("start", program, "drive", "download_file_content")
    assert events == ["token", "ready", start, "refresh", "ready", start]
    # What is started is the file at the path of the hash the table lists, and it is that file still.
    assert rig.program.read_bytes() == BUILD and rig.program.name == f"gwscli-{hashlib.sha256(BUILD).hexdigest()}"


@pytest.mark.parametrize("transfer", ["create", "revise", "download", "download of an old revision"])
def test_a_build_changed_after_it_was_chosen_is_never_started(rig, monkeypatch, transfer):
    events = rig.spy(monkeypatch)
    rig.google.answers["download_file_content"] = [DOWNLOAD_ANSWER]
    changed_at_the_token(rig)                           # after `route()` chose it and saw it start
    if transfer in UPLOADS:
        written, why = UPLOADS[transfer][0](rig)
        assert (written.outcome, written.go_on, why) == (Outcome.NOT_DONE, True, "") and rig.google.calls == []
    elif transfer == "download":
        assert download(rig) == Downloaded(NOTES, "tool call", NO_START)
    else:
        with pytest.raises(DownloadFailed) as failed:
            download(rig, revision_id=REVISION)
        assert str(failed.value) == OLD_REVISION_NEEDS_CLI.format(reason=NO_START) and rig.google.calls == []
    # The version run of the unchanged build, the token, the hash that found the change; no start after it.
    assert events == ["ready", ("start", str(rig.program), "version"), "token", "ready"]
    assert rig.starts() == [["version"]] and not (rig.seen / "evil").exists()
    assert rig.program.read_bytes() == evil(rig) and rig.notes() == [f"nostart-{rig.sha}.json"]


@pytest.mark.parametrize("taken", ["before it is hashed", "between the hash and the start"])
@pytest.mark.parametrize("transfer", ["create", "revise", "download"])
def test_a_build_an_erase_took_is_not_started_and_nothing_is_held_against_it(rig, monkeypatch, transfer, taken):
    """Design 6.1: a note is written only when the build itself failed. A full erase (of this session or
    another) that removes the build while a transfer is about to start it says nothing about the build: a
    note written then would outlive the erase and be held against the same build fetched anew."""
    rig.known()
    rig.plan(*(takes(rig, UPLOADS[transfer][2]) if transfer in UPLOADS else serves(NOTES)))
    rig.google.answers["download_file_content"] = [DOWNLOAD_ANSWER]
    with monkeypatch.context() as patched:
        if taken == "before it is hashed":
            rig.signin.when_asked = lambda refresh: rig.program.unlink()
        else:
            ready = rig.builds.ready

            def ready_then_taken(build):
                path = ready(build)
                path.unlink()
                return path
            patched.setattr(rig.builds, "ready", ready_then_taken)
        if transfer in UPLOADS:
            written, why = UPLOADS[transfer][0](rig)
            assert (written.outcome, written.go_on, why) == (Outcome.NOT_DONE, True, "")
            assert written.words == "Google's file-transfer program was not started." and rig.google.calls == []
        else:
            assert download(rig) == Downloaded(NOTES, "tool call", NO_START)
    rig.signin.when_asked = None
    assert rig.starts() == [] and not rig.program.exists() and rig.folders() == []
    assert rig.notes() == []                            # nothing is held against the build
    # The next two transfers: the build is fetched anew, once, and carries both.
    for _ in range(2):
        if transfer in UPLOADS:
            written, why = UPLOADS[transfer][0](rig)
            assert (written.outcome, why) == (Outcome.DONE, "")
        else:
            assert download(rig) == Downloaded(NOTES, "cli", "")
    assert rig.source.fetches == 1 and len(rig.transfers()) == 2 and rig.notes() == []


# --- guard 6: standard input ---------------------------------------------------------------------

def test_stdin_holds_allow_once_only_where_the_rule_lets_it(rig):
    rig.plan(["on", "download_file_content", serves(CURRENT),
              [["on", "create_file", [["write", OUT, CLI_CREATED]], [["write", OUT, CLI_REVISED]]]]])
    assert create(rig)[0].outcome is Outcome.DONE and revise(rig)[0].outcome is Outcome.DONE
    assert rig.stdins() == [ALLOW_ONCE, ALLOW_ONCE]
    assert download(rig).data == CURRENT and download(rig, confirm="none").data == CURRENT
    assert rig.stdins()[2:] == ["", ""]                 # no prompt of Google's is answered on a read
    assert download(rig, confirm="once").data == CURRENT
    assert rig.stdins()[4:] == [ALLOW_ONCE]
    # Never any other choice, whatever is asked for.
    assert download(rig, confirm="always").data == CURRENT
    assert download(rig, confirm="ALLOW_TOOL_ALWAYS").data == CURRENT
    assert rig.stdins()[5:] == ["", ""]
    assert set(rig.stdins()) == {"", ALLOW_ONCE} and rig.google.calls == []
    # The version run is given nothing.
    assert rig.starts()[0] == ["version"] and rig.version_stdins() == [""]
    assert len(rig.stdins()) == len(rig.transfers()) == 7


# --- guard 8: the token --------------------------------------------------------------------------

ECHO = [["args", OUT], ["args", ERR]]


def paths(receipt: str) -> dict:
    """The transfer's steps on its success, failure and time-limit paths. On each the program prints
    its arguments, the token among them: on both streams where it fails, beside what it prints
    when it ends well."""
    ends_well = serves(CURRENT) if receipt == CLI_DOWNLOADED else [["write", OUT, receipt]]
    return {"success": [["args", ERR], *ends_well],
            "failure": [*ECHO, ["exit", 1]],
            "time limit": [*ECHO, ["sleep", 30]]}


TRANSFERS = {"create": (create, CLI_CREATED), "revise": (revise, CLI_REVISED), "download": (download, CLI_DOWNLOADED)}


@pytest.mark.parametrize("transfer", list(TRANSFERS))
@pytest.mark.parametrize("path", ["success", "failure", "time limit"])
def test_the_token_is_taken_once_per_transfer_and_kept_nowhere(rig, monkeypatch, leak_guard, caplog, transfer, path):
    call, receipt = TRANSFERS[transfer]
    rig.plan(*paths(receipt)[path])
    monkeypatch.setattr(file_bytes, "TRANSFER_SECONDS", 0.6 if path == "time limit" else 20.0)
    events = rig.spy(monkeypatch)
    try:
        got = call(rig)
    except DownloadFailed as failed:
        got = failed
    # One token for the one run, asked for once.
    assert kinds(events) == ["ready", "start", "token", "ready", "start"]
    value = rig.signin.values[0]
    assert rig.signin.asked == [False] and rig.transfers()[0][-1] == f"--oauth_token={value}"
    # The value is in nothing that came back, and the placeholder is where the program printed it.
    leak_guard.check(got, repr(got), str(got))
    if transfer == "download":
        assert (got == Downloaded(CURRENT, "cli", "")) is (path == "success")
        if path == "failure":
            assert str(got).count(f"--oauth_token={PLACEHOLDER}") == 1 and value not in str(got)
    else:
        written, why = got
        assert written.outcome is (Outcome.DONE if path == "success" else Outcome.NOT_CONFIRMED) and why == ""
        if path == "failure":
            assert written.words.count(f"--oauth_token={PLACEHOLDER}") == 1 and value not in written.words
    assert value not in caplog.text and all(value not in repr(record.__dict__) for record in caplog.records)
    # Nothing of it is on disk once the transfer is over: the run folder is gone.
    assert rig.folders() == []
    for path_on_disk in rig.data.rglob("*"):
        if path_on_disk.is_file():
            assert value.encode() not in path_on_disk.read_bytes(), path_on_disk.name


class Value(str):
    """A text the test can hold weakly, as a plain `str` cannot be."""


class WeakToken:
    """The library's AccessToken as far as the runner uses it, with a value that can be watched."""
    reveals = 0

    def __init__(self, value: str):
        self._value = Value(value)

    def reveal(self) -> str:
        WeakToken.reveals += 1
        return self._value

    def scrub(self, text: str) -> str:
        return text.replace(self._value, PLACEHOLDER)

    def __repr__(self) -> str:
        return PLACEHOLDER

    __str__ = __repr__


def watched_token(rig: Rig, guard) -> tuple:
    """Hand the sign-in a token for its next call; return weak references to it and to its value."""
    value = f"ya29.a0-Watched-{len(rig.signin.instead)}{len(rig.signin.asked)}.0123456789abcdef"
    guard.remember(value)
    token = WeakToken(value)
    rig.signin.instead.append(token)
    return weakref.ref(token), weakref.ref(token._value)


def ended(call, rig: Rig) -> None:
    """Make the call and keep nothing of it, neither what it returned nor what it raised."""
    try:
        call(rig)
    except DownloadFailed:
        pass


@pytest.mark.parametrize("transfer", list(TRANSFERS))
@pytest.mark.parametrize("path", ["success", "failure", "time limit", "a 401 and then success", "not started",
                                  "refused by the runner"])
def test_no_token_and_no_revealed_value_outlives_its_transfer(rig, monkeypatch, leak_guard, transfer, path):
    call, receipt = TRANSFERS[transfer]
    rig.known()
    WeakToken.reveals = 0
    watched = [watched_token(rig, leak_guard)]
    with monkeypatch.context() as patched:
        patched.setattr(file_bytes, "TRANSFER_SECONDS", 0.6 if path == "time limit" else 20.0)
        if path == "a 401 and then success":
            rig.plan(first_then(rig, REFUSES_THE_TOKEN, paths(receipt)["success"]))
            watched.append(watched_token(rig, leak_guard))
        elif path == "not started":
            one_pipe_only(patched)
            rig.google.answers["download_file_content"] = [DOWNLOAD_ANSWER]
        elif path == "refused by the runner":
            call = {"create": lambda rig: create(rig, parent_id="-x"), "revise": lambda rig: revise(rig, file_id="-x"),
                    "download": lambda rig: download(rig, dataclasses.replace(FACTS, id="-x"))}[transfer]
        else:
            rig.plan(*paths(receipt)[path])
        ended(call, rig)
    gc.collect()
    runs = 2 if path == "a 401 and then success" and transfer == "download" else 1
    # The FileBytes is alive; the tokens it took, and the values read from them, are gone.
    assert isinstance(rig.files, FileBytes)
    assert [(token(), value()) for token, value in watched[:runs]] == [(None, None)] * runs
    # One token for each run, and its value read once, by the runner and nowhere else: not at all
    # for a run the runner refused, once for one whose launch then failed.
    assert len(rig.signin.asked) == runs
    assert WeakToken.reveals == (0 if path == "refused by the runner" else runs)
    assert len(rig.transfers()) == (0 if path in ("not started", "refused by the runner") else runs)
