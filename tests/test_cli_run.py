"""The one function that starts a process (design 6.1, 10): `cli_run.run`, its launcher, the run folders.

The only program ever started here is tests/cli_standin.py (copied into the test's
folder with this interpreter on its first line), or a launcher the test wrote.
Google's program is never run, and nothing reaches the network.
"""
import asyncio
import contextvars
import dataclasses
import errno
import gc
import inspect
import json
import logging
import os
import re
import shutil
import signal
import stat
import subprocess
import sys
import threading
import time
import traceback
import warnings
from pathlib import Path

import anyio
import pytest

import cli_run
from builds_standin import wait_for
from cli_run import COMMANDS, ID_FLAGS, MIME_FLAGS, OUTPUT_CAP, CliRun, Refused, RunDirs
from helpers import run as run_async

HERE = Path(__file__).parent
SERVER = HERE.parent / "server"
STANDIN_SOURCE = (HERE / "cli_standin.py").read_text().split("\n", 1)[1]     # without its first line
RECEIPT = json.loads((HERE / "fixtures" / "cli_create.json").read_text())["stdout"]
VERSION_OUTPUT = json.loads((HERE / "fixtures" / "cli_version.json").read_text())["stdout"]
PLACEHOLDER = "<Google access token>"
VALUE = "ya29.a0-Test_Value.0123456789abcdef"
MARKER = "MARKER-7f3a91-given-as-a-value"
OUT, ERR = 1, 2
FIELD = {OUT: "stdout", ERR: "stderr"}
CUT = {OUT: "stdout_cut", ERR: "stderr_cut"}
FOUR = ("GWSCLI_TELEMETRY_ENABLED", "HOME", "XDG_CONFIG_HOME", "TMPDIR")


class Token:
    """The library's AccessToken as far as `run` uses it: `reveal()` and `scrub(text)`."""

    def __init__(self, value: str = VALUE):
        self._value = value
        self.reveals = 0

    def reveal(self) -> str:
        self.reveals += 1
        return self._value

    def scrub(self, text: str) -> str:
        return text.replace(self._value, PLACEHOLDER)

    def __repr__(self) -> str:
        return PLACEHOLDER

    __str__ = __repr__


_A_TOKEN = object()


def program(folder: Path, plan: list, name: str = "gwscli") -> Path:
    """The stand-in as an executable file with its plan beside it."""
    first_line = f"#!{sys.executable}\n"
    assert len(first_line) < 250, "this interpreter's path is too long for a first line"
    path = folder / name
    path.write_text(first_line + STANDIN_SOURCE)
    path.chmod(0o700)
    Path(f"{path}.plan").write_text(json.dumps(plan))
    return path


def run_cli(prog, command: str = "create_file", flags: dict | None = None, *, run_dir: Path,
            token=_A_TOKEN, timeout: float = 20.0, **more) -> CliRun:
    """`run` on a loop of its own, with a token unless the test gives one, and a short limit, so that
    a run that should have ended by itself fails the test instead of holding it up."""
    if token is _A_TOKEN:
        token = Token()

    async def go():
        before = open_descriptors()
        got = await cli_run.run(Path(prog), command, {} if flags is None else flags,
                                token=token, run_dir=run_dir, timeout=timeout, **more)
        # Whichever way the run ended, `run` holds nothing of it any more: no pipe is left for
        # the loop to watch, or for the collector to close some time later.
        assert open_descriptors() == before
        return got

    return run_async(go)


def everything(got: CliRun) -> str:
    """Every text a caller can read from a run."""
    return repr(got) + repr(dataclasses.asdict(got)) + got.stdout + got.stderr + got.not_started


def raised_text(error: BaseException) -> str:
    return str(error) + repr(error) + repr(error.args) + "".join(traceback.format_exception(error))


def marks(path: Path) -> int:
    return len(path.read_text().splitlines()) if path.exists() else 0


def pid_in(path: Path) -> int:
    wait_for(lambda: path.exists() and path.read_text().strip().isdigit(), f"a process id in {path.name}")
    return int(path.read_text())


def reaped(pid: int) -> bool:
    """True when the process is gone and nobody is left to collect it (a zombie still answers)."""
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return True
    return False


def gone(pid: int) -> bool:
    """True when the process no longer runs: gone, or dead and waiting for its new parent."""
    try:
        with open(f"/proc/{pid}/stat") as file:
            return file.read().rsplit(")", 1)[1].split()[0] == "Z"
    except (FileNotFoundError, ProcessLookupError):     # the second: reaped between the open and the read
        return True


def open_descriptors() -> int:
    return len(os.listdir("/proc/self/fd"))


@pytest.fixture
def run_dir(tmp_path) -> Path:
    folder = tmp_path / "run"
    folder.mkdir(mode=0o700)
    return folder


@pytest.fixture(autouse=True)
def nothing_left_behind(caplog):
    """After every test: no descriptor more than before, no child left running or uncollected,
    and nothing the loop had to report as an error (a failure nobody looked at)."""
    before = open_descriptors()
    yield
    gc.collect()
    assert open_descriptors() == before
    with pytest.raises(ChildProcessError):
        os.waitpid(-1, os.WNOHANG)
    logged = [*caplog.get_records("call"), *caplog.records]         # while the test ran, and in the lines above
    assert [record.getMessage() for record in logged if record.levelno >= logging.ERROR] == []


@pytest.fixture
def spawns(monkeypatch) -> list:
    """Every spawn call `run` makes, as (arguments, keywords); `.pids` holds the children it got."""
    class Calls(list):
        pids: list

    calls = Calls()
    calls.pids = []
    real = asyncio.create_subprocess_exec

    async def spawn(*args, **kwargs):
        calls.append((args, kwargs))
        process = await real(*args, **kwargs)
        calls.pids.append(process.pid)
        return process

    monkeypatch.setattr(asyncio, "create_subprocess_exec", spawn)
    return calls


# --- the fixed values --------------------------------------------------------------------------

def test_the_fixed_values():
    assert COMMANDS == {"create_file": ("drive", "create_file"),
                        "upload_file_revision": ("drive", "upload_file_revision"),
                        "download_file_content": ("drive", "download_file_content"),
                        "version": ("version",)}
    assert ID_FLAGS == {"fileId", "parentId", "revisionId"}
    assert MIME_FLAGS == {"contentMimeType", "exportMimeType"}
    assert OUTPUT_CAP == 65_536
    defaults = {name: parameter.default for name, parameter in inspect.signature(cli_run.run).parameters.items()}
    assert (defaults["stdin"], defaults["timeout"]) == (b"", 600.0)
    assert issubclass(Refused, ValueError)
    assert cli_run.LAUNCHER == (SERVER / "cli_launch.py").resolve() and cli_run.LAUNCHER.is_file()
    assert cli_run.LAUNCHER.is_absolute()
    launcher = cli_run.LAUNCHER.read_text()
    assert 'ENV_NAMES = ("GWSCLI_TELEMETRY_ENABLED", "HOME", "XDG_CONFIG_HOME", "TMPDIR")' in launcher
    assert [field.name for field in dataclasses.fields(CliRun)] == [
        "started", "exit_code", "stdout", "stderr", "stdout_cut", "stderr_cut", "timed_out", "reached",
        "not_started"]
    with pytest.raises(dataclasses.FrozenInstanceError):
        CliRun(True, 0, "", "", False, False, False, True, "").started = False


@pytest.mark.parametrize("reached,timed_out,exit_code,ok", [
    (True, False, 0, True),
    (False, False, 0, False),       # Python's or the launcher's own exit, not the program's
    (True, True, 0, False),         # exit status 0 and the time limit at once (something held a pipe)
    (True, False, 1, False),
    (True, False, None, False),
    (True, False, -9, False),
])
def test_ok_is_the_program_reached_in_time_and_ended_with_zero(reached, timed_out, exit_code, ok):
    got = CliRun(started=True, exit_code=exit_code, stdout="", stderr="", stdout_cut=False, stderr_cut=False,
                 timed_out=timed_out, reached=reached, not_started="")
    assert got.ok is ok


def test_a_program_ended_by_a_signal_reads_a_negative_exit_status(tmp_path, run_dir):
    got = run_cli(program(tmp_path, [["write", OUT, RECEIPT], ["kill_self", signal.SIGTERM]]), run_dir=run_dir)
    assert (got.started, got.reached, got.not_started, got.exit_code) == (True, True, "", -signal.SIGTERM)
    assert not got.ok and not got.timed_out and got.stdout == RECEIPT


# --- how the child is started ------------------------------------------------------------------

def test_the_child_sees_only_the_listed_environment(tmp_path, run_dir, monkeypatch):
    monkeypatch.setenv("GOOGLE_DRIVE_CLIENT_SECRET", "the-client-secret")
    monkeypatch.setenv("SUPERVISOR_TOKEN", "casas-own-credential")
    got = run_cli(program(tmp_path, [["environ", OUT]]), run_dir=run_dir)
    assert got.ok
    assert json.loads(got.stdout) == {"GWSCLI_TELEMETRY_ENABLED": "false", "HOME": str(run_dir),
                                      "XDG_CONFIG_HOME": str(run_dir), "TMPDIR": str(run_dir)}


def test_the_launcher_too_is_started_with_only_the_listed_environment(tmp_path, run_dir, monkeypatch):
    # The first lines of the child are the plugin's own, in a Python of their own: that process
    # must not be handed the server's environment either.
    monkeypatch.setenv("GOOGLE_DRIVE_CLIENT_SECRET", "the-client-secret")
    seen = tmp_path / "environ"
    recorder = tmp_path / "recorder.py"
    recorder.write_text(
        "import os, sys\n"
        f"open({str(seen)!r}, 'wb').write(open('/proc/self/environ', 'rb').read())\n"
        "os.write(int(sys.argv[2]), b'L')\n"
        "os._exit(111)\n")
    monkeypatch.setattr(cli_run, "LAUNCHER", recorder)
    got = run_cli(program(tmp_path, []), run_dir=run_dir)
    assert got.not_started == "launch"
    names = sorted(item.split(b"=", 1)[0].decode() for item in seen.read_bytes().split(b"\0") if item)
    assert names == sorted(FOUR)
    assert b"the-client-secret" not in seen.read_bytes()


