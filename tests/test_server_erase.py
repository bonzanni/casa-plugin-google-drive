"""The two erase tools: the library's erase, with the plugin's own clean-up of `cli/` and `runs/` just before
its walk (which keeps both folders whole).

The sign-in is the library's (`served`); the builds and the run folders are the server's, on the world's data
folder. Other sessions are real processes that hold or wait for a real lock. What is checked is what is left
in the data folder, the text the erase returns, whether a lock still excludes, and when a transfer of the
erasing session is ended.
"""
import asyncio
import hashlib
import json
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest
from casa_google_signin import NotConnected

import file_bytes
import server
from builds_standin import Source, wait_for
from cli_builds import NOT_FETCHED, Build, Builds, NoBuild
from cli_run import RunDirs
from drive_config import CONFIG
from file_bytes import Downloaded, FileBytes
from helpers import run
from outcomes import Outcome
from test_file_bytes import BUILD, FACTS, NOTES, PLATFORM, SIX, SignIn, serves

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
    plan = [["args_add", str(seen / "starts")], *serves(NOTES)]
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
    assert source.fetches == 1 and hashed == [SHA]
    assert program.read_bytes() == BUILD
    starts = [json.loads(line) for line in (seen / "starts").read_text().splitlines()]
    assert len(starts) == 2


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

def test_the_data_erase_keeps_the_sign_in_and_the_build(data, sessions):
    program = put_the_cli(data)
    run_folder(data, "abandoned")
    live = run_folder(data, "live")
    transfer = sessions(live, "folder")
    transfer.wait_until_it_holds()
    signed_in = (data / "oauth_token.json").read_bytes()

    result = erased("erase_google_drive_data")
    assert result == {"erasure": "complete", "report": result["report"]}
    assert result["report"].startswith(T.erase_data_done)
    assert program.read_bytes() == BUILD             # the build and the notes about builds are kept
    assert listing(data / "cli") == {"fetch.lock", program.name, f"gwscli-{OTHER_SHA}", f"nostart-{SHA}.json",
                                     f"unlisted-0123456789abcdef-{PLATFORM}.json"}
    assert listing(data / "runs") == {"common.lock", "live"} and listing(live) == {"upload"}
    assert (data / "oauth_token.json").read_bytes() == signed_in
    server._signin.require()                        # still signed in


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
