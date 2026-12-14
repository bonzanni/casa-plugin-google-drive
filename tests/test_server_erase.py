"""The two erase tools: the library's erase, with the plugin's own clean-up of `cli/` and `runs/` just before
its walk (which keeps both folders whole).

The sign-in is the library's (`served`); the builds and the run folders are the server's, on the world's data
folder. Other sessions are real processes that hold or wait for a real lock. What is checked is what is left
in the data folder, the text the erase returns, whether a lock still excludes, and when a transfer of the
erasing session is ended.
"""
import asyncio
import errno
import hashlib
import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest
from casa_google_signin import NotConnected

import cli_builds
import file_bytes
import server
from builds_standin import Source, wait_for
from cli_builds import FETCH_FAILED, NOT_FETCHED, Build, Builds, NoBuild
from cli_run import RunDirs
from drive_config import CONFIG
from file_bytes import Downloaded, FileBytes, check_start
from helpers import run
from outcomes import Outcome
from test_file_bytes import BUILD, ERR, FACTS, NOTES, OUT, PLATFORM, SIX, VERSION, SignIn, serves, standin

T = CONFIG.texts
SHA = hashlib.sha256(BUILD).hexdigest()
OTHER_SHA = hashlib.sha256(b"a build this release does not list").hexdigest()
# What the library's walk keeps of the data folder, and the plugin's two folders, which it keeps whole.
KEPT = {"collect.lock", "sign_in_epoch", "cli", "runs"}

# Another session, as a process of its own: it takes the lock on `path` (a lock file, or a run folder as
# RunDirs locks it), waiting for it if it must; says so in `held`, with the inode it locked; and keeps it until
# `release` exists.
_LOCKER = """
import fcntl, os, sys, time
path, kind, held, release = sys.argv[1:]
if kind == "folder":
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
else:
    fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
fcntl.flock(fd, fcntl.LOCK_EX)
with open(held + ".part", "w") as out:
    out.write(str(os.fstat(fd).st_ino))
os.rename(held + ".part", held)
deadline = time.monotonic() + 60
while not os.path.exists(release) and time.monotonic() < deadline:
    time.sleep(0.01)
"""


class Session:
    """Another session that holds, or waits for, the lock on `path`."""

    def __init__(self, path: Path, kind: str, notes: Path, name: str):
        self._held = notes / f"{name}.held"
        self._release = notes / f"{name}.release"
        self.process = subprocess.Popen([sys.executable, "-I", "-S", "-c", _LOCKER, str(path), kind,
                                         str(self._held), str(self._release)])

    def holds(self) -> bool:
        return self._held.exists()

    def wait_until_it_holds(self) -> None:
        wait_for(self.holds, "the other session to take its lock")

    def locked(self) -> int:
        """The inode of the file it locked."""
        return int(self._held.read_text())

    def release(self) -> None:
        self._release.touch()
        self.process.wait(30)

    def end(self) -> None:
        if self.process.poll() is None:
            self.process.kill()
            self.process.wait(30)


@pytest.fixture
def sessions(tmp_path):
    """Starts other sessions; whatever is still running at the end is ended."""
    notes = tmp_path / "sessions"
    notes.mkdir()
    started: list[Session] = []

    def start(path: Path, kind: str = "file") -> Session:
        session = Session(path, kind, notes, f"s{len(started)}")
        started.append(session)
        return session
    yield start
    for session in started:
        session.end()


@pytest.fixture
def data(served, monkeypatch) -> Path:
    """The world's data folder, with the server's builds over a table that lists the stand-in build."""
    monkeypatch.setattr(server, "_builds", Builds(served.dir, table={PLATFORM: {SHA: "9.9.9"}}, platform=PLATFORM))
    return served.dir


def put_the_cli(data: Path) -> Path:
    """What a data folder holds after fetches: a listed build, an unlisted one, a note of each kind and a
    partial download. Returns the listed build's path."""
    cli = data / "cli"
    cli.mkdir(exist_ok=True)
    program = cli / f"gwscli-{SHA}"
    program.write_bytes(BUILD)
    program.chmod(0o700)
    (cli / f"gwscli-{OTHER_SHA}").write_bytes(b"a build this release does not list")
    (cli / f"nostart-{SHA}.json").write_text('{"detail": "noted by the test"}')
    (cli / f"unlisted-0123456789abcdef-{PLATFORM}.json").write_text('{"sha256": "%s"}' % OTHER_SHA)
    (cli / "fetch-11673751-0a1b2c3d4e5f6a7b.part").write_bytes(b"the first bytes of a download")
    return program