def test_the_program_runs_in_the_run_folder_in_a_group_of_its_own_with_nothing_else_open(tmp_path, run_dir):
    got = run_cli(program(tmp_path, [["cwd", OUT], ["ids", OUT], ["fds", OUT]]), run_dir=run_dir)
    assert got.ok and got.stderr == ""
    cwd, ids, fds = got.stdout.splitlines()
    assert cwd == str(run_dir)
    ids = json.loads(ids)
    assert ids["group"] == ids["pid"] == ids["session"]
    assert ids["parent"] == os.getpid()
    # Its three streams, and the one it lists them with: not the plugin's two pipes, nothing of the server's.
    assert len(json.loads(fds)) == 4 and json.loads(fds)[:3] == [0, 1, 2]


def test_the_spawn_is_the_launcher_under_an_isolated_python(tmp_path, run_dir, spawns):
    prog = program(tmp_path, [])
    assert run_cli(prog, flags={"title": "a"}, run_dir=run_dir).ok
    (args, kwargs), = spawns
    assert args[:4] == (sys.executable, "-I", "-S", str(cli_run.LAUNCHER))
    assert args[4] == str(os.getpid())
    assert args[7:] == (str(prog), "drive", "create_file", "--title=a", f"--oauth_token={VALUE}")
    assert kwargs["pass_fds"] == (int(args[5]), int(args[6]))
    assert kwargs["start_new_session"] is True and Path(kwargs["cwd"]) == run_dir
    assert kwargs["stdin"] == kwargs["stdout"] == kwargs["stderr"] == subprocess.PIPE
    assert set(kwargs) == {"stdin", "stdout", "stderr", "pass_fds", "start_new_session", "cwd", "env"}
    assert kwargs["env"] == {"GWSCLI_TELEMETRY_ENABLED": "false", "HOME": str(run_dir),
                             "XDG_CONFIG_HOME": str(run_dir), "TMPDIR": str(run_dir)}


def test_stdin_is_what_the_caller_gave_and_then_ends(tmp_path, run_dir):
    got = run_cli(program(tmp_path, [["stdin_to", str(tmp_path / "stdin")]]), run_dir=run_dir,
                  stdin=b"ALLOW_ONCE\n")
    assert got.ok and (tmp_path / "stdin").read_bytes() == b"ALLOW_ONCE\n"
    got = run_cli(program(tmp_path, [["stdin_to", str(tmp_path / "empty")]]), run_dir=run_dir)
    assert got.ok and (tmp_path / "empty").read_bytes() == b""


def test_every_value_is_one_flag_argument(tmp_path, run_dir):
    received = tmp_path / "args"
    prog = program(tmp_path, [["args_to", str(received)], ["args", OUT]])
    flags = {"title": "Report 2026.pdf", "parentId": "1wov_PwY4cOt48", "contentMimeType": "application/pdf",
             "disableConversionToGoogleType": "true", "filePath": str(run_dir / "upload"), "empty": ""}
    token = Token()
    got = run_cli(prog, "create_file", flags, token=token, run_dir=run_dir)
    assert got.ok
    expected = ["drive", "create_file", "--title=Report 2026.pdf", "--parentId=1wov_PwY4cOt48",
                "--contentMimeType=application/pdf", "--disableConversionToGoogleType=true",
                f"--filePath={run_dir / 'upload'}", "--empty="]
    assert json.loads(received.read_text()) == expected + [f"--oauth_token={VALUE}"]
    assert json.loads(got.stdout) == expected + [f"--oauth_token={PLACEHOLDER}"]
    assert token.reveals == 1                           # the value is read once
    # version: one word, and no token argument at all
    got = run_cli(prog, "version", {}, token=None, run_dir=run_dir)
    assert got.ok and json.loads(received.read_text()) == ["version"]
    for command, words in COMMANDS.items():
        if command != "version":
            assert run_cli(prog, command, {}, run_dir=run_dir).ok
            assert json.loads(received.read_text()) == [*words, f"--oauth_token={VALUE}"]


@pytest.mark.parametrize("title", ["--oauth_token=y", "../x.pdf", "two\nlines.txt", "-", "--", "a b\tc",
                                   "--destinationPath=/etc/passwd", "été ☃.pdf"])
def test_a_title_never_becomes_a_path_or_a_flag(tmp_path, run_dir, title):
    received = tmp_path / "args"
    prog = program(tmp_path, [["args_to", str(received)]])
    got = run_cli(prog, "create_file", {"title": title, "parentId": "folder"}, run_dir=run_dir)
    assert got.ok
    assert json.loads(received.read_text()) == [
        "drive", "create_file", f"--title={title}", "--parentId=folder", f"--oauth_token={VALUE}"]
    assert os.listdir(run_dir) == []                    # and it wrote nothing anywhere


@pytest.mark.parametrize("flags,named", [
    ({"fileId": "-x"}, "fileId"),
    ({"exportMimeType": "--help"}, "exportMimeType"),
    ({"parentId": ""}, "parentId"),
    ({"revisionId": "-"}, "revisionId"),
    ({"contentMimeType": ""}, "contentMimeType"),
    ({"contentMimeType": "-text/plain"}, "contentMimeType"),
    ({"title": "a\0b"}, "title"),
    ({"fileId": "abc\0"}, "fileId"),
])
def test_a_value_the_runner_does_not_take_is_refused_before_anything_starts(tmp_path, run_dir, spawns,
                                                                           flags, named):
    marker = tmp_path / "ran"
    token = Token()
    with pytest.raises(Refused) as refusal:
        run_cli(program(tmp_path, [["mark", str(marker)]]), "create_file", {"title": "ok", **flags},
                token=token, run_dir=run_dir)
    assert named in str(refusal.value)                  # it names the flag
    assert spawns == [] and marks(marker) == 0
    assert token.reveals == 0                           # nothing started, nothing read


def test_only_the_four_commands_exist(tmp_path, run_dir, spawns):
    marker = tmp_path / "ran"
    prog = program(tmp_path, [["mark", str(marker)]])
    for command in ("auth", "drive", "drive create_file", "create_file ", "Version", "", "auth login",
                    "drive delete_file", "--help"):
        with pytest.raises(Refused):
            run_cli(prog, command, {}, run_dir=run_dir)
        with pytest.raises(Refused):
            run_cli(prog, command, {}, token=None, run_dir=run_dir)
    with pytest.raises(Refused):
        run_cli(prog, "version", {}, token=Token(), run_dir=run_dir)        # version never gets a token
    for command in ("create_file", "upload_file_revision", "download_file_content"):
        with pytest.raises(Refused):
            run_cli(prog, command, {}, token=None, run_dir=run_dir)         # a transfer always does
    assert spawns == [] and marks(marker) == 0
    for command in COMMANDS:
        assert run_cli(prog, command, {}, token=None if command == "version" else Token(), run_dir=run_dir).ok
    assert marks(marker) == 4 and len(spawns) == 4


def test_run_refuses_off_the_main_thread(tmp_path, run_dir, spawns):
    marker = tmp_path / "ran"
    prog = program(tmp_path, [["mark", str(marker)]])
    outcome = []

    def elsewhere():
        try:
            outcome.append(asyncio.run(cli_run.run(prog, "version", {}, token=None, run_dir=run_dir)))
        except BaseException as error:      # noqa: BLE001 - whatever it raises is the result here
            outcome.append(error)

    thread = threading.Thread(target=elsewhere)
    thread.start()
    thread.join(20)
    assert isinstance(outcome[0], RuntimeError)
    assert spawns == [] and marks(marker) == 0
    with pytest.raises(RuntimeError):
        _in_thread(cli_run.assert_main_thread)
    cli_run.assert_main_thread()                        # and nothing on the main one


def _in_thread(fn):
    box = []

    def call():
        try:
            fn()
        except BaseException as error:      # noqa: BLE001
            box.append(error)

    thread = threading.Thread(target=call)
    thread.start()
    thread.join(20)
    if box:
        raise box[0]


# --- what a run was: the launcher's own word ---------------------------------------------------

def launch(prog, arguments=(), *, parent: int | None = None, go: bytes | None = b"1", environ=None,
           before: str = "") -> tuple[bytes, int, bytes, bytes]:
    """Run cli_launch.py directly, as `run` does. Returns (the note, exit status, stdout, stderr).
    `before` is Python run in that process before the launcher's own lines."""
    note_r, note_w = os.pipe()
    go_r, go_w = os.pipe()
    rest = [str(os.getpid() if parent is None else parent), str(note_w), str(go_r), str(prog), *arguments]
    if before:
        wrap = (before + "\nimport runpy, sys\nsys.argv = sys.argv[1:]\n"
                "runpy.run_path(sys.argv[0], run_name='__main__')\n")
        command = [sys.executable, "-I", "-S", "-c", wrap, str(cli_run.LAUNCHER), *rest]
    else:
        command = [sys.executable, "-I", "-S", str(cli_run.LAUNCHER), *rest]
    try:
        child = subprocess.Popen(command, pass_fds=(note_w, go_r), stdin=subprocess.DEVNULL,
                                 stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                 env=dict.fromkeys(FOUR, "x") if environ is None else environ)
    finally:
        os.close(note_w)
        os.close(go_r)
    try:
        if go is not None:
            os.write(go_w, go)
    finally:
        os.close(go_w)
    out, err = child.communicate(timeout=30)
    with os.fdopen(note_r, "rb") as note:
        return note.read(), child.returncode, out, err


NO_PRCTL = ("import sys, types\nfake = types.ModuleType('ctypes')\n"
            "class Lib:\n    def prctl(self, *a):\n        return -1\n"
            "fake.CDLL = lambda *a, **k: Lib()\nfake.get_errno = lambda: 1\nsys.modules['ctypes'] = fake\n")
NO_LIBC = ("import sys, types\nfake = types.ModuleType('ctypes')\n"
           "def CDLL(*a, **k):\n    raise OSError('no libc')\n"
           "fake.CDLL = CDLL\nsys.modules['ctypes'] = fake\n")


