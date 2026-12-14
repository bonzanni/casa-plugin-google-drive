"""The one function that starts a process: Google's CLI, for one transfer (design 6.1, 10).

Nothing else in the plugin starts a process. `run` takes a command from a fixed
set and values that each become one `--flag=value` argument, starts the program
through the plugin's own first lines (`cli_launch.py`), in a group of its own
with an environment of four names, and returns what the run was.

What a run was is the launcher's own word, read from a descriptor of its own,
never the exit status. Nothing the plugin writes holds an argument: no text is
built from an exception, and the token's value is read in one place and removed
from both output streams before anything else sees them.

`RunDirs` makes the private folder of a run and removes it; a folder belongs to
the session that holds its lock.
"""
from __future__ import annotations

import asyncio
import fcntl
import os
import shutil
import signal
import sys
import tempfile
import threading
from asyncio.subprocess import PIPE
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from pathlib import Path
from typing import Iterator

# Absolute: the child starts in the run folder, where a relative path would name nothing.
LAUNCHER = Path(__file__).resolve().with_name("cli_launch.py")

COMMANDS = {
    "create_file": ("drive", "create_file"),
    "upload_file_revision": ("drive", "upload_file_revision"),
    "download_file_content": ("drive", "download_file_content"),
    "version": ("version",),
}
ID_FLAGS = {"fileId", "parentId", "revisionId"}
MIME_FLAGS = {"contentMimeType", "exportMimeType"}
OUTPUT_CAP = 65_536

_CHUNK = 65_536


class Refused(ValueError):
    """A value `run` does not take, or a loop it does not run on. Raised before anything starts;
    its text names the flag, never a value."""


@dataclass(frozen=True)
class CliRun:
    started: bool               # false only on proof: a failure byte of the launcher, or a spawn call that raised
    exit_code: int | None       # negative for a signal; None when the plugin's own reading failed
    stdout: str
    stderr: str
    stdout_cut: bool            # by the cap, or by the ending dropped as a possible part of the token
    stderr_cut: bool
    timed_out: bool
    reached: bool               # the launcher's mark: the program took the process over
    not_started: str            # "" | "exec" (says something about the build) | "parent" | "launch"; and
                                # "changed", which file_bytes gives a build whose file changed: no run was made

    @property
    def ok(self) -> bool:
        """The only thing a caller takes for a run that ended well."""
        return self.reached and not self.timed_out and self.exit_code == 0


def assert_main_thread() -> None:
    """The parent-death signal follows the thread that started the child, so that thread must
    live as long as the plugin."""
    if threading.current_thread() is not threading.main_thread():
        raise RuntimeError("Google's file-transfer program is started from the main thread only")


async def run(program: Path, command: str, flags: dict[str, str], *, token, run_dir: Path,
              stdin: bytes = b"", timeout: float = 600.0) -> CliRun:
    """Run one command of the CLI and say what the run was.

    Raises `Refused` before anything starts, for a value it does not take and on an event loop
    in debug mode. Once the spawn call
    has returned it returns a `CliRun` or passes on a cancellation, and nothing else; every way
    out other than the child's own exit ends the child's group and reaps it first.
    """
    assert_main_thread()
    loop = asyncio.get_running_loop()
    if loop.get_debug():
        # In debug mode the loop logs the callbacks it runs with their arguments, and those of
        # asyncio's own pipe reader are what the program printed, before any of it is scrubbed.
        raise Refused("Google's file-transfer program is not run on an event loop in debug mode.")
    arguments = _arguments(command, flags, token is not None)
    secret = None
    if token is not None:
        secret = token.reveal()                     # the one place the value is read
        arguments.append(f"--oauth_token={secret}")
    deadline = loop.time() + timeout                # one limit, from the spawn on
    folder = str(run_dir)

    out, err = _Kept(), _Kept()
    mine: list[int] = []                            # this side's descriptors that are still open
    process = None
    watched: list[asyncio.Future] = []
    ending = None
    failed = timed_out = False
    try:
        try:
            note_r, note_w = _pipe(mine)
            go_r, go_w = _pipe(mine)
            process = await asyncio.create_subprocess_exec(
                sys.executable, "-I", "-S", str(LAUNCHER), str(os.getpid()), str(note_w), str(go_r),
                str(program), *arguments,
                stdin=PIPE, stdout=PIPE, stderr=PIPE, pass_fds=(note_w, go_r), start_new_session=True,
                cwd=run_dir,
                env={"GWSCLI_TELEMETRY_ENABLED": "false", "HOME": folder, "XDG_CONFIG_HOME": folder,
                     "TMPDIR": folder})
        except Exception:
            # Whatever it raised, nothing was started: a child that already exists finds its go
            # pipe closed and never becomes the program. No text is made of the exception.
            return CliRun(started=False, exit_code=None, stdout="", stderr="", stdout_cut=False,
                          stderr_cut=False, timed_out=False, reached=False, not_started="launch")
        try:
            # Only now does the plugin hold the child, and can end and reap what it lets start.
            os.write(go_w, b"1")
            for fd in (note_w, go_r, go_w):
                _close(mine, fd)
            watched = [
                asyncio.ensure_future(_send(process.stdin, stdin)),
                asyncio.ensure_future(_keep(process.stdout, out)),
                asyncio.ensure_future(_keep(process.stderr, err)),
                asyncio.ensure_future(process.wait()),
            ]
            # The run is over when the child has exited and both outputs are read to their ends;
            # or at the first thing that fails; or at the limit.
            done, waiting = await asyncio.wait(watched, timeout=max(0.0, deadline - loop.time()),
                                               return_when=asyncio.FIRST_EXCEPTION)
            for finished in done:
                finished.result()
            timed_out = bool(waiting)
        except Exception:
            failed, timed_out = True, False         # the plugin's own reading or writing
        if failed or timed_out:
            ending = asyncio.ensure_future(_end(process, watched))
            await _through(ending)
        # The child is gone, whichever way: its end of the note is closed, so this is all of it.
        started, reached, not_started = _note_says(_all_of(note_r))
    except BaseException:
        # A cancellation, most of all: the child does not go on after the plugin stopped waiting.
        if process is not None:
            ending = ending or asyncio.ensure_future(_end(process, watched))
            with suppress(asyncio.CancelledError):
                await _through(ending)              # what is raised is what came first
        raise
    finally:
        for fd in mine:
            with suppress(OSError):
                os.close(fd)

    stdout, stdout_cut = _shown(out, token, secret)
    stderr, stderr_cut = _shown(err, token, secret)
    return CliRun(started=started, exit_code=None if failed else process.returncode, stdout=stdout,
                  stderr=stderr, stdout_cut=stdout_cut, stderr_cut=stderr_cut, timed_out=timed_out,
                  reached=reached, not_started=not_started)