def run_folder(data: Path, name: str) -> Path:
    """A run's folder with a file staged in it, as a transfer leaves it while it runs."""
    folder = data / "runs" / name
    folder.mkdir(parents=True)
    (folder / "upload").write_bytes(SIX)
    return folder


def listing(folder: Path) -> set[str]:
    return {path.name for path in folder.iterdir()}


def erased(tool: str) -> dict:
    return json.loads(run(getattr(server, tool)))


def in_background(tool: str) -> tuple[threading.Thread, list]:
    """The erase, called as Casa calls it, in a thread of its own so the test can act meanwhile."""
    got: list = []
    thread = threading.Thread(target=lambda: got.append(erased(tool)), daemon=True)
    thread.start()
    return thread, got


# ── The full erase ────────────────────────────────────────────────────────────────────────────────

def test_the_full_erase_removes_the_cli_and_the_sign_in(data, sessions, leak_guard):
    put_the_cli(data)
    run_folder(data, "abandoned")
    live = run_folder(data, "live")
    transfer = sessions(live, "folder")             # a transfer of another session, running
    transfer.wait_until_it_holds()
    token = server._signin.access_token()
    leak_guard.remember(token.reveal())

    result = erased("erase_google_drive")
    leak_guard.check(json.dumps(result))
    assert result == {"erasure": "complete", "report": result["report"], "left": server.RUN_LEFT}
    assert result["report"].startswith(T.erase_done)
    assert server.RUN_LEFT == ("A file transfer of another session was still running. Its temporary folder is"
                               " removed when it ends.")
    assert listing(data) <= KEPT and {"cli", "runs"} <= listing(data)
    assert listing(data / "cli") == {"fetch.lock"}
    assert listing(data / "runs") == {"common.lock", "live"}
    assert listing(live) == {"upload"} and (live / "upload").read_bytes() == SIX
    with pytest.raises(NotConnected):
        server._signin.require()

    # Once that transfer has ended, the next full erase leaves nothing of it, and says nothing of one.
    transfer.release()
    again = erased("erase_google_drive")
    assert again["erasure"] == "complete" and "left" not in again
    assert listing(data / "runs") == {"common.lock"} and listing(data / "cli") == {"fetch.lock"}


def test_after_the_full_erase_the_next_transfer_fetches_and_hashes_anew(data, fake, leak_guard, monkeypatch):
    """Guard 7: nothing the erase removed is started; the next transfer fetches its build, hashes it and
    starts that."""
    program = put_the_cli(data)
    seen = data.parent / "seen"
    seen.mkdir()
    plan = [["args_add", str(seen / "starts")], ["on", "version", [["write", OUT, VERSION]], serves(NOTES)]]
    source = Source(BUILD)
    builds = Builds(data, table={PLATFORM: {SHA: "9.9.9"}}, platform=PLATFORM, fetch=source)
    monkeypatch.setattr(server, "_builds", builds)
    files = FileBytes(SignIn(leak_guard), fake, builds, server._run_dirs)
    builds.note_started(Build(program, SHA, "9.9.9"))       # this process has seen it start
    Path(f"{program}.plan").write_text(json.dumps(plan))
    assert run(lambda: files.download(FACTS)) == Downloaded(NOTES, "cli", "")
    assert source.fetches == 0

    assert erased("erase_google_drive")["erasure"] == "complete"
    assert not program.exists() and builds.have() == NoBuild(NOT_FETCHED)
    Path(f"{program}.plan").write_text(json.dumps(plan))      # the stand-in's instructions, not a build
    hashed = []
    ready = builds.ready
    monkeypatch.setattr(builds, "ready", lambda build: hashed.append(build.sha256) or ready(build))

    assert run(lambda: files.download(FACTS)) == Downloaded(NOTES, "cli", "")
    assert source.fetches == 1 and hashed == [SHA, SHA]     # hashed before each of its two starts
    assert program.read_bytes() == BUILD
    # The process has forgotten that it saw this build start: the fetched build is asked for its version,
    # with no token, before it carries the transfer.
    starts = [json.loads(line) for line in (seen / "starts").read_text().splitlines()]
    assert [arguments[:2] for arguments in starts] == [["drive", "download_file_content"], ["version"],
                                                       ["drive", "download_file_content"]]
    assert builds.has_started(Build(program, SHA, "9.9.9"))