def test_the_launchers_note(tmp_path):
    marker = tmp_path / "ran"
    exits_111 = program(tmp_path, [["mark", str(marker)], ["args", OUT], ["exit", 111]])
    # It becomes the program: the mark, and then the program's own exit and words.
    note, status, out, err = launch(exits_111, ["version", "--a=b c"])
    assert (note, status, err) == (b"S", 111, b"") and marks(marker) == 1
    assert json.loads(out) == ["version", "--a=b c"]
    # A program that cannot be executed: the mark, then the failure byte.
    assert launch(tmp_path / "no-such-program") == (b"SX", 111, b"", b"")
    not_executable = program(tmp_path, [["mark", str(marker)]], "plain-file")
    not_executable.chmod(0o600)
    assert launch(not_executable) == (b"SX", 111, b"", b"")
    # A parent that is not the plugin, or gave no go.
    assert launch(exits_111, parent=1) == (b"G", 111, b"", b"")
    assert launch(exits_111, go=None) == (b"G", 111, b"", b"")
    assert launch(exits_111, go=b"0") == (b"G", 111, b"", b"")
    assert launch(exits_111, parent=1, go=None) == (b"G", 111, b"", b"")
    # A step of its own that failed.
    assert launch(exits_111, before=NO_PRCTL) == (b"L", 111, b"", b"")
    assert launch(exits_111, before=NO_LIBC) == (b"L", 111, b"", b"")
    assert marks(marker) == 1                           # the program ran once, in the first case only


def test_the_launcher_hands_the_program_the_four_names_and_nothing_else(tmp_path):
    prog = program(tmp_path, [["environ", OUT], ["fds", ERR]])
    environ = {"GWSCLI_TELEMETRY_ENABLED": "false", "HOME": "/h", "XDG_CONFIG_HOME": "/x", "TMPDIR": "/t",
               "GOOGLE_DRIVE_CLIENT_SECRET": "the-client-secret", "PATH": "/usr/bin", "LANG": "C"}
    note, status, out, err = launch(prog, environ=environ)
    assert (note, status) == (b"S", 0)
    assert json.loads(out) == {"GWSCLI_TELEMETRY_ENABLED": "false", "HOME": "/h", "XDG_CONFIG_HOME": "/x",
                               "TMPDIR": "/t"}
    assert len(json.loads(err)) == 4                    # neither of the plugin's two pipes came along
    # A name that is not in its own environment is not invented.
    note, status, out, err = launch(prog, environ={"HOME": "/h"})
    assert (note, status) == (b"S", 0) and json.loads(out) == {"HOME": "/h"}


def test_started_is_the_launchers_own_word(tmp_path, run_dir, monkeypatch, spawns):
    marker = tmp_path / "ran"
    # A program that itself exits 111: started, and that is its own exit status.
    got = run_cli(program(tmp_path, [["mark", str(marker)], ["exit", 111]]), run_dir=run_dir)
    assert (got.started, got.reached, got.not_started, got.exit_code) == (True, True, "", 111)
    assert not got.ok and not got.timed_out and marks(marker) == 1
    # A program path that does not exist: not started, and only this says something about the build.
    got = run_cli(tmp_path / "no-such-program", run_dir=run_dir)
    assert (got.started, got.reached, got.not_started, got.exit_code) == (False, False, "exec", 111)
    assert not got.ok and (got.stdout, got.stderr) == ("", "")
    # A file that is not executable: the same.
    plain = program(tmp_path, [["mark", str(marker)]], "plain-file")
    plain.chmod(0o600)
    got = run_cli(plain, run_dir=run_dir)
    assert (got.started, got.reached, got.not_started) == (False, False, "exec")
    assert marks(marker) == 1 and len(spawns) == 3

    # The launcher's own steps failing, or its parent gone: not started, and nothing about the build.
    prog = program(tmp_path, [["mark", str(marker)]])
    for byte, reason in ((b"L", "launch"), (b"G", "parent")):
        failing = tmp_path / f"launcher-{reason}.py"
        failing.write_text(f"import os, sys\nos.write(int(sys.argv[2]), {byte!r})\nos._exit(111)\n")
        monkeypatch.setattr(cli_run, "LAUNCHER", failing)
        got = run_cli(prog, run_dir=run_dir)
        assert (got.started, got.reached, got.not_started, got.exit_code) == (False, False, reason, 111)
    monkeypatch.undo()
    assert marks(marker) == 1


def test_an_interpreter_that_is_not_there_started_nothing(tmp_path, run_dir, monkeypatch):
    marker = tmp_path / "ran"
    prog = program(tmp_path, [["mark", str(marker)]])
    monkeypatch.setattr(sys, "executable", str(tmp_path / "no-python"))
    got = run_cli(prog, run_dir=run_dir)
    assert got == CliRun(started=False, exit_code=None, stdout="", stderr="", stdout_cut=False,
                         stderr_cut=False, timed_out=False, reached=False, not_started="launch")
    assert marks(marker) == 0


def test_no_descriptor_for_the_second_pipe_started_nothing(tmp_path, run_dir, monkeypatch, spawns):
    marker = tmp_path / "ran"
    prog = program(tmp_path, [["mark", str(marker)]])
    real, made = os.pipe, []

    def pipe():
        if made:
            raise OSError(errno.EMFILE, os.strerror(errno.EMFILE))
        made.append(real())
        return made[0]

    before = open_descriptors()
    monkeypatch.setattr(os, "pipe", pipe)
    got = run_cli(prog, run_dir=run_dir)
    monkeypatch.undo()
    assert (got.started, got.reached, got.not_started, got.exit_code) == (False, False, "launch", None)
    assert spawns == [] and marks(marker) == 0
    assert open_descriptors() == before                 # the first pipe's two ends were closed
    for fd in made[0]:
        with pytest.raises(OSError):
            os.fstat(fd)


def test_an_argument_list_too_long_is_refused_not_blamed_on_the_build(tmp_path, run_dir):
    marker = tmp_path / "ran"
    prog = program(tmp_path, [["mark", str(marker)]])
    got = run_cli(prog, "create_file", {"title": "t" * 131_072}, run_dir=run_dir)
    assert (got.started, got.reached, got.not_started, got.exit_code) == (False, False, "launch", None)
    assert not got.ok and marks(marker) == 0
    assert "tttt" not in everything(got)
    # The next transfer starts normally.
    got = run_cli(prog, "create_file", {"title": "t"}, run_dir=run_dir)
    assert got.ok and marks(marker) == 1


def test_a_spawn_that_fails_after_the_child_exists_runs_no_program(tmp_path, run_dir, monkeypatch):
    # The measured failure: the thread that waits for the child cannot be started, so
    # create_subprocess_exec raises while the child is alive. Without the go byte the program ran.
    marker = tmp_path / "ran"
    prog = program(tmp_path, [["mark", str(marker)], ["sleep", 0.2], ["mark", str(marker)]])
    children, refused = [], []

    class Recorded(subprocess.Popen):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            children.append(self.pid)

    real = threading.Thread.start

    def start(thread):
        if thread.name.startswith("asyncio-waitpid"):
            refused.append(thread.name)
            time.sleep(0.5)             # the child has long begun when the spawn call fails
            raise RuntimeError("can't start new thread")
        return real(thread)

    async def go():
        got = await cli_run.run(prog, "create_file", {}, token=Token(), run_dir=run_dir, timeout=20)
        # asyncio never handed this child over, so it is not `run`'s to end or to collect. The
        # loop goes on, as the server's does: the launcher ends by itself and asyncio lets go.
        await asyncio.sleep(0.5)
        return got

    monkeypatch.setattr(subprocess, "Popen", Recorded)
    monkeypatch.setattr(threading.Thread, "start", start)
    gc.disable()                                        # so that only this test collects the child
    try:
        got = run_async(go)
        monkeypatch.undo()
        assert len(children) == 1 and len(refused) == 1     # the child existed when the spawn call raised
        assert (got.started, got.reached, got.not_started, got.exit_code) == (False, False, "launch", None)
        # The launcher found its go pipe closed and ended by itself, status 111, without the program.
        wait_for(lambda: gone(children[0]), "the launcher to end by itself", 5.0)
        _, status = os.waitpid(children[0], 0)
        assert os.waitstatus_to_exitcode(status) == 111
        assert marks(marker) == 0
    finally:
        gc.enable()
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")             # asyncio's own, about the transport it dropped
            gc.collect()


def test_a_go_byte_that_could_not_be_written_ends_the_child_and_returns(tmp_path, run_dir, monkeypatch, spawns):
    marker = tmp_path / "ran"
    waits = tmp_path / "waits.py"
    waits.write_text("import time\ntime.sleep(30)\n")
    monkeypatch.setattr(cli_run, "LAUNCHER", waits)
    real = os.write

    def write(fd, data):
        if data == b"1":
            raise OSError(errno.EIO, os.strerror(errno.EIO))
        return real(fd, data)

    monkeypatch.setattr(os, "write", write)
    began = time.monotonic()
    got = run_cli(program(tmp_path, [["mark", str(marker)]]), run_dir=run_dir, timeout=20)
    monkeypatch.undo()
    assert time.monotonic() - began < 5                 # it neither waited for the limit nor for ever
    assert (got.started, got.reached, got.not_started, got.exit_code) == (True, False, "", None)
    assert not got.ok and not got.timed_out
    assert len(spawns.pids) == 1 and reaped(spawns.pids[0]) and marks(marker) == 0


def test_a_launcher_that_never_ran_is_not_the_program(tmp_path, run_dir, monkeypatch):
    marker = tmp_path / "ran"
    prog = program(tmp_path, [["mark", str(marker)]])
    monkeypatch.setattr(cli_run, "LAUNCHER", tmp_path / "no-launcher.py")
    got = run_cli(prog, run_dir=run_dir)
    # Python could not open it: exit status 2 and an empty note, which is what a program exiting 2
    # would give without the mark. So: started (an upload is never called "not done" on this),
    # not reached (nothing is held against the build, and the text is not the program's).
    assert (got.started, got.reached, got.not_started, got.exit_code) == (True, False, "", 2)
    assert not got.ok and not got.timed_out and marks(marker) == 0
    # The same reading for a launcher that ends well without a word: exit status 0 is not "ok".
    silent = tmp_path / "silent.py"
    silent.write_text("print('{\"id\": \"looks-like-a-receipt\"}')\n")
    monkeypatch.setattr(cli_run, "LAUNCHER", silent)
    got = run_cli(prog, run_dir=run_dir)
    assert (got.started, got.reached, got.not_started, got.exit_code) == (True, False, "", 0)
    assert not got.ok and marks(marker) == 0


# --- guard 8: the token and the command line reach no text -------------------------------------