def _arguments(command: str, flags: dict[str, str], has_token: bool) -> list[str]:
    if command not in COMMANDS:
        raise Refused("Google's file-transfer program is run for its four fixed commands only.")
    if has_token == (command == "version"):
        raise Refused("An access token goes to a transfer and never to the version command.")
    for name, value in flags.items():
        if "\0" in value:
            raise Refused(f"The value given for {name} holds a NUL character.")
        if name in ID_FLAGS | MIME_FLAGS and (not value or value.startswith("-")):
            raise Refused(f"The value given for {name} is empty or begins with '-'.")
    return [*COMMANDS[command], *(f"--{name}={value}" for name, value in flags.items())]


def _pipe(mine: list[int]) -> tuple[int, int]:
    ends = os.pipe()
    mine.extend(ends)
    return ends


def _close(mine: list[int], fd: int) -> None:
    mine.remove(fd)
    os.close(fd)


class _Kept:
    """The first OUTPUT_CAP bytes of a stream, and whether there were more."""

    def __init__(self) -> None:
        self.data = bytearray()
        self.cut = False


async def _keep(reader: asyncio.StreamReader, kept: _Kept) -> None:
    # Everything is read, so the child never waits on a full pipe; the rest is dropped.
    while chunk := await reader.read(_CHUNK):
        room = OUTPUT_CAP - len(kept.data)
        kept.data += chunk[:room]
        kept.cut = kept.cut or len(chunk) > room


async def _send(writer: asyncio.StreamWriter, data: bytes) -> None:
    # A child that closed its end is not reading: the run goes on to its exit all the same.
    with suppress(BrokenPipeError, ConnectionResetError):
        if data:
            writer.write(data)
            await writer.drain()
    writer.close()
    with suppress(BrokenPipeError, ConnectionResetError):
        await writer.wait_closed()


def _all_of(fd: int) -> bytes:
    """The launcher's note, once the child is gone: what it wrote, to the end. It never waits."""
    note = b""
    with suppress(OSError):
        os.set_blocking(fd, False)
        while data := os.read(fd, 16):
            note += data
    return note


async def _end(process: asyncio.subprocess.Process, watched: list[asyncio.Future]) -> None:
    """End the child's whole group, reap the child, and stop reading without waiting for the
    pipes to close: something that left the group could hold them open."""
    with suppress(ProcessLookupError):
        os.killpg(process.pid, signal.SIGKILL)      # its own session: the group's id is its pid
    for waiting in watched:
        waiting.cancel()
    await asyncio.gather(*watched, return_exceptions=True)
    # Reaped by the loop's own watcher, a moment after the kill. Not `process.wait()`: on this
    # Python it returns only once the pipes have closed as well, and a pipe held outside the
    # group, or one whose buffer filled up unread, may never close.
    while process.returncode is None:
        await asyncio.sleep(0.005)
    transport = getattr(process, "_transport", None)    # asyncio offers no public way to close the pipes
    if transport is not None:
        transport.close()
        await asyncio.sleep(0)                      # let the pipes' descriptors be closed now