def test_after_the_full_erase_a_download_that_failed_is_forgotten(data, fake, leak_guard, monkeypatch):
    """Guard 7's other memory: a process whose own download failed fetches again after a full erase."""
    program = data / "cli" / f"gwscli-{SHA}"
    seen = data.parent / "seen"
    seen.mkdir()
    plan = [["args_add", str(seen / "starts")], ["on", "version", [["write", OUT, VERSION]], serves(NOTES)]]
    source = Source(BUILD, declared=len(BUILD) + 1)
    builds = Builds(data, table={PLATFORM: {SHA: "9.9.9"}}, platform=PLATFORM, fetch=source)
    monkeypatch.setattr(server, "_builds", builds)
    files = FileBytes(SignIn(leak_guard), fake, builds, server._run_dirs)
    assert builds.ensure() == NoBuild(FETCH_FAILED) and builds.ensure() == NoBuild(FETCH_FAILED)
    assert source.fetches == 1                      # remembered: not fetched again

    assert erased("erase_google_drive")["erasure"] == "complete"
    assert builds.have() == NoBuild(NOT_FETCHED)
    source.declared = len(BUILD)
    Path(f"{program}.plan").write_text(json.dumps(plan))
    assert run(lambda: files.download(FACTS)) == Downloaded(NOTES, "cli", "")
    assert source.fetches == 2 and program.read_bytes() == BUILD


@pytest.mark.parametrize("tool", ["erase_google_drive", "erase_google_drive_data"])
def test_an_erase_that_waits_for_the_fetch_lock_holds_up_no_time_limit(data, fake, sessions, leak_guard, tmp_path,
                                                                     monkeypatch, tool):
    """Another session holds `cli/fetch.lock` (a fetch). Either erase waits for it off the event loop: a transfer
    running in the erasing session is ended at its time limit, and nothing is removed until the lock is free."""
    program = put_the_cli(data)
    partial = data / "cli" / "fetch-11673751-0a1b2c3d4e5f6a7b.part"
    fetching = sessions(data / "cli" / "fetch.lock")
    fetching.wait_until_it_holds()

    rig = tmp_path / "rig"
    (rig / "cli").mkdir(parents=True)
    sha = SHA
    other = rig / "cli" / f"gwscli-{sha}"
    other.write_bytes(BUILD)
    (rig / "seen").mkdir()
    Path(f"{other}.plan").write_text(json.dumps([["args_add", str(rig / "seen" / "starts")], ["sleep", 30]]))
    builds = Builds(rig, table={PLATFORM: {sha: "9.9.9"}}, platform=PLATFORM)
    builds.note_started(Build(other, sha, "9.9.9"))
    files = FileBytes(SignIn(leak_guard), fake, builds, RunDirs(rig))
    monkeypatch.setattr(file_bytes, "TRANSFER_SECONDS", 0.6)

    async def both():
        transfer = asyncio.ensure_future(files.revise(file_id=FACTS.id, etag=FACTS.etag, mime_type="text/markdown",
                                                      data=SIX))
        await asyncio.to_thread(wait_for, (rig / "seen" / "starts").exists, "the transfer to start")
        erase = asyncio.ensure_future(getattr(server, tool)())
        began = time.monotonic()
        written, _ = await transfer
        took = time.monotonic() - began
        waiting = not erase.done() and program.exists() and partial.exists()
        fetching.release()
        return written, took, waiting, json.loads(await erase)

    written, took, waiting, result = run(both)
    assert written.outcome is Outcome.NOT_CONFIRMED and took < 0.6 + 2
    assert waiting                                  # the erase was still waiting, and had removed nothing
    assert result["erasure"] == "complete" and not partial.exists()
    assert program.exists() is (tool == "erase_google_drive_data")


# ── The data erase ────────────────────────────────────────────────────────────────────────────────