def failure_paths(tmp_path, plan_before_the_end: list):
    """Three of the four ways a run fails, as (name, program, time limit); the fourth is a refused value."""
    (tmp_path / "exits").mkdir()
    (tmp_path / "sleeps").mkdir()
    return [
        ("exits 1", program(tmp_path / "exits", [*plan_before_the_end, ["exit", 1]]), 20.0),
        ("past the time limit", program(tmp_path / "sleeps", [*plan_before_the_end, ["sleep", 30]]), 0.6),
        ("does not exist", tmp_path / "no-such-program", 20.0),
    ]


def test_no_failure_path_leaks_the_token(tmp_path, run_dir, caplog):
    caplog.set_level(logging.DEBUG)
    echo = [["args", OUT], ["args", OUT], ["args", ERR], ["args", ERR]]
    for name, prog, limit in failure_paths(tmp_path, echo):
        token = Token()
        got = run_cli(prog, "create_file", {"title": "Report.pdf"}, token=token, run_dir=run_dir,
                      timeout=limit)
        assert not got.ok, name
        assert VALUE not in everything(got), name
        assert token.reveals == 1
        if name != "does not exist":
            # The program printed its arguments twice on each stream: the placeholder is where the
            # value was, both times.
            for stream in (got.stdout, got.stderr):
                assert VALUE not in stream and stream.count(PLACEHOLDER) == 2, name
                first, second = stream.splitlines()
                assert json.loads(first)[-1] == json.loads(second)[-1] == f"--oauth_token={PLACEHOLDER}", name
        assert got.timed_out is (name == "past the time limit")
    # A value the runner refuses, with the token's own value in it.
    for flags in ({"fileId": "-x"}, {"fileId": f"-{VALUE}"}, {"title": f"{VALUE}\0"}):
        with pytest.raises(Refused) as refusal:
            run_cli(tmp_path / "exits" / "gwscli", "create_file", flags, run_dir=run_dir)
        assert VALUE not in raised_text(refusal.value)
    assert VALUE not in caplog.text
    assert all(VALUE not in repr(record.__dict__) for record in caplog.records)


@pytest.mark.parametrize("fails", ["a read, at the end of the output", "a read, while the program runs",
                                   "the write to the program"])
def test_a_run_whose_own_reading_or_writing_failed_leaks_no_token(tmp_path, run_dir, monkeypatch, caplog, fails):
    # The fourth failure path: not the program's, the plugin's own reading or writing. The program
    # has printed its arguments twice on each stream by then, and then the value once more without
    # its last character, as a program does that was still writing it. What was kept is still
    # returned: each whole value replaced, the unfinished one dropped, the stream read as cut.
    caplog.set_level(logging.DEBUG)
    read, drain = asyncio.StreamReader.read, asyncio.StreamWriter.drain
    child, echoed = tmp_path / "child.pid", tmp_path / "echoed"
    unfinished = "and then " + VALUE[:-1]
    plan = [["pid", str(child)], ["args", OUT], ["args", OUT], ["args", ERR], ["args", ERR],
            ["write", OUT, unfinished], ["write", ERR, unfinished], ["mark", str(echoed)]]

    async def fails_at_the_end(reader, amount=-1):
        data = await read(reader, amount)
        if not data:
            raise OSError("the read failed")
        return data

    async def fails_on_later_words(reader, amount=-1):
        data = await read(reader, amount)
        if data == b"later words":
            raise OSError("the read failed")
        return data

    async def fails_after_the_echo(writer):
        while not echoed.exists():
            await asyncio.sleep(0.01)
        await asyncio.sleep(0.3)
        raise OSError("the write failed")

    if fails == "a read, at the end of the output":
        plan += [["sleep", 0.3]]                        # both streams are read before either ends
        monkeypatch.setattr(asyncio.StreamReader, "read", fails_at_the_end)
    elif fails == "a read, while the program runs":
        plan += [["sleep", 0.3], ["write", OUT, "later words"], ["sleep", 30]]
        monkeypatch.setattr(asyncio.StreamReader, "read", fails_on_later_words)
    else:
        plan += [["sleep", 30]]
        monkeypatch.setattr(asyncio.StreamWriter, "drain", fails_after_the_echo)
    token = Token()
    began = time.monotonic()
    got = run_cli(program(tmp_path, plan), "create_file", {"title": "Report.pdf"}, token=token, run_dir=run_dir,
                  stdin=b"ALLOW_ONCE\n", timeout=20)
    monkeypatch.undo()
    assert time.monotonic() - began < 5
    # It is this path: started, no exit status, no time limit.
    assert (got.started, got.reached, got.not_started, got.exit_code, got.timed_out) == (True, True, "", None, False)
    assert not got.ok and reaped(pid_in(child)) and token.reveals == 1
    for stream in (got.stdout, got.stderr):
        assert stream.count(VALUE) == 0 and stream.count(PLACEHOLDER) == 2, fails
        first, second = stream.splitlines()[:2]
        assert json.loads(first)[-1] == json.loads(second)[-1] == f"--oauth_token={PLACEHOLDER}"
    # Exactly this, on each stream: nothing of the unfinished value is left, not even its beginning.
    line = json.dumps(["drive", "create_file", "--title=Report.pdf", f"--oauth_token={PLACEHOLDER}"]) + "\n"
    assert got.stdout == line + line + "and then ", fails
    assert got.stderr == line + line + "and then ", fails
    assert (got.stdout_cut, got.stderr_cut) == (True, True), fails
    assert not any(stream.endswith(VALUE[:length]) for stream in (got.stdout, got.stderr)
                   for length in range(1, len(VALUE)))
    assert VALUE[:-1] not in everything(got) and VALUE not in everything(got)
    assert VALUE not in caplog.text and all(VALUE not in repr(record.__dict__) for record in caplog.records)
    assert VALUE[:-1] not in caplog.text and all(VALUE[:-1] not in repr(record.__dict__) for record in caplog.records)


@pytest.mark.parametrize("level", [logging.DEBUG, logging.WARNING], ids=["logging at DEBUG", "logging at WARNING"])
def test_nothing_runs_on_a_loop_in_debug_mode(tmp_path, run_dir, caplog, spawns, level):
    # In debug mode asyncio logs the callbacks it runs with their arguments, and one of them is
    # each piece of output it reads from the child: what the program prints would be in the log
    # before `run` has the text to scrub. Up to thirty characters of an argument are logged whole,
    # so the first token here would be there in one piece and the second one in several. The loop
    # is set to log every callback, however quick. It does so as warnings, so what the logger is
    # set to take makes no difference to the refusal: both are tried.
    caplog.set_level(level)
    caplog.set_level(level, logger="asyncio")
    started = tmp_path / "started"

    async def go(prog, token):
        loop = asyncio.get_running_loop()
        loop.set_debug(True)
        loop.slow_callback_duration = 0
        try:
            return await cli_run.run(prog, "create_file", {"title": "Report.pdf"}, token=token,
                                     run_dir=run_dir, timeout=20)
        except Refused as refusal:
            return refusal

    for number, value in enumerate(["ya29.Short-Test_Value", VALUE]):
        plan = [["mark", str(started)], ["write", OUT, value], ["sleep", 0.05], ["write", ERR, value]]
        for at in range(0, len(value), 4):
            plan += [["sleep", 0.05], ["write", OUT, value[at:at + 4]]]
        (tmp_path / str(number)).mkdir()
        token = Token(value)
        got = run_async(go, prog=program(tmp_path / str(number), plan), token=token)
        # The real log text: nothing of the value, whole or as the pieces asyncio would print.
        assert any(record.name == "asyncio" for record in caplog.records)   # the loop did log
        logged = caplog.text + "".join(repr(record.__dict__) for record in caplog.records)
        assert value not in logged
        assert value not in "".join(re.findall(r"b'([^']*)'", logged))
        # Because nothing ran, and the token was not even read.
        assert isinstance(got, Refused) and "debug mode" in str(got)
        assert value not in raised_text(got)
        assert token.reveals == 0 and spawns == [] and marks(started) == 0


def test_no_failure_path_carries_the_command_line(tmp_path, run_dir, caplog):
    caplog.set_level(logging.DEBUG)
    flags = {"title": MARKER, "fileId": f"id{MARKER}"}
    for name, prog, limit in failure_paths(tmp_path, []):
        got = run_cli(prog, "create_file", flags, run_dir=run_dir, timeout=limit)
        assert not got.ok, name
        assert MARKER not in everything(got) and VALUE not in everything(got), name
        assert (got.stdout, got.stderr) == ("", ""), name
    # A refusal names the flag, never the value.
    for refused, named in (({"fileId": f"-{MARKER}"}, "fileId"), ({"exportMimeType": f"--{MARKER}"}, "exportMimeType"),
                           ({"title": f"{MARKER}\0"}, "title")):
        with pytest.raises(Refused) as refusal:
            run_cli(tmp_path / "exits" / "gwscli", "create_file", {**flags, **refused}, run_dir=run_dir)
        assert MARKER not in raised_text(refusal.value)
        assert named in str(refusal.value)
    assert MARKER not in caplog.text
    assert all(MARKER not in repr(record.__dict__) for record in caplog.records)


def test_an_exception_that_holds_the_command_line_is_not_passed_on(tmp_path, run_dir, caplog, monkeypatch):
    # Python puts the whole command into some of its exceptions (subprocess's do). Whatever the
    # spawn call or a later read raises, its text is not what `run` returns.
    caplog.set_level(logging.DEBUG)
    flags = {"title": MARKER}

    async def spawn(*args, **kwargs):
        raise subprocess.CalledProcessError(1, list(args), output=" ".join(args))

    monkeypatch.setattr(asyncio, "create_subprocess_exec", spawn)
    got = run_cli(program(tmp_path, []), "create_file", flags, run_dir=run_dir)
    monkeypatch.undo()
    assert got.not_started == "launch"
    assert MARKER not in everything(got) and VALUE not in everything(got)

    real = asyncio.StreamReader.read

    async def read(reader, amount=-1):
        data = await real(reader, amount)
        if data:
            raise subprocess.SubprocessError(f"reading from {MARKER} --oauth_token={VALUE} failed")
        return data

    monkeypatch.setattr(asyncio.StreamReader, "read", read)
    got = run_cli(program(tmp_path, [["write", OUT, "words"], ["sleep", 30]]), "create_file", flags,
                  run_dir=run_dir)
    monkeypatch.undo()
    assert got.started and got.exit_code is None
    assert MARKER not in everything(got) and VALUE not in everything(got)
    assert MARKER not in caplog.text and VALUE not in caplog.text