async def _through(ending: asyncio.Future) -> None:
    """Wait for the ending to its end, then pass on the first cancellation that came meanwhile.

    The ending is a task of its own, started once for a run, because a cancel scope (anyio's, which
    the MCP SDK ends a request with) cancels its task again at every wait until the scope is left:
    awaited directly, the ending would stop at its first wait, with the child not yet reaped and
    the pipes still open."""
    first = None
    while not ending.done():
        try:
            await asyncio.shield(ending)
        except asyncio.CancelledError as cancelled:
            first = first or cancelled
    if first is not None:
        raise first


def _note_says(note: bytes) -> tuple[bool, bool, str]:
    """(started, reached, not_started) from the launcher's note, read to its end."""
    failure = {b"X": "exec", b"G": "parent", b"L": "launch"}.get(note[-1:])
    if failure is not None:
        return False, False, failure        # proven: the program did not run
    if note == b"S":
        return True, True, ""               # proven: the program took the process over
    return True, False, ""                  # no word at all: each rule takes the side that cannot hurt


def _shown(kept: _Kept, token, secret: str | None) -> tuple[str, bool]:
    """A kept stream as text nothing of the token is left in, and whether it reads as cut."""
    text = bytes(kept.data).decode("utf-8", errors="replace")
    if token is None:
        return text, kept.cut
    # Whole values first, over the whole text at once: a value that came in two reads is one value
    # here, and a value whose last character is also its first must not lose that character below.
    text = token.scrub(text)
    # Then, always, the longest ending that is a beginning of the value: one the cap cut through,
    # or one the program was still writing when the run was ended.
    for length in range(min(len(secret) - 1, len(text)), 0, -1):
        if text.endswith(secret[:length]):
            return text[:-length], True     # no longer what the program printed: never a receipt
    return text, kept.cut


def _removed(folder: Path) -> str | None:
    """Remove a folder, as much of it as goes. None once it is gone; else the system's words for
    what kept the rest of it."""
    shutil.rmtree(folder, ignore_errors=True)
    try:
        shutil.rmtree(folder)           # for its words only: what is still there did not go a line ago
    except FileNotFoundError:
        return None
    except OSError as error:
        return error.strerror or type(error).__name__
    return None


class RunDirs:
    """The private folders of runs, `<data_dir>/runs/<random>/`. Sessions share the data folder;
    a folder belongs to the session that holds its lock, which the system releases when that
    process ends. Nothing is ever signalled."""

    def __init__(self, data_dir: Path):
        self._runs = Path(data_dir) / "runs"

    @contextmanager
    def new(self) -> Iterator[Path]:
        """A new folder (mode 0700), locked by this session from its making to its removal."""
        with self._common_lock():
            # Made and locked under the common lock, so no sweep meets it before it is locked.
            folder = Path(tempfile.mkdtemp(dir=self._runs))
            lock = os.open(folder, os.O_RDONLY | os.O_DIRECTORY)
            fcntl.flock(lock, fcntl.LOCK_EX)
        # The common lock is released here: only the folder's own is held while the transfer runs.
        try:
            yield folder
        finally:
            # Never raising: leaving cannot change the outcome of what ran inside. What could
            # not be removed is left for the sweep.
            shutil.rmtree(folder, ignore_errors=True)
            os.close(lock)

    def sweep(self) -> tuple[int, list[str]]:
        """Remove every folder whose lock can be taken without waiting: what a session that is
        gone left behind. Returns how many were left, each held by a live session, and the folders
        nobody holds that are still there, each as `runs/<name> (<the system's words>)`."""
        left, stuck = 0, []
        with self._common_lock():
            for folder in sorted(self._runs.iterdir()):
                if not folder.is_dir():
                    continue
                try:
                    lock = os.open(folder, os.O_RDONLY | os.O_DIRECTORY)
                except FileNotFoundError:
                    continue                    # its session removed it a moment ago
                except OSError as error:
                    stuck.append(self._named(folder, error.strerror or type(error).__name__))
                    continue
                try:
                    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except OSError:
                    left += 1
                else:
                    kept_by = _removed(folder)
                    if kept_by is not None:
                        stuck.append(self._named(folder, kept_by))
                finally:
                    os.close(lock)
        return left, stuck

    def _named(self, folder: Path, why: str) -> str:
        return f"{self._runs.name}/{folder.name} ({why})"

    @contextmanager
    def _common_lock(self) -> Iterator[None]:
        """Held only for the moment a folder is made or a sweep passes."""
        self._runs.mkdir(parents=True, exist_ok=True)
        fd = os.open(self._runs / "common.lock", os.O_RDWR | os.O_CREAT, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            yield
        finally:
            os.close(fd)