def test_the_data_erase_keeps_the_sign_in_and_the_build(data, sessions, leak_guard):
    program = put_the_cli(data)
    run_folder(data, "abandoned")
    live = run_folder(data, "live")
    transfer = sessions(live, "folder")
    transfer.wait_until_it_holds()
    signed_in = (data / "oauth_token.json").read_bytes()
    # Guard 8: this erase keeps the sign-in, so a token is still there to leak into what it returns.
    token = server._signin.access_token()
    leak_guard.remember(token.reveal())

    result = erased("erase_google_drive_data")
    leak_guard.check(json.dumps(result))
    assert result == {"erasure": "complete", "report": result["report"]}
    assert result["report"].startswith(T.erase_data_done)
    assert program.read_bytes() == BUILD             # the build and the notes about builds are kept
    assert listing(data / "cli") == {"fetch.lock", program.name, f"gwscli-{OTHER_SHA}", f"nostart-{SHA}.json",
                                     f"unlisted-0123456789abcdef-{PLATFORM}.json"}
    assert listing(data / "runs") == {"common.lock", "live"} and listing(live) == {"upload"}
    assert (data / "oauth_token.json").read_bytes() == signed_in
    server._signin.require()                        # still signed in


# ── What will not delete makes the erase incomplete, never an error ─────────────────────────────────
#
# "complete" is the library's promise that nothing of the kind is left, and Casa removes the plugin on it. The
# library's walk keeps `cli/` and `runs/` whole, so what is left inside them is the plugin's to say. And the
# plugin's clean-up runs just before that walk: an error out of it would stop the walk, with the stored
# sign-in still on disk.

FULL, DATA = "erase_google_drive", "erase_google_drive_data"
INCOMPLETE = {FULL: T.erase_incomplete, DATA: T.erase_data_incomplete}


def signed_in_still(data: Path) -> bool:
    return (data / "oauth_token.json").exists()


def incomplete(tool: str, *items: str) -> dict:
    return {"erasure": "incomplete", "report": INCOMPLETE[tool].format(items=", ".join(items))}


def test_the_sentences_of_an_incomplete_erase():
    assert T.erase_incomplete.startswith("The erase is not complete: could not delete {items}. Run it again;")
    assert T.erase_data_incomplete == "The erase is not complete: could not delete {items}. Run it again."
    assert CONFIG.erase.report_note == ""        # a note would have to follow the plugin's sentence as well
    assert server.ALSO_LEFT == "Also not deleted: {items}."


def test_a_full_erase_that_cannot_delete_something_in_cli_is_incomplete(data, leak_guard):
    put_the_cli(data)
    run_folder(data, "abandoned")
    folder = data / "cli" / "not-the-plugins"       # the plugin makes no folder in cli/, and removes none
    folder.mkdir()
    (folder / "file").write_text("kept")
    leak_guard.remember(server._signin.access_token().reveal())

    result = erased(FULL)                           # an answer, not an error
    leak_guard.check(json.dumps(result))
    assert result == incomplete(FULL, "cli/not-the-plugins (Is a directory)")
    assert str(data) not in result["report"]        # never the data folder's path
    # Everything else went: the rest of cli/, the run folder, and above all the stored sign-in.
    assert listing(data / "cli") == {"fetch.lock", "not-the-plugins"}
    assert listing(data / "runs") == {"common.lock"}
    assert not signed_in_still(data) and listing(data) <= KEPT
    with pytest.raises(NotConnected):
        server._signin.require()
    # Run again, as the report says, once the folder is out of the way: complete.
    (folder / "file").unlink()
    folder.rmdir()
    again = erased(FULL)
    assert again["erasure"] == "complete" and again["report"].startswith(T.erase_done)
    assert listing(data / "cli") == {"fetch.lock"}


# What the plugin's own clean-up of `cli/` meets as a whole: (what is arranged, the item the report names).
def cli_is_a_file(data: Path, monkeypatch) -> None:
    (data / "cli").write_text("not a folder")


def removal_fails_with_a_path(data: Path, monkeypatch) -> None:
    def fails():
        raise PermissionError(errno.EACCES, os.strerror(errno.EACCES), str(data / "cli" / "x"))
    monkeypatch.setattr(server._builds, "remove_all", fails)
    monkeypatch.setattr(server._builds, "sweep_partials", fails)


def removal_breaks(data: Path, monkeypatch) -> None:
    def breaks():
        raise RuntimeError(f"broken at {data}/cli/x")
    monkeypatch.setattr(server._builds, "remove_all", breaks)
    monkeypatch.setattr(server._builds, "sweep_partials", breaks)


CLI_FAILS = {
    "cli is not a folder": (cli_is_a_file, "cli (File exists)"),
    "the removal fails, with a path in its error": (removal_fails_with_a_path, "cli (Permission denied)"),
    "the removal breaks": (removal_breaks, "cli (RuntimeError)"),
}