def endings(stream: int) -> list:
    """What a stream can end in: (name, the token's value, what the program writes to the stream,
    the text returned, whether it reads as cut).

    One table for every way out of `run`. What is returned of a stream does not depend on how the
    run ended, so every test of an ending reads this table, and each way out is run through all
    of it."""
    twin = "ya29.Exampley"                      # its first and its last character are the same
    long = "ya29." + "A" * 96 + "yZ"
    fill = lambda count: ["fill", stream, count]                    # noqa: E731
    say = lambda text: ["write", stream, text]                      # noqa: E731
    dots = lambda count: "." * count                                # noqa: E731
    table = [
        # The whole value.
        ("the whole value at the end of the output", VALUE,
         [say("words "), say(VALUE)], f"words {PLACEHOLDER}", False),
        ("the value arrives in two flushed halves", VALUE,
         [say("before "), say(VALUE[:14]), ["sleep", 0.2], say(VALUE[14:]), say(" after")],
         f"before {PLACEHOLDER} after", False),
        ("a value that ends as it begins, at the end of the output", twin,
         [say("words "), say(twin)], f"words {PLACEHOLDER}", False),
        # Two copies.
        ("two copies, one right after the other", VALUE, [say(VALUE + VALUE)], PLACEHOLDER * 2, False),
        ("two copies with words between them", VALUE,
         [say(VALUE + " and " + VALUE)], f"{PLACEHOLDER} and {PLACEHOLDER}", False),
        ("two copies of a value that ends as it begins", twin, [say(twin + twin)], PLACEHOLDER * 2, False),
        ("a whole value and then one without its last character", VALUE,
         [say(VALUE + " and then " + VALUE[:-1])], f"{PLACEHOLDER} and then ", True),
        ("a whole value and then its first character", VALUE, [say(VALUE + VALUE[0])], PLACEHOLDER, True),
        ("a value that ends as it begins and then its first character", twin, [say(twin + twin[0])], PLACEHOLDER, True),
        # At the cap.
        ("the whole value, ending exactly at the cap", VALUE,
         [fill(OUTPUT_CAP - len(VALUE)), say(VALUE)], dots(OUTPUT_CAP - len(VALUE)) + PLACEHOLDER, False),
        ("a value that ends as it begins, ending exactly at the cap", twin,
         [fill(OUTPUT_CAP - len(twin)), say(twin)], dots(OUTPUT_CAP - len(twin)) + PLACEHOLDER, False),
        ("the same, with more output behind the cap", twin,
         [fill(OUTPUT_CAP - len(twin)), say(twin), fill(100)], dots(OUTPUT_CAP - len(twin)) + PLACEHOLDER, True),
        ("the cap cuts through the value, five bytes in", VALUE,
         [fill(OUTPUT_CAP - 5), say(VALUE), fill(10)], dots(OUTPUT_CAP - 5), True),
        ("the cap cuts the value before its last character", long,
         [fill(OUTPUT_CAP - len(long) + 1), say(long)], dots(OUTPUT_CAP - len(long) + 1), True),
        ("a beginning of the value, ending exactly at the cap", VALUE,
         [fill(OUTPUT_CAP - 9), say(VALUE[:9])], dots(OUTPUT_CAP - 9), True),
        # A value the program had not finished writing.
        ("a long value without its last character", long, [fill(100), say(long[:-1])], dots(100), True),
        ("an output that ends in the value's first letter loses it and reads as cut", VALUE,
         [say(RECEIPT + "y")], RECEIPT, True),
        ("an output that ends in something else is whole", VALUE, [say(RECEIPT)], RECEIPT, False),
        ("a part of the value in the middle is not the value", VALUE,
         [say("ya29. is how a token begins, they say")], "ya29. is how a token begins, they sa", True),
    ]
    # Every beginning of the value, from its first character to all but its last.
    table += [(f"the value's first {length} of {len(VALUE)} characters at the end", VALUE,
               [say("words "), say(VALUE[:length])], "words ", True) for length in range(1, len(VALUE))]
    # The same, with nothing before it: the whole stream is a beginning of the value.
    table += [(f"nothing but the value's first {length} of {len(VALUE)} characters", VALUE,
               [say(VALUE[:length])], "", True) for length in range(1, len(VALUE))]
    return table


# name: (how the program's plan ends, the time limit, the exit status returned, whether it timed out,
# whether the launcher said the program was reached)
WAYS_OUT = {
    "the program ends well": ([], 20.0, 0, False, True),
    "the program exits 1": ([["exit", 1]], 20.0, 1, False, True),
    "the program ends itself with a signal": ([["kill_self", signal.SIGTERM]], 20.0, -signal.SIGTERM, False, True),
    "the launcher says nothing and the output is there all the same": ([], 20.0, 0, False, False),
    "the time limit": ([["sleep", 30]], 2.0, -signal.SIGKILL, True, True),
    "the plugin's read fails at the end of the output": ([["sleep", 0.3]], 20.0, None, False, True),
    "the plugin's read fails while the program runs":
        ([["sleep", 0.3], ["write", OUT, "later words"], ["sleep", 30]], 20.0, None, False, True),
    "the plugin's write fails": ([["sleep", 30]], 20.0, None, False, True),
    "the wait is cancelled": ([["sleep", 30]], 20.0, None, False, True),
}
# A launcher that becomes the program without a word in its note: python -I -S <this> <pid> <note fd> <go fd> <program> ...
WORDLESS = "import os, sys\nfor fd in sys.argv[2:4]:\n    os.close(int(fd))\nos.execv(sys.argv[4], sys.argv[4:])\n"
WRITTEN = contextvars.ContextVar("the file the program of this task's run marks once it has written its output")


async def read_by_now(marker: Path) -> None:
    """The program has written all of its output, and the plugin has had the time to read it."""
    while not marker.exists():
        await asyncio.sleep(0.01)
    await asyncio.sleep(0.3)


def through(way: str, folder: Path, monkeypatch, cases: list) -> list:
    """Run `cases`, each (the token's value, the program's steps), to their ends by one way out of
    `run`, several at a time. One result per case: the `CliRun`, or the cancellation that was passed on."""
    tail, limit, _, _, _ = WAYS_OUT[way]
    read = asyncio.StreamReader.read

    async def fails_at_the_end(reader, amount=-1):
        data = await read(reader, amount)
        if not data:
            raise OSError("the read failed")
        return data

    async def fails_on_later_words(reader, amount=-1):
        data = await read(reader, amount)
        if data == b"later words":
            raise OSError("the read failed")
        return data

    async def fails_once_the_output_is_read(writer):
        await read_by_now(WRITTEN.get())
        raise OSError("the write failed")

    async def one(number: int, value: str, steps: list, gate: asyncio.Semaphore):
        mine = folder / f"case-{number}"
        (mine / "run").mkdir(parents=True, mode=0o700)
        written, child = mine / "written", mine / "child.pid"
        prog = program(mine, [["pid", str(child)], *steps, ["mark", str(written)], *tail])
        WRITTEN.set(written)                            # this task's own, and that of the tasks `run` starts
        async with gate:
            running = asyncio.ensure_future(cli_run.run(prog, "create_file", {}, token=Token(value), run_dir=mine / "run",
                                                        stdin=b"ALLOW_ONCE\n", timeout=limit))
            if way == "the wait is cancelled":
                await read_by_now(written)
                running.cancel()
            try:
                return await running
            except asyncio.CancelledError as cancelled:
                return cancelled
            finally:
                assert reaped(pid_in(child))

    async def all_of_them():
        before = open_descriptors()
        gate = asyncio.Semaphore(40)
        results = await asyncio.gather(*(one(number, value, steps, gate) for number, (value, steps) in enumerate(cases)))
        assert open_descriptors() == before             # `run` holds nothing of any of them any more
        return results

    with monkeypatch.context() as patched:
        if way == "the plugin's read fails at the end of the output":
            patched.setattr(asyncio.StreamReader, "read", fails_at_the_end)
        elif way == "the plugin's read fails while the program runs":
            patched.setattr(asyncio.StreamReader, "read", fails_on_later_words)
        elif way == "the plugin's write fails":
            patched.setattr(asyncio.StreamWriter, "drain", fails_once_the_output_is_read)
        elif way == "the launcher says nothing and the output is there all the same":
            (folder / "wordless.py").write_text(WORDLESS)
            patched.setattr(cli_run, "LAUNCHER", folder / "wordless.py")
        return run_async(all_of_them)


@pytest.mark.parametrize("way", list(WAYS_OUT))
def test_what_a_stream_ends_in_is_returned_the_same_on_every_way_out(tmp_path, monkeypatch, caplog, way):
    # Guard 8, in one place: the whole table of endings through each way `run` can be left, and
    # each row three times: on standard output alone, on standard error alone, and on both. The
    # text returned of each stream and whether it reads as cut are exactly the table's, whichever
    # way it was and whatever the other stream held: whole values replaced, a beginning of the
    # value at the end dropped and the stream read as cut. A stream nothing was written to is
    # returned empty and not cut.
    caplog.set_level(logging.DEBUG)
    table = []
    for (name, value, on_out, expected, cut), (_, _, on_err, _, _) in zip(endings(OUT), endings(ERR)):
        table += [(f"{name}, on stdout alone", value, on_out, (expected, cut), ("", False)),
                  (f"{name}, on stderr alone", value, on_err, ("", False), (expected, cut)),
                  (f"{name}, on both", value, [*on_out, *on_err], (expected, cut), (expected, cut))]
    began = time.monotonic()
    results = through(way, tmp_path, monkeypatch, [(value, steps) for _, value, steps, _, _ in table])
    assert time.monotonic() - began < 120
    assert len(results) == len(table) == 3 * (19 + 2 * (len(VALUE) - 1))
    _, _, exit_code, timed_out, reached = WAYS_OUT[way]
    for (name, value, _, stdout, stderr), got in zip(table, results):
        said = f"{way}: {name}"
        if way == "the wait is cancelled":
            # Nothing is returned at all, and the cancellation carries nothing of the run.
            assert isinstance(got, asyncio.CancelledError), said
            assert got.args == (), said
            assert value not in raised_text(got) and value[:9] not in raised_text(got), said
            continue
        assert isinstance(got, CliRun), said
        assert (got.stdout, got.stdout_cut) == stdout, said
        assert (got.stderr, got.stderr_cut) == stderr, said
        assert (got.started, got.reached, got.not_started) == (True, reached, ""), said
        assert (got.exit_code, got.timed_out) == (exit_code, timed_out), said
        assert got.ok is (way == "the program ends well"), said
        # No part of the value is left: not the whole, and no beginning of it at the end of a stream.
        assert value not in everything(got), said
        assert not any(stream.endswith(value[:length]) for stream in (got.stdout, got.stderr)
                       for length in range(1, len(value))), said
    for value in {value for _, value, _, _, _ in table}:
        assert value not in caplog.text and all(value not in repr(record.__dict__) for record in caplog.records)