@pytest.mark.parametrize("case", list(CLI_FAILS))
@pytest.mark.parametrize("tool", [FULL, DATA])
def test_an_erase_whose_clean_up_of_cli_fails_is_incomplete_and_goes_on(data, leak_guard, monkeypatch, tool, case):
    """The review's probe: with `remove_all` raising, the tool raised, and `oauth_token.json` was still on disk
    with only the epoch raised."""
    arrange, item = CLI_FAILS[case]
    if case != "cli is not a folder":
        put_the_cli(data)
    run_folder(data, "abandoned")
    leak_guard.remember(server._signin.access_token().reveal())
    arrange(data, monkeypatch)

    result = erased(tool)
    leak_guard.check(json.dumps(result))
    assert result == incomplete(tool, item)
    assert str(data) not in result["report"] and "/cli/x" not in result["report"]
    # The rest of the erase happened: the run folders were swept and the library's walk ran.
    assert listing(data / "runs") == {"common.lock"}
    assert signed_in_still(data) is (tool == DATA) and listing(data) <= KEPT | {"oauth_token.json"}
    if tool == FULL:
        with pytest.raises(NotConnected):
            server._signin.require()
    else:
        server._signin.require()


@pytest.mark.parametrize("tool", [FULL, DATA])
def test_an_erase_whose_sweep_of_the_run_folders_fails_is_incomplete_and_goes_on(data, leak_guard, tool):
    program = put_the_cli(data)
    (data / "runs").write_text("not a folder")
    leak_guard.remember(server._signin.access_token().reveal())

    result = erased(tool)
    leak_guard.check(json.dumps(result))
    assert result == incomplete(tool, "runs (File exists)") and str(data) not in result["report"]
    # The rest of the erase happened: the clean-up of cli/ before it, and the library's walk after it.
    assert not (data / "cli" / "fetch-11673751-0a1b2c3d4e5f6a7b.part").exists()
    assert program.exists() is (tool == DATA) and signed_in_still(data) is (tool == DATA)
    (data / "runs").unlink()
    assert erased(tool)["erasure"] == "complete"


# A run folder nobody holds that will not delete: (the mode it is left in, what stays in it).
STUCK = {"nothing in it can be removed": 0o500, "it cannot be opened": 0o000}


@pytest.mark.parametrize("case", list(STUCK))
@pytest.mark.parametrize("tool", [FULL, DATA])
def test_a_run_folder_nobody_holds_that_will_not_delete_makes_the_erase_incomplete(data, sessions, leak_guard, tool,
                                                                                 case):
    """A staged upload still on disk is not "complete", and it is no live transfer's either: nobody will
    remove it later, so `left` does not say so."""
    assert os.geteuid() != 0, "a folder's mode does not stop the superuser"
    program = put_the_cli(data)
    run_folder(data, "abandoned")
    stuck = run_folder(data, "stuck")
    stuck.chmod(STUCK[case])
    leak_guard.remember(server._signin.access_token().reveal())
    try:
        result = erased(tool)
        leak_guard.check(json.dumps(result))
        assert result == incomplete(tool, "runs/stuck (Permission denied)")
        assert "left" not in result and str(data) not in result["report"]
        assert listing(data / "runs") == {"common.lock", "stuck"}
        # The rest of the erase happened.
        assert signed_in_still(data) is (tool == DATA) and program.exists() is (tool == DATA)
        assert not (data / "cli" / "fetch-11673751-0a1b2c3d4e5f6a7b.part").exists()

        # With a transfer of another session running as well: both are said, each for what it is.
        live = run_folder(data, "live")
        transfer = sessions(live, "folder")
        transfer.wait_until_it_holds()
        both = erased(tool)
        assert both["erasure"] == "incomplete" and "runs/stuck (Permission denied)" in both["report"]
        assert "runs/live" not in both["report"] and listing(live) == {"upload"}
        assert both.get("left") == (server.RUN_LEFT if tool == FULL else None)
        transfer.release()
    finally:
        stuck.chmod(0o700)
    again = erased(tool)
    assert again["erasure"] == "complete" and "left" not in again
    assert listing(data / "runs") == {"common.lock"}


def test_a_data_erase_that_cannot_delete_a_partial_download_is_incomplete(data, leak_guard):
    assert os.geteuid() != 0, "a folder's mode does not stop the superuser"
    put_the_cli(data)
    run_folder(data, "abandoned")
    signed_in = (data / "oauth_token.json").read_bytes()
    leak_guard.remember(server._signin.access_token().reveal())
    (data / "cli" / "fetch.lock").touch()
    (data / "cli").chmod(0o500)                     # nothing can be removed from it
    try:
        result = erased(DATA)
    finally:
        (data / "cli").chmod(0o700)
    leak_guard.check(json.dumps(result))
    assert result == incomplete(DATA, "cli (Permission denied)")
    assert (data / "cli" / "fetch-11673751-0a1b2c3d4e5f6a7b.part").exists()
    assert listing(data / "runs") == {"common.lock"} and (data / "oauth_token.json").read_bytes() == signed_in
    server._signin.require()
    assert erased(DATA)["erasure"] == "complete"
    assert not (data / "cli" / "fetch-11673751-0a1b2c3d4e5f6a7b.part").exists()


def test_a_data_erase_that_cannot_list_cli_is_incomplete(data, leak_guard):
    """Gate 16-18, S1-b: in a cli folder that cannot be listed (mode 0300) a glob finds no partial download and
    says nothing. The sweep lists the folder itself, so the erase says it is incomplete."""
    assert os.geteuid() != 0, "a folder's mode does not stop the superuser"
    put_the_cli(data)
    partial = data / "cli" / "fetch-11673751-0a1b2c3d4e5f6a7b.part"
    (data / "cli" / "fetch.lock").touch()
    (data / "cli").chmod(0o300)                     # it can be entered and written, not listed
    try:
        result = erased(DATA)
    finally:
        (data / "cli").chmod(0o700)
    assert result == incomplete(DATA, "cli (Permission denied)")
    assert partial.exists() and str(data) not in json.dumps(result)
    server._signin.require()
    assert erased(DATA)["erasure"] == "complete" and not partial.exists()


def test_the_data_erase_lists_cli_once_it_holds_the_fetch_lock(data, sessions, leak_guard):
    """The partial downloads are looked for under the lock: a fetch that held it and ended meanwhile took its own
    temporary file away, and that is no file the erase failed to delete."""
    put_the_cli(data)
    partial = data / "cli" / "fetch-11673751-0a1b2c3d4e5f6a7b.part"
    fetching = sessions(data / "cli" / "fetch.lock")
    fetching.wait_until_it_holds()
    thread, got = in_background(DATA)
    time.sleep(0.5)
    assert not got and partial.exists()             # the erase waits for the fetch
    partial.unlink()                                # the fetch ends: its temporary file goes with it
    fetching.release()
    thread.join(30)
    assert got and got[0]["erasure"] == "complete"


def failing_build(data: Path, case: str = "its version fails") -> tuple[Builds, Build]:
    """A listed build in the data folder that fails to start, as `case` says, and builds that list it: each of
    the three start failures that are noted for every session."""
    content = BUILD
    if case == "the system cannot execute it":
        content = standin(str(data.parent / "an-interpreter-that-is-not-there"))
    sha = hashlib.sha256(content).hexdigest()
    program = data / "cli" / f"gwscli-{sha}"
    program.parent.mkdir(exist_ok=True)
    program.write_bytes(content if case != "its file changed" else content + b"# changed\n")
    program.chmod(0o700)
    Path(f"{program}.plan").write_text(json.dumps([["on", "version", [["write", ERR, "cannot run here\n"],
                                                                      ["exit", 1]], []]]))
    builds = server._builds if sha == SHA else Builds(data, table={PLATFORM: {sha: "9.9.9"}}, platform=PLATFORM)
    return builds, Build(program, sha, "9.9.9")


@pytest.mark.parametrize("at", ["just after the check", "just before the write"])
def test_a_full_erase_cannot_come_between_a_start_failures_check_and_its_note(data, leak_guard, monkeypatch, at):
    """Gate 16-18, S2: the build's `version` failed, and the note is about to be written. A full erase that ran
    after the check that the build is there and before the write would leave a note about a build that is gone,
    to be held against the same build fetched anew. The note holds the fetch lock across both, so the erase
    waits, then removes the note with the build."""
    builds, build = failing_build(data)
    erases, noting = [], []

    def an_erase():
        erases.append(None)                         # once only, whatever the erase itself looks at
        thread, got = in_background(FULL)
        thread.join(1.5)
        erases[0] = (thread, got)

    if at == "just after the check":
        real_note, real_exists = builds.note_start_failure, Path.exists

        def note(*args):
            noting.append(True)
            real_note(*args)

        def exists(path, *args, **kwargs):
            there = real_exists(path, *args, **kwargs)
            if noting and not erases and path == build.path:
                an_erase()
            return there
        monkeypatch.setattr(builds, "note_start_failure", note)
        monkeypatch.setattr(Path, "exists", exists)
    else:
        real_write = cli_builds._write_note

        def write(path, record):
            if path.name.startswith("nostart-") and not erases:
                an_erase()
            real_write(path, record)
        monkeypatch.setattr(cli_builds, "_write_note", write)
    assert run(lambda: check_start(builds, server._run_dirs, build)) is False
    ((thread, got),) = erases
    thread.join(30)
    assert got and got[0]["erasure"] == "complete"
    assert listing(data / "cli") == {"fetch.lock"}          # no note about a build that is gone