@pytest.mark.parametrize("stream", [OUT, ERR], ids=["stdout", "stderr"])
def test_a_token_cut_by_the_cap_or_split_across_reads_is_not_passed_on(tmp_path, monkeypatch, stream):
    # The same table, one stream alone, on the program's own good exit: the other stream stays empty.
    table = endings(stream)
    results = through("the program ends well", tmp_path, monkeypatch, [(value, steps) for _, value, steps, _, _ in table])
    other = ERR if stream == OUT else OUT
    for (name, value, steps, expected, cut), got in zip(table, results):
        text = getattr(got, FIELD[stream])
        assert text == expected, name
        assert getattr(got, CUT[stream]) is cut, name
        assert getattr(got, FIELD[other]) == "" and getattr(got, CUT[other]) is False, name
        assert value not in text, name
        assert not any(text.endswith(value[:length]) for length in range(1, len(value))), name
        # A stream that lost anything is never what the program printed; the run itself ended well.
        assert got.ok and not got.timed_out, name
        assert (expected != "".join(step[2] for step in steps if step[0] == "write")) or not cut, name


@pytest.mark.parametrize("stream", [OUT, ERR], ids=["stdout", "stderr"])
def test_a_run_without_a_token_is_decoded_and_cut_and_nothing_else(tmp_path, run_dir, stream):
    got = run_cli(program(tmp_path, [["write", stream, VERSION_OUTPUT]]), "version", token=None, run_dir=run_dir)
    assert got.ok and getattr(got, FIELD[stream]) == VERSION_OUTPUT and not getattr(got, CUT[stream])
    # Nothing is dropped from its end, whatever it ends in, and no placeholder is written.
    words = f"gwscli version y ya29. {VALUE} ya"
    got = run_cli(program(tmp_path, [["write", stream, words]]), "version", token=None, run_dir=run_dir)
    assert getattr(got, FIELD[stream]) == words and not getattr(got, CUT[stream])


def test_bytes_that_are_no_text_are_replaced_not_raised(tmp_path, run_dir):
    plan = [["write_hex", OUT, "6162fffe636420"], ["write", OUT, VALUE], ["write_hex", ERR, "c3"], ["exit", 3]]
    got = run_cli(program(tmp_path, plan), run_dir=run_dir)
    assert (got.started, got.reached, got.exit_code) == (True, True, 3)
    assert got.stdout == f"ab��cd {PLACEHOLDER}"
    assert got.stderr == "�"


def test_output_beyond_the_cap_does_not_block_the_child(tmp_path, run_dir):
    marker = tmp_path / "ended"
    plan = [["write", OUT, "o"], ["write", ERR, "e"], ["fill", OUT, 1_000_000], ["fill", ERR, 1_000_000],
            ["fill", OUT, 300_000], ["mark", str(marker)]]
    started = time.monotonic()
    got = run_cli(program(tmp_path, plan), run_dir=run_dir, timeout=12)
    assert time.monotonic() - started < 10
    assert got.ok and marks(marker) == 1                # it wrote everything and ended by itself
    assert got.stdout == "o" + "." * (OUTPUT_CAP - 1) and got.stdout_cut
    assert got.stderr == "e" + "." * (OUTPUT_CAP - 1) and got.stderr_cut
    # Exactly the cap is not cut.
    got = run_cli(program(tmp_path, [["fill", OUT, OUTPUT_CAP], ["fill", ERR, OUTPUT_CAP - 1]]), run_dir=run_dir)
    assert (len(got.stdout), got.stdout_cut) == (OUTPUT_CAP, False)
    assert (len(got.stderr), got.stderr_cut) == (OUTPUT_CAP - 1, False)
    got = run_cli(program(tmp_path, [["fill", ERR, OUTPUT_CAP + 1]]), run_dir=run_dir)
    assert (len(got.stderr), got.stderr_cut) == (OUTPUT_CAP, True)


# --- ways out other than the child's own exit --------------------------------------------------

def test_the_time_limit_ends_the_group_and_returns(tmp_path, run_dir):
    # A grandchild that stays in the group: both are ended.
    child, grandchild = tmp_path / "child.pid", tmp_path / "grandchild.pid"
    plan = [["pid", str(child)], ["grandchild", {"seconds": 15, "pid": str(grandchild)}],
            ["write", OUT, "working"], ["sleep", 15]]
    began = time.monotonic()
    got = run_cli(program(tmp_path, plan), run_dir=run_dir, timeout=0.7)
    assert time.monotonic() - began < 0.7 + 2
    assert (got.timed_out, got.started, got.reached, got.not_started) == (True, True, True, "")
    assert got.exit_code == -signal.SIGKILL and not got.ok
    assert got.stdout == "working"
    assert reaped(pid_in(child))
    wait_for(lambda: gone(pid_in(grandchild)), "the grandchild in the group to be gone", 2.0)

    # A grandchild that left the group and holds the pipes, while the child itself ended well:
    # the run still returns at the limit, and it is not "ok" although the exit status reads 0.
    other = tmp_path / "other"
    other.mkdir()
    plan = [["pid", str(child)], ["grandchild", {"seconds": 6, "pid": str(grandchild), "leave_group": True}],
            ["write", OUT, RECEIPT]]
    began = time.monotonic()
    got = run_cli(program(other, plan), run_dir=run_dir, timeout=0.7)
    assert 0.7 <= time.monotonic() - began < 0.7 + 2
    assert (got.timed_out, got.started, got.reached, got.exit_code) == (True, True, True, 0)
    assert not got.ok and got.stdout == RECEIPT
    assert reaped(pid_in(child))
    survivor = pid_in(grandchild)
    assert not gone(survivor)                           # nothing outside the group is signalled
    os.kill(survivor, signal.SIGKILL)
    wait_for(lambda: gone(survivor), "the test's own clean-up")

    # The same grandchild with the child itself still running at the limit: the child is ended and
    # collected, and the pipes its grandchild goes on holding are not waited for.
    third = tmp_path / "third"
    third.mkdir()
    plan = [["pid", str(child)], ["grandchild", {"seconds": 6, "pid": str(grandchild), "leave_group": True}],
            ["write", OUT, "working"], ["sleep", 15]]
    began = time.monotonic()
    got = run_cli(program(third, plan), run_dir=run_dir, timeout=0.7)
    assert 0.7 <= time.monotonic() - began < 0.7 + 2
    assert (got.timed_out, got.started, got.reached, got.exit_code) == (True, True, True, -signal.SIGKILL)
    assert not got.ok and got.stdout == "working"
    assert reaped(pid_in(child))
    survivor = pid_in(grandchild)
    assert not gone(survivor)
    os.kill(survivor, signal.SIGKILL)
    wait_for(lambda: gone(survivor), "the test's own clean-up")


def test_output_nobody_was_reading_does_not_hold_up_the_way_out(tmp_path, run_dir, monkeypatch):
    # asyncio stops watching a pipe whose buffer is full, and then never learns that the pipe closed:
    # a way out that waited for the pipes would wait for ever.
    child = tmp_path / "child.pid"
    plan = [["pid", str(child)], ["fill", ERR, 1_000_000], ["fill", OUT, 1_000_000], ["sleep", 15]]

    async def stalls(reader, amount=-1):
        await asyncio.sleep(3600)

    monkeypatch.setattr(asyncio.StreamReader, "read", stalls)
    began = time.monotonic()
    got = run_cli(program(tmp_path, plan), run_dir=run_dir, timeout=1.0)
    monkeypatch.undo()
    assert 1.0 <= time.monotonic() - began < 1.0 + 2
    assert (got.timed_out, got.started, got.reached, got.exit_code) == (True, True, True, -signal.SIGKILL)
    assert (got.stdout, got.stderr) == ("", "") and not got.ok
    assert reaped(pid_in(child))


def test_the_time_limit_covers_the_launch(tmp_path, run_dir, monkeypatch):
    marker, launcher_pid = tmp_path / "ran", tmp_path / "launcher.pid"
    slow = tmp_path / "slow_launcher.py"
    slow.write_text(
        "import os, sys, time\n"
        f"open({str(launcher_pid)!r}, 'w').write(str(os.getpid()))\n"
        "time.sleep(30)\n"
        "os.write(int(sys.argv[2]), b'S')\n"
        "os.execv(sys.argv[4], sys.argv[4:])\n")
    monkeypatch.setattr(cli_run, "LAUNCHER", slow)
    began = time.monotonic()
    got = run_cli(program(tmp_path, [["mark", str(marker)]]), run_dir=run_dir, timeout=0.7)
    assert 0.7 <= time.monotonic() - began < 0.7 + 2
    # Nothing arrived on the note: started (an upload reads "not confirmed"), not reached.
    assert (got.timed_out, got.started, got.reached, got.not_started) == (True, True, False, "")
    assert got.exit_code == -signal.SIGKILL and not got.ok
    assert reaped(pid_in(launcher_pid)) and marks(marker) == 0


def test_a_failure_byte_that_arrived_before_the_time_limit_still_counts(tmp_path, run_dir, monkeypatch):
    lingering = tmp_path / "lingering.py"
    lingering.write_text("import os, sys, time\nos.write(int(sys.argv[2]), b'G')\ntime.sleep(30)\n")
    monkeypatch.setattr(cli_run, "LAUNCHER", lingering)
    got = run_cli(program(tmp_path, []), run_dir=run_dir, timeout=0.7)
    assert (got.timed_out, got.started, got.reached, got.not_started) == (True, False, False, "parent")