@pytest.mark.parametrize("case", ["its version fails", "its file changed", "the system cannot execute it"])
def test_a_start_failure_note_waits_for_the_fetch_lock_off_the_event_loop(data, sessions, case):
    """While the note waits for another session's fetch, the event loop runs: no transfer's time limit is held up."""
    builds, build = failing_build(data, case)
    fetching = sessions(data / "cli" / "fetch.lock")
    fetching.wait_until_it_holds()
    threading.Timer(1.0, fetching.release).start()

    async def beside_a_ticker():
        check = asyncio.ensure_future(check_start(builds, server._run_dirs, build))
        gaps, last = [], time.monotonic()
        while not check.done():
            await asyncio.sleep(0.02)
            now = time.monotonic()
            gaps.append(now - last)
            last = now
        return await check, max(gaps)

    began = time.monotonic()
    started, longest_gap = run(beside_a_ticker)
    assert started is False and time.monotonic() - began >= 1.0     # the note waited for the lock
    assert longest_gap < 0.5                                         # and the loop ran meanwhile
    assert (data / "cli" / f"nostart-{build.sha256}.json").exists()


def test_what_the_plugin_left_is_added_to_what_the_library_left(data, leak_guard, monkeypatch):
    """Both could not delete something: the library's report stays as it is, and the plugin's part follows it."""
    put_the_cli(data)
    folder = data / "cli" / "not-the-plugins"
    folder.mkdir()
    theirs = {"erasure": "incomplete", "report": T.erase_incomplete.format(items="notes (Permission denied)")}

    def library_erase(*, keep_sign_in, before_delete):
        before_delete()
        return dict(theirs)
    monkeypatch.setattr(server._signin, "erase", library_erase)
    assert erased(FULL) == {"erasure": "incomplete", "report": theirs["report"] + " "
                            + server.ALSO_LEFT.format(items="cli/not-the-plugins (Is a directory)")}
    # An erase that changed nothing (the library answered before the plugin's clean-up) is passed on as it is.
    busy = {"erasure": "incomplete", "report": T.erase_busy}
    monkeypatch.setattr(server._signin, "erase", lambda *, keep_sign_in, before_delete: dict(busy))
    assert erased(FULL) == busy and erased(DATA) == busy


# ── Neither erase removes the fetch lock ──────────────────────────────────────────────────────────

@pytest.mark.parametrize("tool", ["erase_google_drive", "erase_google_drive_data"])
def test_no_erase_removes_the_fetch_lock(data, sessions, tool):
    """Another session holds `cli/fetch.lock` and a third waits for it, while the erase runs. Afterwards the
    lock file at its path is the one both of them locked: a session that opens the path is excluded by them."""
    put_the_cli(data)
    lock = data / "cli" / "fetch.lock"
    holding = sessions(lock)
    holding.wait_until_it_holds()
    waiting = sessions(lock)
    time.sleep(0.2)
    assert not waiting.holds()
    thread, got = in_background(tool)
    time.sleep(0.2)
    assert not got                                  # the erase waits for the lock as well
    holding.release()
    waiting.wait_until_it_holds()
    waiting.release()
    thread.join(30)
    assert got and got[0]["erasure"] == "complete"
    assert lock.exists() and lock.stat().st_ino == holding.locked() == waiting.locked()
    assert listing(data / "cli") == ({"fetch.lock"} if tool == "erase_google_drive" else
                                     {"fetch.lock", f"gwscli-{SHA}", f"gwscli-{OTHER_SHA}", f"nostart-{SHA}.json",
                                      f"unlisted-0123456789abcdef-{PLATFORM}.json"})