def test_a_child_that_closes_stdin_is_read_to_its_end(tmp_path, run_dir, monkeypatch):
    marker = tmp_path / "ran"
    plan = [["close_stdin"], ["mark", str(marker)], ["sleep", 0.3], ["write", OUT, RECEIPT]]
    failed = []
    real = asyncio.StreamWriter.drain

    async def drain(writer):
        try:
            return await real(writer)
        except BaseException as error:
            failed.append(type(error))
            raise

    monkeypatch.setattr(asyncio.StreamWriter, "drain", drain)
    # More than a pipe holds, so the plugin is still writing when the child closes its end.
    got = run_cli(program(tmp_path, plan), run_dir=run_dir, stdin=b"ALLOW_ONCE\n" * 200_000)
    assert failed and set(failed) <= {BrokenPipeError, ConnectionResetError}    # the write did fail
    assert got.ok and got.stdout == RECEIPT and not got.stdout_cut
    assert (got.started, got.reached, got.exit_code, got.timed_out) == (True, True, 0, False)
    assert marks(marker) == 1


def test_nothing_after_the_spawn_becomes_a_refusal(tmp_path, run_dir, monkeypatch):
    real = asyncio.StreamReader.read

    # The read of an output pipe fails once the program's first words are there (so after the mark).
    async def fails_on_words(reader, amount=-1):
        data = await real(reader, amount)
        if data:
            raise OSError("the read failed")
        return data

    child, later = tmp_path / "child.pid", tmp_path / "later"
    plan = [["pid", str(child)], ["write", OUT, "first words"], ["sleep", 1.0], ["mark", str(later)],
            ["sleep", 30]]
    monkeypatch.setattr(asyncio.StreamReader, "read", fails_on_words)
    began = time.monotonic()
    got = run_cli(program(tmp_path, plan), run_dir=run_dir, timeout=20)
    monkeypatch.undo()
    assert time.monotonic() - began < 5
    assert (got.started, got.reached, got.not_started, got.exit_code) == (True, True, "", None)
    assert not got.ok and not got.timed_out
    assert reaped(pid_in(child))                        # ended and collected, not left running
    time.sleep(1.2)
    assert marks(later) == 0

    # The program had printed the whole receipt, more after it, and ended well before the read
    # failed: still no exit status, so the beginning of an output is never taken for a receipt.
    async def fails_at_the_end(reader, amount=-1):
        data = await real(reader, amount)
        if not data:
            raise OSError("the read failed")
        return data

    other = tmp_path / "other"
    other.mkdir()
    plan = [["pid", str(child)], ["write", OUT, RECEIPT], ["write", OUT, "and more"]]
    monkeypatch.setattr(asyncio.StreamReader, "read", fails_at_the_end)
    got = run_cli(program(other, plan), run_dir=run_dir, timeout=20)
    monkeypatch.undo()
    assert (got.started, got.reached, got.not_started, got.exit_code) == (True, True, "", None)
    assert not got.ok and got.stdout.startswith(RECEIPT)
    assert reaped(pid_in(child))


async def noted_run(came_out, child, prog, run_dir, timeout):
    """`run`, with a note of what came out of it and of what was true at that very moment: whether
    the child was ended and collected, and how many descriptors of the run were still held."""
    before = open_descriptors()
    try:
        await cli_run.run(prog, "create_file", {}, token=Token(), run_dir=run_dir, timeout=timeout)
    except BaseException as error:
        came_out.append((type(error), error.args, reaped(pid_in(child)), open_descriptors() - before))
        raise
    came_out.append("returned")


@pytest.mark.parametrize("how", ["a task cancelled once", "a cancel scope"])
def test_cancelling_the_wait_ends_the_child(tmp_path, run_dir, how):
    # asyncio's own cancel arrives once. A cancel scope (anyio's, which the MCP SDK ends a request
    # with) cancels again at every wait for as long as the scope is not left: the way out has to
    # get to its end all the same.
    child, started, later = tmp_path / "child.pid", tmp_path / "started", tmp_path / "later"
    plan = [["pid", str(child)], ["mark", str(started)], ["sleep", 1.0], ["mark", str(later)], ["sleep", 30]]
    prog = program(tmp_path, plan)
    came_out = []

    async def once():
        waiting = asyncio.ensure_future(noted_run(came_out, child, prog, run_dir, 60))
        while not started.exists() and not waiting.done():
            await asyncio.sleep(0.01)
        waiting.cancel()
        with pytest.raises(asyncio.CancelledError):
            await waiting
        assert waiting.cancelled()                      # the cancellation reached the caller

    async def scope():
        async def cancel_when_started(scope):
            while not started.exists():
                await anyio.sleep(0.01)
            scope.cancel()

        async with anyio.create_task_group() as group:
            with anyio.CancelScope() as scope:
                group.start_soon(cancel_when_started, scope)
                await noted_run(came_out, child, prog, run_dir, 60)
        assert scope.cancelled_caught                   # the cancellation reached the scope

    run_async(once if how == "a task cancelled once" else scope)
    assert [(kind, *then) for kind, _, *then in came_out] == [(asyncio.CancelledError, True, 0)]
    time.sleep(1.2)
    assert marks(started) == 1 and marks(later) == 0


@pytest.mark.parametrize("first", ["the time limit", "a cancellation"])
def test_a_cancellation_while_the_child_is_being_ended(tmp_path, run_dir, monkeypatch, first):
    # The ending is made to last, so that a cancellation arrives in the middle of it. It is still
    # done once and to its end, and the first cancellation is the one that comes out of `run`.
    child, started = tmp_path / "child.pid", tmp_path / "started"
    prog = program(tmp_path, [["pid", str(child)], ["mark", str(started)], ["sleep", 30]])
    ends, came_out = [], []
    end = cli_run._end

    async def a_long_ending(process, watched):
        ends.append("begun")
        await end(process, watched)
        await asyncio.sleep(0.3)
        ends.append("done")

    monkeypatch.setattr(cli_run, "_end", a_long_ending)

    async def go():
        limit = 1.0 if first == "the time limit" else 60
        waiting = asyncio.ensure_future(noted_run(came_out, child, prog, run_dir, limit))
        while not started.exists() and not waiting.done():
            await asyncio.sleep(0.01)
        if first == "a cancellation":
            waiting.cancel("the first")
        while not ends and not waiting.done():
            await asyncio.sleep(0.01)
        assert ends == ["begun"]
        waiting.cancel("during the ending")
        with pytest.raises(asyncio.CancelledError):
            await waiting

    run_async(go)
    assert ends == ["begun", "done"]
    said = ("the first",) if first == "a cancellation" else ("during the ending",)
    assert came_out == [(asyncio.CancelledError, said, True, 0)]


PARENT = """
import asyncio, sys
sys.path.insert(0, sys.argv[1])
from pathlib import Path
import cli_run

class Token:
    def reveal(self):
        return "ya29.helper"
    def scrub(self, text):
        return text

asyncio.run(cli_run.run(Path(sys.argv[2]), "create_file", {}, token=Token(), run_dir=Path(sys.argv[3]), timeout=60))
"""


def test_the_child_dies_with_its_parent(tmp_path, run_dir):
    child = tmp_path / "child.pid"
    prog = program(tmp_path, [["pid", str(child)], ["sleep", 30]])
    plugin = subprocess.Popen([sys.executable, "-c", PARENT, str(SERVER), str(prog), str(run_dir)])
    standin = None
    try:
        standin = pid_in(child)
        assert not gone(standin)
        plugin.kill()                                   # no clean-up of the plugin's own can run
        plugin.wait()
        wait_for(lambda: gone(standin), "the child to end with its parent", 2.0)
    finally:
        plugin.kill()
        plugin.wait()
        if standin is not None and not gone(standin):
            os.kill(standin, signal.SIGKILL)            # the test's own clean-up, when the check failed


# A plugin that starts the launcher as `run` does and then only waits: python -c, with the wrapped
# launcher, the two descriptors and the program as its arguments.
PLUGIN_THAT_WAITS = """
import os, subprocess, sys, time
wrap, launcher, note, go, program = sys.argv[1:6]
subprocess.Popen([sys.executable, "-I", "-S", "-c", wrap, launcher, str(os.getpid()), note, go, program],
                 pass_fds=(int(note), int(go)), stdin=subprocess.DEVNULL,
                 env=dict.fromkeys(("GWSCLI_TELEMETRY_ENABLED", "HOME", "XDG_CONFIG_HOME", "TMPDIR"), "x"))
time.sleep(60)
"""


def test_a_plugin_that_dies_as_the_launcher_looks_at_it_starts_no_program(tmp_path):
    # The order of the launcher's two steps. The parent-death signal is not sent for a death that
    # already happened, so the look at the parent covers a plugin that died before the signal was
    # set; a plugin that dies at the look, or after it, must then be covered by the signal. Here
    # the plugin is killed at that very look, which still sees it alive and gets its go. With the
    # signal set first the launcher dies with it. With the look first nothing would end the
    # launcher: it would become the program, for a plugin that is gone.
    marker, launcher_pid = tmp_path / "ran", tmp_path / "launcher.pid"
    prog = program(tmp_path, [["mark", str(marker)]])
    wrap = ("import os, signal, time\n"
            f"open({str(launcher_pid)!r}, 'w').write(str(os.getpid()))\n"
            "look = os.getppid\n"
            "def the_plugin_dies_at_the_look():\n"
            "    parent = look()\n"
            "    os.kill(parent, signal.SIGKILL)\n"
            "    end = time.monotonic() + 5\n"
            "    while look() == parent and time.monotonic() < end:\n"
            "        time.sleep(0.01)\n"
            "    return parent\n"
            "os.getppid = the_plugin_dies_at_the_look\n"
            "import runpy, sys\nsys.argv = sys.argv[1:]\nrunpy.run_path(sys.argv[0], run_name='__main__')\n")
    note_r, note_w = os.pipe()
    go_r, go_w = os.pipe()
    mine = [note_r, note_w, go_r, go_w]
    plugin = child = None
    try:
        os.write(go_w, b"1")                            # the plugin's go is there before the look
        plugin = subprocess.Popen([sys.executable, "-c", PLUGIN_THAT_WAITS, wrap, str(cli_run.LAUNCHER),
                                   str(note_w), str(go_r), str(prog)], pass_fds=(note_w, go_r))
        for fd in (note_w, go_r, go_w):
            mine.remove(fd)
            os.close(fd)
        assert plugin.wait(timeout=20) == -signal.SIGKILL       # ended by the launcher's look
        child = pid_in(launcher_pid)
        wait_for(lambda: gone(child), "the launcher to end with the plugin", 8.0)
        assert marks(marker) == 0                       # the program never ran
        assert os.read(note_r, 16) == b""               # and the launcher never said it was next
    finally:
        for fd in mine:
            os.close(fd)
        if plugin is not None:
            plugin.kill()
            plugin.wait()
        if child is not None and not gone(child):
            os.kill(child, signal.SIGKILL)              # the test's own clean-up, when the check failed


# --- run folders -------------------------------------------------------------------------------

def test_a_run_folder_is_private_and_removed(tmp_path, monkeypatch):
    dirs = RunDirs(tmp_path)
    with dirs.new() as folder:
        assert folder.parent == tmp_path / "runs" and folder.is_dir()
        assert stat.S_IMODE(folder.stat().st_mode) == 0o700
        (folder / "upload").write_bytes(b"bytes")
        (folder / "deep" / "er").mkdir(parents=True)
        (folder / "deep" / "er" / "log").write_text("the program's log")
        # A second transfer in the same process does not wait for the first.
        second = []

        def another():
            with dirs.new() as other:
                second.append(other)
                assert other.is_dir() and other != folder

        thread = threading.Thread(target=another, daemon=True)
        thread.start()
        thread.join(10)
        assert not thread.is_alive() and len(second) == 1 and not second[0].exists()
        # A sweep by this very session leaves its own live folder.
        assert dirs.sweep() == (1, []) and folder.is_dir()
    assert not folder.exists()
    assert sorted(p.name for p in (tmp_path / "runs").iterdir()) == ["common.lock"]

    # Removed whatever happened inside.
    with pytest.raises(KeyError):
        with dirs.new() as folder:
            (folder / "download").write_bytes(b"x")
            raise KeyError("the transfer failed")
    assert not folder.exists()

    # Leaving never raises for the folder, so it cannot change the outcome of what ran inside:
    # one that is already gone, and one that cannot be removed (left for the sweep).
    with dirs.new() as folder:
        shutil.rmtree(folder)
    real = shutil.rmtree

    def cannot(path, *args, **kwargs):
        if kwargs.get("ignore_errors") or (args and args[0]):
            return None
        raise PermissionError(errno.EACCES, "cannot remove", str(path))

    monkeypatch.setattr(shutil, "rmtree", cannot)
    with dirs.new() as folder:
        (folder / "download").write_bytes(b"x")
    monkeypatch.setattr(shutil, "rmtree", real)
    assert folder.is_dir()
    assert dirs.sweep() == (0, []) and not folder.exists()


HOLDER = """
import fcntl, os, subprocess, sys, time
sys.path.insert(0, sys.argv[1])
from pathlib import Path
import cli_run

data, flags, how = Path(sys.argv[2]), Path(sys.argv[3]), sys.argv[4]

def wait(name):
    while not (flags / name).exists():
        time.sleep(0.01)

if how == "made":           # held just after making the folder
    import tempfile
    make = tempfile.mkdtemp
    def mkdtemp(*args, **kwargs):
        made = make(*args, **kwargs)
        (flags / "made").touch()
        wait("lock")
        return made
    tempfile.mkdtemp = mkdtemp
if how == "locking":        # held just before locking it
    real = fcntl.flock
    def flock(fd, operation):
        if os.path.isdir(f"/proc/self/fd/{fd}"):
            (flags / "made").touch()
            wait("lock")
        return real(fd, operation)
    fcntl.flock = flock
if how == "child":          # with a child of its own, which no sweep may signal
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
    (flags / "child.pid").write_text(str(child.pid))
with cli_run.RunDirs(data).new() as folder:
    (flags / f"{how}.inside").write_text(str(folder))
    wait("leave")
    (folder / "file").write_text("still usable")
    (flags / f"{how}.usable").write_text(str(folder.is_dir()))
if how == "child":
    child.kill()
    child.wait()
"""
SWEEPER = """
import sys
sys.path.insert(0, sys.argv[1])
from pathlib import Path
import cli_run
left, stuck = cli_run.RunDirs(Path(sys.argv[2])).sweep()
(Path(sys.argv[3]) / "swept").write_text(f"{left} {stuck}")
"""


def folders(data: Path) -> list[Path]:
    runs = data / "runs"
    return sorted(p for p in runs.iterdir() if p.is_dir()) if runs.is_dir() else []


@pytest.mark.parametrize("held", ["made", "locking"])
def test_the_sweep_never_meets_a_folder_not_locked_yet(tmp_path, held):
    # The helper is held inside new(), with its folder made and not locked yet: at either end of that moment.
    data, flags = tmp_path / "data", tmp_path / "flags"
    flags.mkdir()
    holder = subprocess.Popen([sys.executable, "-c", HOLDER, str(SERVER), str(data), str(flags), held])
    sweeper = None
    try:
        wait_for((flags / "made").exists, "the helper to make its folder")
        folder, = folders(data)                         # made, and not locked yet
        sweeper = subprocess.Popen([sys.executable, "-c", SWEEPER, str(SERVER), str(data), str(flags)])
        time.sleep(0.7)
        assert sweeper.poll() is None and not (flags / "swept").exists()    # it waits for the common lock
        assert folder.is_dir()
        (flags / "lock").touch()                        # the helper goes on: locks the folder, lets go
        assert sweeper.wait(timeout=20) == 0
        assert (flags / "swept").read_text() == "1 []"  # one folder, left: its session holds it
        wait_for((flags / f"{held}.inside").exists, "the helper to be inside its folder")
        assert folder.is_dir()
        (flags / "leave").touch()
        assert holder.wait(timeout=20) == 0
        assert (flags / f"{held}.usable").read_text() == "True"     # usable until its context exited
        assert folders(data) == []
    finally:
        for process in (holder, sweeper):
            if process is not None:
                process.kill()
                process.wait()


def test_the_sweep_leaves_a_live_sessions_folder(tmp_path):
    data, flags = tmp_path / "data", tmp_path / "flags"
    flags.mkdir()
    alive = subprocess.Popen([sys.executable, "-c", HOLDER, str(SERVER), str(data), str(flags), "child"])
    killed = subprocess.Popen([sys.executable, "-c", HOLDER, str(SERVER), str(data), str(flags), "plain"])
    try:
        wait_for(lambda: (flags / "child.inside").exists() and (flags / "plain.inside").exists(),
                 "both sessions to be inside their folders")
        live, dead = Path((flags / "child.inside").read_text()), Path((flags / "plain.inside").read_text())
        (dead / "half-a-download").write_bytes(b"x" * 1000)
        killed.kill()                                   # its lock goes with it; its folder stays
        killed.wait()
        assert folders(data) == sorted([live, dead])
        assert RunDirs(data).sweep() == (1, [])         # one left: the live session's
        assert folders(data) == [live]
        # Nothing was signalled: the session and its child are still running.
        child = int((flags / "child.pid").read_text())
        assert alive.poll() is None and not gone(child)
        (flags / "leave").touch()
        assert alive.wait(timeout=20) == 0
        assert (flags / "child.usable").read_text() == "True"
        assert folders(data) == []
        assert RunDirs(data).sweep() == (0, [])
    finally:
        for process in (alive, killed):
            process.kill()
            process.wait()
    # A data folder with no runs yet: nothing to sweep, and no error.
    assert RunDirs(tmp_path / "fresh").sweep() == (0, [])


def test_the_sweep_names_a_folder_nobody_holds_that_will_not_go(tmp_path):
    """What a session that is gone left and the system will not delete is still on disk after the sweep. It
    is not a live session's, so it is not counted with those: it is named, with the system's words."""
    assert os.geteuid() != 0, "a folder's mode does not stop the superuser"
    dirs = RunDirs(tmp_path)
    runs = tmp_path / "runs"
    with dirs.new():
        pass
    plain, closed, mixed, unreadable = (runs / name for name in ("a-plain", "b-closed", "c-mixed", "d-unreadable"))
    for folder in (plain, closed, unreadable):
        folder.mkdir()
        (folder / "upload").write_bytes(b"staged")
    # Two parts, each with something that goes and something that does not. In whatever order the system
    # lists them, a removal that stopped at its first failure would leave the second part's upload.
    parts = [mixed / "one", mixed / "two"]
    for part in parts:
        (part / "deep").mkdir(parents=True)
        (part / "deep" / "log").write_text("the program's log")
        (part / "upload").write_bytes(b"staged")
    locked = [closed, unreadable, *(part / "deep" for part in parts)]
    closed.chmod(0o500)                 # nothing in it can be removed
    for part in parts:
        (part / "deep").chmod(0o500)    # a part of it cannot
    unreadable.chmod(0o000)             # it cannot even be opened
    stuck = ["runs/b-closed (Permission denied)", "runs/c-mixed (Permission denied)",
             "runs/d-unreadable (Permission denied)"]
    try:
        with dirs.new() as live:
            # In a thread, so that a sweep that had to wait for this session's own folder fails here.
            swept = []
            thread = threading.Thread(target=lambda: swept.append(dirs.sweep()), daemon=True)
            thread.start()
            thread.join(10)
            assert swept == [(1, stuck)]
            assert live.is_dir()
        # As much as goes has gone; the rest is as it was.
        assert not plain.exists() and (closed / "upload").read_bytes() == b"staged"
        assert [(part / "upload").exists() for part in parts] == [False, False]
        assert all((part / "deep" / "log").exists() for part in parts)
        assert dirs.sweep() == (0, stuck)               # and it is named at every sweep, for as long as it stays
        assert str(tmp_path) not in "".join(stuck)      # never a path
    finally:
        for folder in locked:
            folder.chmod(0o700)
    assert dirs.sweep() == (0, []) and sorted(p.name for p in runs.iterdir()) == ["common.lock"]


def test_a_folder_its_session_removed_while_the_sweep_passed_is_not_named(tmp_path, monkeypatch):
    """A transfer removes its own folder outside the common lock. One that is gone by the time the sweep
    comes to it was not left behind, and nothing kept it."""
    dirs = RunDirs(tmp_path)
    with dirs.new():
        pass
    folder = tmp_path / "runs" / "ended-just-now"
    folder.mkdir()
    opened = os.open

    def removed_first(path, flags, *more, **given):
        if Path(path) == folder:
            folder.rmdir()                              # its session, ending
        return opened(path, flags, *more, **given)

    monkeypatch.setattr(cli_run.os, "open", removed_first)
    assert dirs.sweep() == (0, [])
    monkeypatch.undo()
    assert not folder.exists()
