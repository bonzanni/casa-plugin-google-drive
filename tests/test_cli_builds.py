"""Which build of Google's CLI may run (design 6.1): a table of hashes, files named by their content.

No test reaches the network: `fetch` is a stand-in (tests/builds_standin.py). The
builds here are two-line shell scripts; Google's program is never fetched or run.
"""
import contextlib
import dataclasses
import errno
import fcntl
import hashlib
import http.client
import json
import os
import platform
import re
import secrets
import socket
import ssl
import stat
import subprocess
import sys
import threading
import time
import urllib.error
from pathlib import Path

import pytest

import cli_builds
from builds_standin import Answer, Far, Listening, Source, answers, request_head, wait_for
from cli_builds import (
    FETCH_FAILED,
    KNOWN_BUILDS,
    NO_PLATFORM,
    NO_START,
    NOT_FETCHED,
    SOURCES,
    UNLISTED,
    Build,
    BuildChanged,
    Builds,
    NoBuild,
)

P = "linux-x86_64"
LISTED = b"#!/bin/sh\nexit 0\n"     # the build this release lists
OTHER = b"#!/bin/sh\nexit 3\n"      # a build Google serves that this release does not list
THIRD = b"#!/bin/sh\nexit 4\n"
VERSION = "1.0.0.1"


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


TABLE = {P: {sha(LISTED): VERSION}}
STANDIN = Path(__file__).with_name("builds_standin.py")


def make(data_dir, source, table=TABLE, platform=P) -> Builds:
    return Builds(data_dir, table=table, platform=platform, fetch=source)


def cli(data_dir) -> Path:
    return data_dir / "cli"


def held(data_dir) -> list[str]:
    """Every name in the cli folder, the lock file aside."""
    folder = cli(data_dir)
    return sorted(p.name for p in folder.iterdir() if p.name != "fetch.lock") if folder.is_dir() else []


def mode(path) -> int:
    return stat.S_IMODE(os.stat(path).st_mode)


def build_path(data_dir, data: bytes) -> Path:
    return cli(data_dir) / f"gwscli-{sha(data)}"


def put(path: Path, data: bytes, file_mode: int = 0o600) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    os.chmod(path, file_mode)
    return path


def leftover(data_dir, data: bytes, declared: int, tail: str = "0a1b2c3d4e5f6071") -> Path:
    return put(cli(data_dir) / f"fetch-{declared}-{tail}.part", data)


def table_id(table, platform=P) -> str:
    return hashlib.sha256("".join(sorted(table[platform])).encode()).hexdigest()[:16]


def unlisted_note(data_dir, table=TABLE, platform=P) -> Path:
    return cli(data_dir) / f"unlisted-{table_id(table, platform)}-{platform}.json"


def nostart_note(data_dir, data: bytes) -> Path:
    return cli(data_dir) / f"nostart-{sha(data)}.json"


def lines(path: Path) -> int:
    return len(path.read_text().splitlines()) if path.exists() else 0


def the_build(data_dir, data: bytes = LISTED, version: str = VERSION) -> Build:
    return Build(build_path(data_dir, data), sha(data), version)


def assert_listed(got, data_dir, table=TABLE, platform=P) -> None:
    """Guard 7: what is handed out is a file in this data folder named by a hash this table lists,
    and it hashes to that name."""
    assert isinstance(got, Build), got
    assert got.sha256 in table[platform]
    assert got.path == cli(data_dir) / f"gwscli-{got.sha256}"
    assert sha(got.path.read_bytes()) == got.sha256
    assert got.version == table[platform][got.sha256]


@contextlib.contextmanager
def holding_the_lock(data_dir):
    """The fetch lock, held the way another session holds it."""
    cli(data_dir).mkdir(parents=True, exist_ok=True)
    fd = os.open(cli(data_dir) / "fetch.lock", os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


def in_a_thread(fn):
    """Run `fn` in a thread; returns (thread, box) where box holds its result once it ended."""
    box = []
    thread = threading.Thread(target=lambda: box.append(fn()), daemon=True)
    thread.start()
    return thread, box


# --- the table ---------------------------------------------------------------------------------

def test_the_table_lists_the_builds_that_were_measured_the_newest_first():
    assert list(KNOWN_BUILDS["linux-x86_64"].items()) == [
        ("0df5230489498a73983fde3f1671068e801bee21ef93fc64dc6e186c902f0150", "1.0.24.1047115588"),
        ("443a4905c521df18484805fe6e789c02abf79435b4ac8fea3219eb3a3115b1d5", "1.0.6.1026726559")]
    assert set(KNOWN_BUILDS) == {"linux-x86_64"}
    assert SOURCES == {"linux-x86_64": "https://dl.google.com/workspace-cli/linux/gwscli"}
    assert cli_builds.platform_key() == f"{sys.platform}-{platform.machine()}"
    fixtures = Path(__file__).parent / "fixtures"
    said = [json.loads((fixtures / name).read_text())["stdout"] for name in ("cli_version_1_0_24.json",
                                                                             "cli_version.json")]
    assert said == [f"gwscli version {version}\n" for version in KNOWN_BUILDS["linux-x86_64"].values()]


def test_every_listed_platform_has_an_address_over_tls():
    assert KNOWN_BUILDS and set(KNOWN_BUILDS) <= set(SOURCES)
    for url in SOURCES.values():
        assert url.startswith("https://dl.google.com/")
    for hashes in KNOWN_BUILDS.values():
        for digest in hashes:
            assert re.fullmatch(r"[0-9a-f]{64}", digest)


def test_the_sentences():
    assert NOT_FETCHED == "Google's file-transfer program has not been downloaded yet"
    assert FETCH_FAILED == "Google's file-transfer program could not be downloaded"
    assert UNLISTED == ("Google now serves a build of its file-transfer program that this plugin version"
                        " does not know")
    assert NO_PLATFORM == "this plugin version knows no build of Google's file-transfer program for this machine"
    assert NO_START == "Google's file-transfer program could not be started on this machine"


def test_a_build_and_a_reason_cannot_be_changed(tmp_path):
    with pytest.raises(dataclasses.FrozenInstanceError):
        the_build(tmp_path).path = tmp_path / "elsewhere"
    with pytest.raises(dataclasses.FrozenInstanceError):
        NoBuild(NOT_FETCHED).reason = NO_START


def test_the_platform_is_this_machines_unless_given(tmp_path, monkeypatch):
    here = cli_builds.platform_key()
    monkeypatch.setitem(SOURCES, here, "https://dl.google.com/workspace-cli/here/gwscli")
    source = Source(LISTED)
    got = Builds(tmp_path, table={here: {sha(LISTED): VERSION}}, fetch=source).ensure()
    assert got == the_build(tmp_path)
    assert source.urls == ["https://dl.google.com/workspace-cli/here/gwscli"]


# --- the fetch ---------------------------------------------------------------------------------

def test_a_listed_download_becomes_the_build_under_its_hash(tmp_path):
    source = Source(LISTED, piece=5)
    builds = make(tmp_path, source)
    assert builds.have() == NoBuild(NOT_FETCHED)
    got = builds.ensure()
    assert got == the_build(tmp_path)
    assert_listed(got, tmp_path)
    assert got.path.read_bytes() == LISTED
    assert mode(got.path) == 0o600                      # executable only from ready(), just before a start
    assert source.urls == [SOURCES[P]]
    assert source.answers[0].closed
    assert held(tmp_path) == [f"gwscli-{sha(LISTED)}"]  # no temporary file, no note
    assert builds.have() == got and builds.ensure() == got
    assert source.fetches == 1


def test_a_download_is_under_a_temporary_name_until_it_is_whole(tmp_path):
    seen = []

    def look():
        seen.append([(name, mode(cli(tmp_path) / name), (cli(tmp_path) / name).stat().st_size)
                     for name in held(tmp_path)])

    source = Source(LISTED, piece=6, on_read=look)
    assert make(tmp_path, source).ensure() == the_build(tmp_path)
    assert len(seen) >= 3
    names = set()
    for at, files in enumerate(seen):
        assert len(files) == 1                                    # nothing under a hash name yet
        name, file_mode, size = files[0]
        assert re.fullmatch(rf"fetch-{len(LISTED)}-[0-9a-f]{{16}}\.part", name)
        assert file_mode == 0o600
        assert size <= min(6 * at, len(LISTED))
        names.add(name)
    assert len(names) == 1


def test_a_download_is_closed_before_it_gets_its_name(tmp_path, monkeypatch):
    # A file still open for writing cannot be executed (ETXTBSY), and another session may start
    # the build the moment it sees the name. The stand-in build is started here at the rename.
    real = os.replace
    ended = []

    def replace_then_start(src, dst):
        real(src, dst)
        os.chmod(dst, 0o700)
        ended.append(subprocess.run([str(dst)]).returncode)
        os.chmod(dst, 0o600)

    monkeypatch.setattr(cli_builds.os, "replace", replace_then_start)
    assert make(tmp_path, Source(LISTED)).ensure() == the_build(tmp_path)
    assert ended == [0]


def test_a_download_never_writes_into_a_file_that_is_already_there(tmp_path, monkeypatch):
    monkeypatch.setattr(cli_builds.secrets, "token_hex", lambda nbytes: "0123456789abcdef")
    victim = put(tmp_path / "victim", b"someone's file")
    planted = cli(tmp_path) / f"fetch-{len(LISTED)}-0123456789abcdef.part"
    source = Source(LISTED)

    def fetch(url, deadline):
        planted.symlink_to(victim)          # after the leftovers were dealt with, before the file is made
        return source(url, deadline)

    builds = make(tmp_path, fetch)
    assert builds.ensure() == NoBuild(FETCH_FAILED)
    assert victim.read_bytes() == b"someone's file"
    assert planted.is_symlink()             # not this session's file: left alone
    assert not build_path(tmp_path, LISTED).exists()


def test_an_unlisted_download_is_kept_not_executable_and_noted(tmp_path):
    source = Source(OTHER)
    builds = make(tmp_path, source)
    assert builds.ensure() == NoBuild(UNLISTED)
    kept = build_path(tmp_path, OTHER)
    assert kept.read_bytes() == OTHER and mode(kept) == 0o600
    note = unlisted_note(tmp_path)
    assert held(tmp_path) == sorted([kept.name, note.name])
    written = json.loads(note.read_text())
    assert set(written) == {"sha256", "at"} and written["sha256"] == sha(OTHER)
    assert mode(note) == 0o600
    # A second look, by this session or a new one of the same release, fetches nothing.
    assert builds.have() == NoBuild(UNLISTED) and builds.ensure() == NoBuild(UNLISTED)
    assert source.fetches == 1
    fresh = Source(OTHER)
    assert make(tmp_path, fresh).ensure() == NoBuild(UNLISTED)
    assert fresh.fetches == 0


def test_an_unlisted_note_is_read_by_its_own_table_and_platform_only(tmp_path, monkeypatch):
    assert make(tmp_path, Source(OTHER)).ensure() == NoBuild(UNLISTED)
    # A release with another table goes through the steps itself.
    other_table = {P: {sha(THIRD): "3"}}
    source = Source(OTHER)
    assert make(tmp_path, source, table=other_table).ensure() == NoBuild(UNLISTED)
    assert source.fetches == 1
    assert unlisted_note(tmp_path, other_table).exists()
    assert unlisted_note(tmp_path, other_table) != unlisted_note(tmp_path)
    # The same hashes listed for another platform: another note.
    arm = "linux-aarch64"
    monkeypatch.setitem(SOURCES, arm, "https://dl.google.com/workspace-cli/linux_arm64/gwscli")
    arm_table = {arm: dict(TABLE[P])}
    source = Source(OTHER)
    assert make(tmp_path, source, table=arm_table, platform=arm).ensure() == NoBuild(UNLISTED)
    assert source.urls == ["https://dl.google.com/workspace-cli/linux_arm64/gwscli"]
    assert unlisted_note(tmp_path, arm_table, arm).exists()


def test_another_release_finds_the_build_an_older_one_fetched(tmp_path):
    older = make(tmp_path, Source(OTHER))
    assert older.ensure() == NoBuild(UNLISTED)
    source = Source(LISTED)
    newer_table = {P: {sha(OTHER): "2.0"}}
    newer = make(tmp_path, source, table=newer_table)
    assert newer.have() == the_build(tmp_path, OTHER, "2.0")
    got = newer.ensure()
    assert got == the_build(tmp_path, OTHER, "2.0")
    assert_listed(got, tmp_path, newer_table)
    assert source.fetches == 0
    # The older release is not handed it.
    assert older.have() == NoBuild(UNLISTED) and older.ensure() == NoBuild(UNLISTED)


@pytest.mark.parametrize("source", [
    pytest.param(lambda: Source(LISTED, declared=len(LISTED) + 1), id="a body one byte short"),
    pytest.param(lambda: Source(b"", declared=len(LISTED)), id="no body"),
    pytest.param(lambda: Source(LISTED, declared=None), id="no declared length"),
    pytest.param(lambda: Source(LISTED, declared="soon"), id="a declared length that is no number"),
    pytest.param(lambda: Source(LISTED, declared="-5"), id="a declared length below zero"),
    pytest.param(lambda: Source(LISTED, declared="9" * 5000), id="a declared length of five thousand digits"),
    pytest.param(lambda: Source(LISTED, declared=f"+{len(LISTED)}"), id="the right length with a sign"),
    pytest.param(lambda: Source(LISTED, declared="1_7"), id="the right length as Python would write it"),
    pytest.param(lambda: Source(LISTED, declared="1 7"), id="the right length with a space in it"),
    pytest.param(lambda: Source(LISTED, declared=f"{len(LISTED)}\v"), id="the right length and a vertical tab"),
    pytest.param(lambda: Source(LISTED, declared=f"{len(LISTED)}\N{NO-BREAK SPACE}"),
                 id="the right length and a no-break space"),
    pytest.param(lambda: Source(b"", declared=0), id="a declared length of nothing"),
    pytest.param(lambda: Source(LISTED, breaks_after=5, error=OSError("connection reset")), id="a failed read"),
    pytest.param(lambda: Source(LISTED, breaks_after=5, error=http.client.IncompleteRead(b"")),
                 id="a read that ended early"),
    pytest.param(lambda: Source(LISTED, refuses=urllib.error.URLError("no route")), id="no connection"),
    pytest.param(lambda: Source(LISTED, refuses=http.client.RemoteDisconnected("closed")), id="no answer"),
])
def test_a_short_or_undeclared_download_is_a_failed_download(tmp_path, source):
    source = source()
    builds = make(tmp_path, source)
    assert builds.ensure() == NoBuild(FETCH_FAILED)
    assert held(tmp_path) == []                         # nothing under a hash name, no leftover, no note
    assert all(answer.closed for answer in source.answers)
    # This object does not try again on its own.
    assert builds.have() == NoBuild(FETCH_FAILED) and builds.ensure() == NoBuild(FETCH_FAILED)
    assert source.fetches == 1
    # A new session does, once.
    again = Source(LISTED)
    fresh = make(tmp_path, again)
    assert fresh.have() == NoBuild(NOT_FETCHED)
    assert fresh.ensure() == the_build(tmp_path)
    assert again.fetches == 1


def test_a_build_on_disk_comes_before_this_objects_failed_download(tmp_path):
    source = Source(LISTED, declared=len(LISTED) + 1)
    builds = make(tmp_path, source)
    assert builds.ensure() == NoBuild(FETCH_FAILED)
    put(build_path(tmp_path, LISTED), LISTED)           # another session brought it meanwhile
    assert builds.have() == the_build(tmp_path) and builds.ensure() == the_build(tmp_path)
    assert source.fetches == 1


# --- a table of two builds: the newest first, an older one kept ---

NEWER = b"a newer build of the program"
TWO = {P: {sha(NEWER): "2.0", sha(LISTED): VERSION}}


def test_of_two_listed_builds_on_disk_the_first_listed_is_used(tmp_path):
    put(build_path(tmp_path, LISTED), LISTED)
    put(build_path(tmp_path, NEWER), NEWER)
    source = Source(NEWER)
    builds = make(tmp_path, source, table=TWO)
    assert builds.have() == builds.ensure() == the_build(tmp_path, NEWER, "2.0")
    assert builds.ready(builds.have()) == build_path(tmp_path, NEWER) and source.fetches == 0
    older_first = make(tmp_path, source, table={P: dict(reversed(TWO[P].items()))})
    assert older_first.have() == the_build(tmp_path)


def test_an_install_that_holds_the_older_listed_build_goes_on_with_it_and_fetches_nothing(tmp_path):
    put(build_path(tmp_path, LISTED), LISTED)
    source = Source(NEWER)
    builds = make(tmp_path, source, table=TWO)
    assert builds.have() == builds.ensure() == builds.ensure(anew=True) == the_build(tmp_path)
    assert source.fetches == 0 and held(tmp_path) == [build_path(tmp_path, LISTED).name]


def test_a_new_install_fetches_the_build_google_serves_when_the_table_lists_it(tmp_path):
    source = Source(NEWER)
    builds = make(tmp_path, source, table=TWO)
    assert builds.ensure() == the_build(tmp_path, NEWER, "2.0") and source.fetches == 1
    assert held(tmp_path) == [build_path(tmp_path, NEWER).name]


def test_the_newer_build_that_did_not_start_gives_way_to_the_older_one_on_disk(tmp_path):
    put(build_path(tmp_path, LISTED), LISTED)
    put(build_path(tmp_path, NEWER), NEWER)
    builds = make(tmp_path, Source(NEWER), table=TWO)
    builds.note_start_failure(the_build(tmp_path, NEWER, "2.0"), "did not start")
    assert builds.have() == the_build(tmp_path)


def test_another_gives_each_build_on_disk_once_and_a_noted_one_only_when_asked(tmp_path):
    put(build_path(tmp_path, LISTED), LISTED)
    put(build_path(tmp_path, NEWER), NEWER)
    builds = make(tmp_path, Source(NEWER), table=TWO)
    newer, older = the_build(tmp_path, NEWER, "2.0"), the_build(tmp_path)
    assert builds.another(set()) == newer and builds.another({newer.sha256}) == older
    assert builds.another({newer.sha256, older.sha256}) is None
    builds.note_start_failure(older, "did not start")
    assert builds.another({newer.sha256}) is None
    assert builds.another({newer.sha256}, whatever_noted=True) == older
    os.remove(build_path(tmp_path, NEWER))
    assert builds.another(set()) is None and builds.another(set(), whatever_noted=True) == older


def test_a_note_of_the_one_build_table_does_not_hold_back_the_table_of_two(tmp_path):
    """What an install on the release before wrote when Google began to serve the newer build."""
    source = Source(NEWER)
    assert make(tmp_path, source).ensure() == NoBuild(UNLISTED) and unlisted_note(tmp_path).exists()
    assert build_path(tmp_path, NEWER).exists()         # kept under its hash, not executable, not handed out
    builds = make(tmp_path, source, table=TWO)
    assert builds.have() == builds.ensure() == the_build(tmp_path, NEWER, "2.0")
    assert source.fetches == 1                          # the one that wrote the note: no second download


def test_a_download_slower_than_the_time_limit_is_a_failed_download(tmp_path, monkeypatch):
    clock = [1000.0]
    monkeypatch.setattr(cli_builds, "_now", lambda: clock[0])

    def takes(seconds):
        def passes():
            clock[0] += seconds
        return passes

    in_time = Source(LISTED, piece=len(LISTED) - 1, on_read=takes(60))       # two reads: 120 s
    assert make(tmp_path / "a", in_time).ensure() == the_build(tmp_path / "a")
    too_slow = Source(LISTED, piece=len(LISTED) - 1, on_read=takes(60.5))    # two reads: 121 s
    assert make(tmp_path / "b", too_slow).ensure() == NoBuild(FETCH_FAILED)
    assert held(tmp_path / "b") == []


def test_a_trickling_download_is_given_up_at_the_time_limit(tmp_path, monkeypatch):
    # A link that hands over three bytes a second: every wait is far below the socket's own limit,
    # so only the fetch's clock can end it, and it has to be looked at between two receives. Asking
    # for a megabyte and waiting until it is all there would look at the clock 567 s in.
    clock = [1000.0]
    monkeypatch.setattr(cli_builds, "_now", lambda: clock[0])

    def a_second():
        clock[0] += 1.0

    long = LISTED * 100                                 # 1,700 bytes: 567 receives
    source = Source(long, piece=3, on_read=a_second)
    builds = Builds(tmp_path / "a", table={P: {sha(long): VERSION}}, platform=P, fetch=source)
    assert builds.ensure() == NoBuild(FETCH_FAILED)
    assert clock[0] - 1000.0 == 121.0                   # given up at the first look past 120 s
    assert held(tmp_path / "a") == [] and source.answers[0].closed

    # The same link is no failure in itself: a body it delivers in time is the build.
    clock[0] = 1000.0
    short = LISTED * 20                                 # 340 bytes: 114 receives
    source = Source(short, piece=3, on_read=a_second)
    builds = Builds(tmp_path / "b", table={P: {sha(short): VERSION}}, platform=P, fetch=source)
    got = builds.ensure()
    assert isinstance(got, Build) and got.path.read_bytes() == short
    assert clock[0] - 1000.0 == 114.0


# --- the real download -------------------------------------------------------------------------
#
# Its far side is a Unix-domain socket served by a thread of the test (builds_standin.Far and
# Listening): http.client's own reading and writing, and the limit's timer, are the real ones.

HOST, PATH = "dl.google.com", "/workspace-cli/linux/gwscli"


def real(data_dir, monkeypatch, far: Far, table=TABLE, end=None) -> tuple[Builds, list]:
    """A session with the download it has in production, but for its connection: `far.end`, a
    socket without TLS. Also where it asked to be connected, as (host, port)."""
    asked = []

    def connect(host, port, limit):
        asked.append((host, port))
        return far.end if end is None else end

    monkeypatch.setattr(cli_builds, "_connect", connect)
    return Builds(data_dir, table=table, platform=P), asked


def lock_is_free(data_dir) -> bool:
    fd = os.open(cli(data_dir) / "fetch.lock", os.O_RDWR)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        return False
    finally:
        os.close(fd)
    return True


def closed(sock) -> bool:
    return sock.fileno() == -1


def timers() -> list:
    """The timers still waiting to go off in this process.

    A cancelled timer's thread can still be alive for a moment after `cancel()`; its `finished`
    event is already set then, so only a timer whose event is not set is still waiting.
    """
    return [thread for thread in threading.enumerate()
            if isinstance(thread, threading.Timer) and not thread.finished.is_set()]


def trickles(first: bytes, seconds: float = 3.0):
    """A `serve`: `first` at once, then a byte every 0.05 s, for three seconds at most."""
    def serve(connection, side) -> None:
        connection.sendall(first)
        for _ in range(int(seconds / 0.05)):
            time.sleep(0.05)
            connection.sendall(b"a")
    return serve


def after_the_request(serve):
    def reads_first(connection, side) -> None:
        request_head(connection, side)
        serve(connection, side)
    return reads_first


class NoLimitOfItsOwn(socket.socket):
    """A socket whose waits nothing ends but the far side, or being shut down."""

    def settimeout(self, value) -> None:
        pass


class NoTimer:
    """In place of threading.Timer: it never goes off."""
    daemon = False

    def __init__(self, interval, function):
        pass

    def start(self) -> None:
        pass

    def cancel(self) -> None:
        pass


def test_the_real_download_is_one_request_to_the_address(tmp_path, monkeypatch):
    with Far(answers(200, LISTED)) as far:
        builds, asked = real(tmp_path, monkeypatch, far)
        assert builds.ensure() == the_build(tmp_path)
        assert build_path(tmp_path, LISTED).read_bytes() == LISTED
        assert asked == [(HOST, 443)]
        request, = far.requests
        assert request.split("\r\n")[0] == f"GET {PATH} HTTP/1.1" and f"Host: {HOST}" in request.split("\r\n")
        assert closed(far.end) and timers() == []       # nothing of the download is left


@pytest.mark.parametrize("status", [301, 302, 303, 307, 308, 206, 404, 500])
def test_an_answer_other_than_200_is_a_failed_download(tmp_path, monkeypatch, status):
    # A redirect most of all: it is not followed, to an address without TLS or to any other. The
    # answer carries a whole listed build, so taking it for the download would show.
    with Far(answers(status, LISTED, f"Location: http://{HOST}{PATH}")) as far:
        builds, asked = real(tmp_path, monkeypatch, far)
        assert builds.ensure() == NoBuild(FETCH_FAILED)
        assert held(tmp_path) == [] and lock_is_free(tmp_path) and closed(far.end) and timers() == []
        # Remembered, like any failed download: this object asks no second time.
        assert builds.ensure() == NoBuild(FETCH_FAILED) and builds.have() == NoBuild(FETCH_FAILED)
        assert len(far.requests) == 1
        assert asked == [(HOST, 443)]                   # one connection: nobody went where it pointed


CHUNKED = b"3\r\nABC\r\n3\r\nDEF\r\n0\r\n\r\n"


@pytest.mark.parametrize("body,declared,headers", [
    pytest.param(CHUNKED, 3, ["Transfer-Encoding: chunked"], id="chunks beside a length of 3"),
    pytest.param(CHUNKED, None, ["Transfer-Encoding: chunked"], id="chunks and no length"),
    pytest.param(b"ABCDEF", 6, ["Transfer-Encoding: identity"], id="a transfer encoding that changes nothing"),
    pytest.param(b"ABCDEF", 3, ["Content-Length: 6"], id="lengths of 3 and of 6"),
    pytest.param(b"ABCDEF", 6, ["Content-Length: 3"], id="lengths of 6 and of 3"),
    pytest.param(b"ABCDEF", 6, ["Content-Length: 6"], id="the same length twice"),
    pytest.param(b"ABCDEF", 3, ["content-length:6"], id="a second length in small letters"),
    # A head http.client's parser stops reading before its end: what comes after is in no field.
    pytest.param(b"ABCDEF", 3, ["a line that is no field", "Content-Length: 6"],
                 id="a length of 3, a line that is no field, a length of 6"),
    pytest.param(b"ABCDEF", 6, ["a line that is no field", "Content-Length: 3"],
                 id="a length of 6, a line that is no field, a length of 3"),
    pytest.param(b"ABCDEF", 6, ["a line that is no field"], id="one length and a line that is no field"),
    pytest.param(b"ABCDEF", None, [" X-More: a", "Content-Length: 6"],
                 id="a first line that continues no field, then one length"),
    pytest.param(b"ABCDEF", None, [": a", "Content-Length: 6"], id="a field with no name, then one length"),
    pytest.param(b"ABCDEF", 3, ["X-More: a\r", "Content-Length: 6"],
                 id="a length of 3, a line ending in two carriage returns, a length of 6"),
    pytest.param(b"ABCDEF", 3, ["X-More: a\x0cb", "Content-Length: 6"],
                 id="a length of 3, a form feed in a value, a length of 6"),
])
def test_an_answer_whose_length_can_be_read_two_ways_is_a_failed_download(tmp_path, monkeypatch, body,
                                                                          declared, headers):
    # Every reading of these answers is a build this table lists: keeping one of them would show.
    table = {P: {sha(b"ABC"): "1", sha(b"ABCDEF"): "2", sha(CHUNKED): "3", sha(CHUNKED[:3]): "4"}}
    names = []
    monkeypatch.setattr(secrets, "token_hex", lambda count: names.append(count) or "0" * 16)
    with Far(answers(200, body, *headers, declared=declared)) as far:
        builds, _ = real(tmp_path, monkeypatch, far, table)
        assert builds.ensure() == NoBuild(FETCH_FAILED)
        assert names == []                              # given up before a temporary file is named
        assert held(tmp_path) == [] and lock_is_free(tmp_path) and closed(far.end)


def sends(data: bytes):
    """A `serve`: reads the request, sends these bytes and hangs up."""
    def serve(connection, side) -> None:
        request_head(connection, side)
        connection.sendall(data)
        connection.shutdown(socket.SHUT_RDWR)
    return serve


@pytest.mark.parametrize("answer", [
    pytest.param(b"HTTP/1.1 200 OK\r\nContent-Length: 0\r\n\r\n", id="a whole answer with a length of 0"),
    pytest.param(b"HTTP/1.1 200 OK\r\nContent-Length: 0\r\n", id="a head cut off after a length of 0"),
    pytest.param(b"HTTP/1.1 200 OK\r\nContent-Length: 0\r\nX-More: a", id="a head cut off in the field after it"),
    pytest.param(b"HTTP/1.1 200 OK\r\nContent-Length: 17\r\n", id="a head cut off after a length of 17"),
    pytest.param(b"HTTP/1.1 200 OK\r\nContent-Length: 17\r\n\r\n" + LISTED[:5], id="a body cut off"),
])
def test_nothing_is_not_a_download(tmp_path, monkeypatch, answer):
    # A build is never empty. A head that stops (the far side hangs up before the empty line) reads,
    # to http.client, as a head that ended there, so "200, a length of 0" is all it takes to look
    # whole. This table lists the empty file, and the five bytes: keeping either would show.
    assert len(LISTED) == 17
    table = {P: {sha(b""): "0", sha(LISTED[:5]): "5", sha(LISTED): VERSION}}
    with Far(sends(answer)) as far:
        builds, _ = real(tmp_path, monkeypatch, far, table)
        assert builds.ensure() == NoBuild(FETCH_FAILED)
        assert held(tmp_path) == [] and lock_is_free(tmp_path) and closed(far.end)     # no file, no note
    # A fresh session finds nothing to honour, and downloads.
    fresh = Builds(tmp_path, table=table, platform=P, fetch=Source(LISTED))
    assert fresh.have() == NoBuild(NOT_FETCHED) and fresh.ensure() == the_build(tmp_path)


@pytest.mark.parametrize("field", [f"Content-Length: {len(LISTED)} ", f"Content-Length: {len(LISTED)}\t",
                                   f"Content-Length:\t {len(LISTED)} \t ", f"Content-Length:{len(LISTED)}"],
                         ids=["a space after the digits", "a tab after the digits", "spaces and tabs around them",
                              "nothing around them"])
def test_spaces_and_tabs_around_the_length_are_not_part_of_it(tmp_path, monkeypatch, field):
    with Far(answers(200, LISTED, field, declared=None)) as far:
        builds, _ = real(tmp_path, monkeypatch, far)
        assert builds.ensure() == the_build(tmp_path)
        assert build_path(tmp_path, LISTED).read_bytes() == LISTED


HEAD = f"HTTP/1.1 200 OK\r\nContent-Length: {len(LISTED)}\r\n".encode()


@pytest.mark.parametrize("serve,ended_by", [
    pytest.param(trickles(HEAD + b"X-More: "), "both", id="a head that trickles"),
    pytest.param(trickles(HEAD + b"X-More: "), "the timer", id="a head that trickles, the timer alone"),
    pytest.param(trickles(HEAD + b"\r\n" + LISTED[:5], 0.5), "both", id="a body that stalls"),
    pytest.param(trickles(HEAD + b"\r\n" + LISTED[:5], 0.5), "the timer", id="a body that stalls, the timer alone"),
    pytest.param(trickles(HEAD + b"\r\n" + LISTED[:5], 0.5), "the socket's own limit",
                 id="a body that stalls, the socket's own limit alone"),
    pytest.param(trickles(HEAD + b"Connection: close\r\n\r\n" + LISTED[:5], 0.5), "both",
                 id="a body that stalls, after an answer that says close"),
    pytest.param(trickles(HEAD + b"Connection: close\r\n\r\n" + LISTED[:5], 0.5), "the timer",
                 id="a body that stalls, after an answer that says close, the timer alone"),
])
def test_a_download_is_given_up_at_the_time_limit_whatever_it_waits_for(tmp_path, monkeypatch, serve, ended_by):
    # The real clock, a real socket, 0.8 s for the download. The head never ends (a byte every
    # 0.05 s, each of them in time for a limit that begins again with every receive), or the body
    # goes quiet 0.5 s in. Either way the session has its answer, and the lock is free, when the
    # 0.8 s are over. Two things end the wait, and each is also tried without the other.
    monkeypatch.setattr(cli_builds, "FETCH_SECONDS", 0.8)
    if ended_by == "the socket's own limit":
        monkeypatch.setattr(threading, "Timer", NoTimer)
    with Far(after_the_request(serve)) as far:
        end = NoLimitOfItsOwn(fileno=far.end.detach()) if ended_by == "the timer" else far.end
        builds, _ = real(tmp_path, monkeypatch, far, end=end)
        began = time.monotonic()
        got = builds.ensure()
        took = time.monotonic() - began
        assert got == NoBuild(FETCH_FAILED)
        assert 0.8 <= took < 1.4
        assert lock_is_free(tmp_path) and held(tmp_path) == [] and closed(end)
        assert len(far.requests) == 1


@pytest.mark.parametrize("clock", ["the real one", "one that stands still"])
def test_a_head_cut_off_at_the_time_limit_is_not_an_answer(tmp_path, monkeypatch, clock):
    # The head so far says 200 and the build's length; it is still coming when the time is over.
    # http.client reads a head that stops as a head that ended, so what came would pass for an
    # answer. Nothing is begun on it: no temporary file is named after the time. With a clock that
    # stands still only the timer knows the time is over.
    monkeypatch.setattr(cli_builds, "FETCH_SECONDS", 0.6)
    if clock == "one that stands still":
        monkeypatch.setattr(cli_builds, "_now", lambda: 1000.0)
    names = []
    monkeypatch.setattr(secrets, "token_hex", lambda count: names.append(count) or "0" * 16)
    with Far(after_the_request(trickles(HEAD + b"X-More: "))) as far:
        builds, _ = real(tmp_path, monkeypatch, far)
        began = time.monotonic()
        assert builds.ensure() == NoBuild(FETCH_FAILED)
        assert 0.6 <= time.monotonic() - began < 1.2
        assert names == []
        assert held(tmp_path) == [] and lock_is_free(tmp_path) and closed(far.end)


def test_what_is_whole_only_after_the_time_is_not_kept(tmp_path, monkeypatch):
    # The download's clock, stood in for. The answer's head takes 121 s, and the body is whole in
    # one receive, the moment it is there.
    clock = [1000.0]
    monkeypatch.setattr(cli_builds, "_now", lambda: clock[0])

    def a_slow_head():
        clock[0] += 121.0

    source = Source(LISTED, on_fetch=a_slow_head)
    builds = make(tmp_path / "late", source)
    assert builds.ensure() == NoBuild(FETCH_FAILED)
    assert held(tmp_path / "late") == [] and source.answers[0].closed
    # In time, it is a download like any other.
    clock[0] = 1000.0
    assert make(tmp_path / "in-time", Source(LISTED)).ensure() == the_build(tmp_path / "in-time")

    # The clock is looked at three times here: when the download begins, after the one receive, and
    # before the file is kept. The last receive came in time; the time is over by the last look.
    readings = iter([1000.0, 1100.0, 1121.0])
    monkeypatch.setattr(cli_builds, "_now", lambda: next(readings))
    builds = make(tmp_path / "just-late", Source(LISTED))
    assert builds.ensure() == NoBuild(FETCH_FAILED)
    assert held(tmp_path / "just-late") == [] and list(readings) == []


@pytest.mark.parametrize("wait", ["for the answer", "for more of the body"])
@pytest.mark.parametrize("left", [0.3, 0.0, -2.0], ids=["0.3 s left", "nothing left", "past the time"])
def test_each_wait_has_the_sockets_own_limit_too(tmp_path, monkeypatch, wait, left):
    # The download's clock, stood in for: it reads 1000 while the download begins (and, for the
    # body, until the answer is there), and from then on the five seconds are over but for
    # `left`. The timer still has its five real seconds, so it is the socket's limit that ends
    # the wait for a far side that never answers, or that sends five bytes of the body and stops.
    monkeypatch.setattr(cli_builds, "FETCH_SECONDS", 5)
    readings = iter([1000.0] * (2 if wait == "for the answer" else 4))
    monkeypatch.setattr(cli_builds, "_now", lambda: next(readings, 1005.0 - left))
    serve = request_head if wait == "for the answer" else after_the_request(
        lambda connection, side: connection.sendall(HEAD + b"\r\n" + LISTED[:5]))
    with Far(serve) as far:
        builds, _ = real(tmp_path, monkeypatch, far)
        began = time.monotonic()
        assert builds.ensure() == NoBuild(FETCH_FAILED)
        took = time.monotonic() - began
        assert max(left, 0) <= took < max(left, 0) + 2.0
        assert lock_is_free(tmp_path) and held(tmp_path) == [] and closed(far.end)


def answers_getaddrinfo(monkeypatch, *addresses) -> list:
    """`socket.getaddrinfo` answers with these addresses; returns what it was asked."""
    asked = []

    def getaddrinfo(host, port, *args, **kwargs):
        asked.append((host, port, args, kwargs))
        return list(addresses)

    monkeypatch.setattr(socket, "getaddrinfo", getaddrinfo)
    return asked


def watched_sockets(monkeypatch) -> list:
    """Every socket a download's limit is told of. Kept referred to, so that one the download
    does not close stays open."""
    watched = []
    watch = cli_builds._Limit.watch

    def watching(limit, sock):
        watched.append(sock)
        watch(limit, sock)

    monkeypatch.setattr(cli_builds._Limit, "watch", watching)
    return watched


NOBODY = (socket.AF_UNIX, socket.SOCK_STREAM, 0, "", b"\0cli-builds-standin-nobody-listens-here")


def test_the_real_connection_is_tls_to_the_host_named(tmp_path, monkeypatch):
    # No certificate here, so no TLS session: what is seen is the first thing the download sends,
    # and that an answer in plain HTTP is not taken. The connection itself is the real one, made
    # to the address the name lookup is made to give: a Unix-domain socket.
    context = cli_builds._context()
    assert context.verify_mode == ssl.CERT_REQUIRED and context.check_hostname is True
    assert context.minimum_version >= ssl.TLSVersion.TLSv1_2

    def serve(connection, side) -> None:
        side.got = connection.recv(65536)
        connection.sendall(f"HTTP/1.1 200 OK\r\nContent-Length: {len(LISTED)}\r\n\r\n".encode() + LISTED)
        while more := connection.recv(65536):
            side.got += more

    watched = watched_sockets(monkeypatch)
    with Listening(serve) as far:
        asked = answers_getaddrinfo(monkeypatch, far.address)
        assert Builds(tmp_path, platform=P).ensure() == NoBuild(FETCH_FAILED)
        assert asked == [(HOST, 443, (), {"type": socket.SOCK_STREAM})]
    assert far.got[:1] == b"\x16"                       # a TLS handshake record: the client's hello
    assert HOST.encode() in far.got and b"http/1.1" in far.got      # for this host, and for HTTP/1.1
    assert b"GET" not in far.got and b"gwscli" not in far.got       # no request in the clear
    assert held(tmp_path) == [] and lock_is_free(tmp_path)
    assert watched and all(closed(sock) for sock in watched)


@pytest.mark.parametrize("ended_by", ["both", "the timer", "the socket's own limit"])
def test_a_handshake_that_trickles_is_given_up_at_the_time_limit(tmp_path, monkeypatch, ended_by):
    # The far side begins a TLS record of 16,000 bytes and sends a byte of it every 0.05 s. As
    # with the answer, two things end the wait and each is tried without the other: the timer
    # has to know the TLS socket before the handshake begins.
    monkeypatch.setattr(cli_builds, "FETCH_SECONDS", 0.8)
    if ended_by == "the timer":
        monkeypatch.setattr(ssl.SSLSocket, "settimeout", lambda self, value: None)
    if ended_by == "the socket's own limit":
        monkeypatch.setattr(threading, "Timer", NoTimer)

    def serve(connection, side) -> None:
        connection.recv(65536)
        trickles(b"\x16\x03\x03\x3e\x80")(connection, side)

    watched = watched_sockets(monkeypatch)
    with Listening(serve) as far:
        answers_getaddrinfo(monkeypatch, far.address)
        began = time.monotonic()
        assert Builds(tmp_path, platform=P).ensure() == NoBuild(FETCH_FAILED)
        assert 0.8 <= time.monotonic() - began < 1.4
        assert held(tmp_path) == [] and lock_is_free(tmp_path)
        assert watched and all(closed(sock) for sock in watched)


def test_the_handshake_has_what_is_left_of_the_time_and_is_not_begun_without_any(tmp_path, monkeypatch):
    # The clock stood in for: a second passes at every look. It is looked at once when the limit
    # is made, once for the connection and once for the handshake.
    clock = [1000.0]

    def a_second_later():
        clock[0] += 1.0
        return clock[0]

    monkeypatch.setattr(cli_builds, "_now", a_second_later)
    begun = []
    do_handshake = ssl.SSLSocket.do_handshake

    def handshake(self, *args):
        begun.append(self.gettimeout())
        return do_handshake(self, *args)

    monkeypatch.setattr(ssl.SSLSocket, "do_handshake", handshake)

    def serve(connection, side) -> None:
        side.got = connection.recv(65536)
        connection.shutdown(socket.SHUT_RDWR)           # the far side hangs up

    for seconds, limits in [(10.0, [8.0]), (1.5, [])]:
        del begun[:]
        clock[0] = 1000.0
        watched = watched_sockets(monkeypatch)
        with Listening(serve) as far:
            answers_getaddrinfo(monkeypatch, far.address)
            limit = cli_builds._Limit(1001.0 + seconds)
            with pytest.raises(OSError) as raised:
                cli_builds._connect(HOST, 443, limit)
            limit.end()
        assert begun == limits and all(closed(sock) for sock in watched)
        if not limits:                                  # half a second for the connection, then none:
            assert raised.type is TimeoutError and far.got == b""       # not a byte was sent
        else:
            assert far.got[:1] == b"\x16"


def test_the_addresses_are_tried_in_turn_each_with_what_is_left_of_the_time(tmp_path, monkeypatch):
    # The clock stood in for: a second passes at every look. Two addresses where nobody listens,
    # then one where somebody does.
    clock = [1000.0]

    def a_second_later():
        clock[0] += 1.0
        return clock[0]

    monkeypatch.setattr(cli_builds, "_now", a_second_later)
    tries = []

    class Socket(socket.socket):
        def connect(self, address):
            tries.append((address, self.gettimeout()))
            super().connect(address)

    monkeypatch.setattr(socket, "socket", Socket)
    watched = watched_sockets(monkeypatch)
    with Listening(lambda connection, side: connection.sendall(b"here")) as far:
        answers_getaddrinfo(monkeypatch, NOBODY, NOBODY, far.address)
        limit = cli_builds._Limit(1011.0)               # the clock reads 1001 here: ten seconds
        try:
            sock = cli_builds._reach(HOST, 443, limit)
            assert sock.recv(4) == b"here"
            assert tries == [(NOBODY[4], 9.0), (NOBODY[4], 8.0), (far.address[4], 7.0)]
            assert [closed(each) for each in watched] == [True, True, False] and watched[2] is sock
        finally:
            limit.end()
        assert closed(sock)

        # Nobody anywhere: the last failure is the one passed on.
        answers_getaddrinfo(monkeypatch, NOBODY, NOBODY)
        del tries[:], watched[:]
        clock[0] = 1000.0
        limit = cli_builds._Limit(1011.0)
        with pytest.raises(ConnectionRefusedError):
            cli_builds._reach(HOST, 443, limit)
        limit.end()
        assert len(tries) == 2 and all(closed(each) for each in watched)

        # The time over after the first try: no address is tried without time left.
        answers_getaddrinfo(monkeypatch, NOBODY, far.address, far.address)
        del tries[:], watched[:]
        clock[0] = 1000.0
        limit = cli_builds._Limit(1002.5)               # 1.5 s: half a second is left at the first try
        with pytest.raises(TimeoutError):
            cli_builds._reach(HOST, 443, limit)
        limit.end()
        assert tries == [(NOBODY[4], 0.5)] and all(closed(each) for each in watched)


def test_an_address_no_socket_can_be_made_for_is_a_failed_try(tmp_path, monkeypatch):
    # A family this machine does not have (IPv6 off in a container, and the lookup still answers
    # with such an address): making the socket fails, and the next address is tried. The socket is
    # never made, so no socket of an Internet family is.
    no_such_family = (socket.AF_INET6, socket.SOCK_STREAM, 6, "", ("2001:db8::1", 443, 0, 0))
    made = []

    class Socket(socket.socket):
        def __init__(self, family=-1, *args, **kwargs):
            if kwargs.get("fileno") is None:            # not the one the listener's accept() wraps
                made.append(family)
            if family == socket.AF_INET6:
                raise OSError(errno.EAFNOSUPPORT, "Address family not supported by protocol")
            super().__init__(family, *args, **kwargs)

    monkeypatch.setattr(socket, "socket", Socket)
    watched = watched_sockets(monkeypatch)
    with Listening(lambda connection, side: connection.sendall(b"here")) as far:
        answers_getaddrinfo(monkeypatch, no_such_family, far.address)
        del made[:]                                     # the listener's own socket
        limit = cli_builds._Limit(cli_builds._now() + 10)
        try:
            sock = cli_builds._reach(HOST, 443, limit)
            assert made == [socket.AF_INET6, socket.AF_UNIX]
            assert watched == [sock] and sock.recv(4) == b"here"
        finally:
            limit.end()
        assert closed(sock)

    # No socket for any address: that failure is the download's.
    answers_getaddrinfo(monkeypatch, no_such_family, no_such_family)
    limit = cli_builds._Limit(cli_builds._now() + 10)
    with pytest.raises(OSError) as raised:
        cli_builds._reach(HOST, 443, limit)
    limit.end()
    assert raised.value.errno == errno.EAFNOSUPPORT
    assert Builds(tmp_path / "none", platform=P).ensure() == NoBuild(FETCH_FAILED)
    assert held(tmp_path / "none") == [] and lock_is_free(tmp_path / "none")


# --- what an interrupted fetch left ------------------------------------------------------------

def test_a_whole_leftover_is_kept_and_a_partial_one_deleted(tmp_path):
    source = Source(THIRD)
    builds = make(tmp_path, source)
    leftover(tmp_path, OTHER, len(OTHER), "aaaaaaaaaaaaaaaa")                # whole: the rename was cut off
    leftover(tmp_path, LISTED[:-1], len(LISTED), "bbbbbbbbbbbbbbbb")         # one byte short
    leftover(tmp_path, LISTED + b"\n", len(LISTED), "cccccccccccccccc")      # longer than declared
    put(cli(tmp_path) / "fetch-whenever.part", LISTED)                       # declares no length
    put(cli(tmp_path) / "fetch--5-dddddddddddddddd.part", LISTED)
    builds.sweep_partials()
    assert held(tmp_path) == [f"gwscli-{sha(OTHER)}"]
    assert build_path(tmp_path, OTHER).read_bytes() == OTHER
    assert mode(build_path(tmp_path, OTHER)) == 0o600
    assert source.fetches == 0

    # Onto a build already there and valid: that one is left untouched, the leftover dropped.
    there = put(build_path(tmp_path, LISTED), LISTED, 0o700)
    inode = there.stat().st_ino
    again = leftover(tmp_path, LISTED, len(LISTED))
    builds.sweep_partials()
    assert there.stat().st_ino == inode and mode(there) == 0o700
    assert not again.exists()

    # Onto a file of that name with other bytes: the name now holds the right bytes.
    put(there, b"something else", 0o700)
    again = leftover(tmp_path, LISTED, len(LISTED))
    builds.sweep_partials()
    assert there.read_bytes() == LISTED and mode(there) == 0o600
    assert not again.exists()
    assert held(tmp_path) == sorted([f"gwscli-{sha(OTHER)}", f"gwscli-{sha(LISTED)}"])
    assert source.fetches == 0


def test_a_leftover_gets_its_name_as_a_file_that_is_not_executable(tmp_path):
    part = leftover(tmp_path, OTHER, len(OTHER))
    os.chmod(part, 0o755)
    make(tmp_path, Source(THIRD)).sweep_partials()
    assert mode(build_path(tmp_path, OTHER)) == 0o600


@pytest.mark.parametrize("anew", [False, True])
def test_a_recovered_listed_leftover_ends_the_fetch(tmp_path, anew):
    leftover(tmp_path, LISTED, len(LISTED))
    source = Source(OTHER)                              # what a fetch would bring now
    builds = make(tmp_path, source)
    got = builds.ensure(anew=anew)
    assert got == the_build(tmp_path)
    assert_listed(got, tmp_path)
    assert source.fetches == 0
    assert held(tmp_path) == [f"gwscli-{sha(LISTED)}"]  # no note


def test_an_unlisted_leftover_is_kept_and_the_fetch_goes_on(tmp_path):
    leftover(tmp_path, OTHER, len(OTHER))
    source = Source(LISTED)
    assert make(tmp_path, source).ensure() == the_build(tmp_path)
    assert source.fetches == 1
    assert held(tmp_path) == sorted([f"gwscli-{sha(OTHER)}", f"gwscli-{sha(LISTED)}"])   # and no note


def test_sweeping_waits_for_the_lock(tmp_path):
    part = leftover(tmp_path, LISTED[:-1], len(LISTED))     # as if another session were downloading it
    builds = make(tmp_path, Source(OTHER))
    with holding_the_lock(tmp_path):
        sweep, _ = in_a_thread(builds.sweep_partials)
        sweep.join(0.3)
        assert sweep.is_alive() and part.exists()
    sweep.join(10)
    assert not sweep.is_alive() and not part.exists()


# --- sessions at once --------------------------------------------------------------------------

class Session:
    """Another session of the plugin: a process of its own that calls ensure() once."""

    def __init__(self, tmp_path, name: str, serves: bytes, table=TABLE, hold: bool = True):
        self.looked = tmp_path / f"{name}.looked"
        body = put(tmp_path / f"{name}.body", serves)
        spec = {"data_dir": str(tmp_path / "data"), "table": table, "platform": P, "serves": str(body),
                "fetch_log": str(tmp_path / "fetches.log"), "looked": str(self.looked),
                "hold_until": str(tmp_path / ("go" if hold else f"{name}.body"))}
        self.process = subprocess.Popen([sys.executable, str(STANDIN), json.dumps(spec)],
                                        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)

    def running(self) -> bool:
        return self.process.poll() is None

    def result(self) -> dict:
        out, err = self.process.communicate(timeout=60)
        assert self.process.returncode == 0, err
        return json.loads(out)

    def end(self) -> None:
        if self.running():
            self.process.kill()
        self.process.communicate()


def fetches(tmp_path) -> int:
    log = tmp_path / "fetches.log"
    return len(log.read_text().splitlines()) if log.exists() else 0


def two_sessions_at_once(tmp_path, serves: bytes) -> tuple[dict, dict]:
    """Start two sessions; the first download lasts until both have looked and one of them is
    downloading. Returns what each got."""
    a, b = Session(tmp_path, "a", serves), Session(tmp_path, "b", serves)
    try:
        wait_for(lambda: fetches(tmp_path) >= 1 and a.looked.exists() and b.looked.exists(),
                 "both sessions to look and one to start the download")
        time.sleep(0.5)             # a session that did not wait for the lock would be downloading by now
        assert fetches(tmp_path) == 1
        assert a.running() and b.running()
        (tmp_path / "go").touch()
        return a.result(), b.result()
    finally:
        a.end()
        b.end()


def test_two_sessions_fetch_once(tmp_path):
    data = tmp_path / "data"
    first, second = two_sessions_at_once(tmp_path, LISTED)
    build = {"build": {"path": str(build_path(data, LISTED)), "sha256": sha(LISTED), "version": VERSION}}
    assert first == build and second == build
    assert fetches(tmp_path) == 1
    assert build_path(data, LISTED).read_bytes() == LISTED
    assert held(data) == [f"gwscli-{sha(LISTED)}"]


def test_two_sessions_fetch_an_unlisted_build_once(tmp_path):
    data = tmp_path / "data"
    first, second = two_sessions_at_once(tmp_path, OTHER)
    assert first == {"no_build": UNLISTED} and second == {"no_build": UNLISTED}
    assert fetches(tmp_path) == 1
    assert held(data) == sorted([f"gwscli-{sha(OTHER)}", unlisted_note(data).name])


def test_a_waiter_takes_what_is_there_when_it_gets_the_lock(tmp_path):
    data = tmp_path / "data"
    part = leftover(data, LISTED[:-1], len(LISTED))     # the lock's holder is in the middle of a download
    with holding_the_lock(data):
        waiter = Session(tmp_path, "waiter", OTHER, hold=False)
        try:
            wait_for(waiter.looked.exists, "the waiter to look and find nothing")
            # Meanwhile the lock's holder installs the build, and it does not start: the holder writes the note
            # under the lock it holds (note_start_failure would wait for it).
            put(build_path(data, LISTED), LISTED)
            put(nostart_note(data, LISTED), json.dumps({"sha256": sha(LISTED), "detail": "exit status 126"}).encode())
            assert waiter.running()
        except BaseException:
            waiter.end()
            raise
    try:
        assert waiter.result() == {"no_build": NO_START}
    finally:
        waiter.end()
    assert fetches(tmp_path) == 0
    # It took the answer before anything else: what was in the folder is as it was.
    assert held(data) == sorted([f"gwscli-{sha(LISTED)}", nostart_note(data, LISTED).name, part.name])


def test_a_session_that_has_its_answer_waits_for_no_lock(tmp_path):
    # have() takes no lock, also when its answer is that nothing was fetched.
    empty = make(tmp_path / "0", Source(OTHER))
    with holding_the_lock(tmp_path / "0"):
        thread, box = in_a_thread(empty.have)
        thread.join(10)
        assert box == [NoBuild(NOT_FETCHED)]
    # ensure() takes none when have() has the answer.
    have_build, no_build, no_platform = tmp_path / "1", tmp_path / "2", tmp_path / "3"
    put(build_path(have_build, LISTED), LISTED)
    assert make(no_build, Source(OTHER)).ensure() == NoBuild(UNLISTED)
    cases = [
        (make(have_build, Source(OTHER)), have_build, the_build(have_build)),
        (make(no_build, Source(OTHER)), no_build, NoBuild(UNLISTED)),
        (make(no_platform, Source(OTHER), platform="plan9-mips"), no_platform, NoBuild(NO_PLATFORM)),
    ]
    for builds, data_dir, expected in cases:
        with holding_the_lock(data_dir):
            calls = [in_a_thread(builds.have), in_a_thread(builds.ensure)]
            if expected == NoBuild(NO_PLATFORM):
                calls.append(in_a_thread(lambda: builds.ensure(anew=True)))
            for thread, box in calls:
                thread.join(10)
                assert box == [expected]


# --- guard 7: only a file at a hash path this release lists, hashed just before, is started ----

def test_ready_makes_the_listed_build_executable_and_gives_its_path(tmp_path):
    builds = make(tmp_path, Source(LISTED))
    build = builds.ensure()
    assert mode(build.path) == 0o600
    path = builds.ready(build)
    assert path == build_path(tmp_path, LISTED)
    assert mode(path) == 0o700
    assert path.read_bytes() == LISTED
    assert subprocess.run([str(path)]).returncode == 0     # the stand-in build starts at that path
    assert builds.ready(build) == path                  # before every start, again
    # A build found on disk by another session of this release is ready the same way.
    os.chmod(path, 0o600)
    other_session = make(tmp_path, Source(OTHER))
    assert other_session.ready(other_session.have()) == path
    assert mode(path) == 0o700


def test_a_file_is_hashed_to_its_end(tmp_path, monkeypatch):
    # Google's program is eleven megabytes and is read a megabyte at a time; the builds here are
    # seventeen bytes. With seven bytes to a read they are three reads long too.
    monkeypatch.setattr(cli_builds, "_CHUNK", 7)
    assert len(LISTED) > 2 * 7
    source = Source(OTHER)
    builds = make(tmp_path, source)
    path = put(build_path(tmp_path, LISTED), LISTED)
    got = builds.have()
    assert got == the_build(tmp_path)                   # found: the whole file hashes to its name
    assert_listed(got, tmp_path)
    assert builds.ready(got) == path and mode(path) == 0o700

    # One byte changed after the first read, in the second and in the last: not that build any more.
    for at in (7, 13, len(LISTED) - 1):
        changed = bytearray(LISTED)
        changed[at] ^= 1
        assert bytes(changed)[:7] == LISTED[:7]
        put(path, bytes(changed))
        with pytest.raises(BuildChanged):
            builds.ready(got)
        assert mode(path) == 0o600                      # and not made executable
        assert builds.have() == NoBuild(NOT_FETCHED)
    assert source.fetches == 0
    path.unlink()

    # What an interrupted fetch left is named by the hash of all of it, and so is a download.
    leftover(tmp_path, LISTED, len(LISTED))
    assert builds.ensure() == the_build(tmp_path) and source.fetches == 0
    assert held(tmp_path) == [f"gwscli-{sha(LISTED)}"]
    assert make(tmp_path / "fresh", Source(LISTED)).ensure() == the_build(tmp_path / "fresh")
    assert build_path(tmp_path / "fresh", LISTED).read_bytes() == LISTED


def test_only_a_listed_hash_path_is_ever_ready(tmp_path):
    source = Source(LISTED)
    builds = make(tmp_path, source)
    build = builds.ensure()
    assert_listed(build, tmp_path)
    assert builds.ready(build) == build.path            # it was ready once, and has started here:
    builds.note_started(build)                          # neither spares the next start its hash

    # One byte of the file changed after it got its name.
    changed = bytearray(LISTED)
    changed[-2] ^= 1
    put(build.path, bytes(changed), 0o600)
    with pytest.raises(BuildChanged):
        builds.ready(build)
    assert mode(build.path) == 0o600                    # and it was not made executable
    # A file at a listed hash's name with other content is not the build, for have() either.
    assert builds.have() == NoBuild(NOT_FETCHED)
    put(build.path, LISTED, 0o600)
    assert builds.have() == build

    # A file that hashes to its own name, but whose hash this table does not list.
    unlisted = Build(put(build_path(tmp_path, OTHER), OTHER), sha(OTHER), "9.9")
    with pytest.raises(BuildChanged):
        builds.ready(unlisted)
    assert mode(unlisted.path) == 0o600
    # It is ready for a release that lists it, and only for that one.
    lists_other = make(tmp_path, Source(THIRD), table={P: {sha(OTHER): "9.9"}})
    assert lists_other.ready(unlisted) == unlisted.path
    with pytest.raises(BuildChanged):
        lists_other.ready(build)
    os.chmod(unlisted.path, 0o600)

    # The listed build's bytes under the same file name in another folder.
    elsewhere = Build(put(tmp_path / "elsewhere" / build.path.name, LISTED), build.sha256, build.version)
    with pytest.raises(BuildChanged):
        builds.ready(elsewhere)
    assert mode(elsewhere.path) == 0o600
    assert mode(build.path) == 0o600
    # A listed hash with another file's path in this folder.
    with pytest.raises(BuildChanged):
        builds.ready(Build(unlisted.path, build.sha256, build.version))
    assert mode(unlisted.path) == 0o600 and mode(build.path) == 0o600
    # The file gone.
    build.path.unlink()
    with pytest.raises(BuildChanged):
        builds.ready(build)
    assert source.fetches == 1


def test_a_build_changed_while_executable_is_not_started_again(tmp_path):
    # Guard 7 where it is observed: at the start. Each stand-in build leaves a line in a file of
    # its own when it runs. The changed one is everything the listed one is but for its bytes:
    # the same path, the same length, the same modification time to the nanosecond, still
    # executable. Only hashing the file again tells them apart.
    first, second = tmp_path / "ran-1", tmp_path / "ran-2"
    listed = f"#!/bin/sh\necho ran >> {first}\n".encode()
    changed = f"#!/bin/sh\necho ran >> {second}\n".encode()
    assert len(changed) == len(listed)
    builds = make(tmp_path, Source(listed), table={P: {sha(listed): VERSION}})
    build = builds.ensure()

    def start() -> None:
        subprocess.run([str(builds.ready(build))], check=True)

    start()
    builds.note_started(build)
    assert (lines(first), lines(second)) == (1, 0) and mode(build.path) == 0o700
    before = os.stat(build.path)
    build.path.write_bytes(changed)                     # in place: the same file, still executable
    os.utime(build.path, ns=(before.st_atime_ns, before.st_mtime_ns))
    after = os.stat(build.path)
    assert (after.st_size, after.st_mtime_ns, after.st_ino, stat.S_IMODE(after.st_mode)) == (
        before.st_size, before.st_mtime_ns, before.st_ino, 0o700)
    try:
        start()                                         # the second start, the way every start goes
    except BuildChanged:
        pass
    assert (lines(first), lines(second)) == (1, 0)      # the changed file did not run
    with pytest.raises(BuildChanged):
        builds.ready(build)
    build.path.write_bytes(listed)
    start()
    assert (lines(first), lines(second)) == (2, 0)


def test_a_file_that_cannot_be_hashed_is_not_ready(tmp_path):
    builds = make(tmp_path, Source(LISTED))
    build = builds.ensure()
    # Nobody may read it (when the tests run as root it is read, and found changed).
    put(build.path, OTHER, 0o000)
    with pytest.raises(BuildChanged):
        builds.ready(build)
    assert mode(build.path) == 0o000 and builds.have() == NoBuild(NOT_FETCHED)
    # A folder where the file should be.
    build.path.unlink()
    build.path.mkdir(mode=0o700)
    with pytest.raises(BuildChanged):
        builds.ready(build)
    assert build.path.is_dir() and builds.have() == NoBuild(NOT_FETCHED)


def test_a_build_removed_just_after_it_was_hashed_is_a_changed_build(tmp_path, monkeypatch):
    # Another session erases the folder (or the file) between the hash and the change of mode.
    builds = make(tmp_path, Source(LISTED))
    build = builds.ensure()
    hashed = cli_builds._sha256_of

    def hashed_then_removed(path):
        got = hashed(path)
        Path(path).unlink()
        return got

    monkeypatch.setattr(cli_builds, "_sha256_of", hashed_then_removed)
    with pytest.raises(BuildChanged):
        builds.ready(build)
    monkeypatch.undo()
    assert held(tmp_path) == []
    with pytest.raises(BuildChanged):
        builds.ready(build)


def test_no_method_gives_a_path_that_is_not_a_listed_hash(tmp_path):
    # In the folder: a valid build this table does not list, and names that only look like builds.
    put(build_path(tmp_path, OTHER), OTHER, 0o700)
    put(cli(tmp_path) / "gwscli-latest", LISTED, 0o700)
    put(cli(tmp_path) / f"gwscli-{sha(LISTED)}.old", LISTED, 0o700)
    put(cli(tmp_path) / f"gwscli-{sha(LISTED)[:-1]}", LISTED, 0o700)
    put(cli(tmp_path) / "gwscli", LISTED, 0o700)
    source = Source(OTHER)
    builds = make(tmp_path, source)
    assert builds.have() == NoBuild(NOT_FETCHED)
    assert builds.ensure() == NoBuild(UNLISTED)
    assert builds.have() == NoBuild(UNLISTED)
    assert builds.ensure(anew=True) == NoBuild(UNLISTED)
    assert source.fetches == 2
    for name in held(tmp_path):
        if name.startswith("gwscli"):
            with pytest.raises(BuildChanged):
                builds.ready(Build(cli(tmp_path) / name, name.removeprefix("gwscli-"), VERSION))
            with pytest.raises(BuildChanged):
                builds.ready(Build(cli(tmp_path) / name, sha(LISTED), VERSION))
    # A build listed for another platform only is not this machine's.
    elsewhere = make(tmp_path, source, table={P: {sha(THIRD): "3"}, "linux-aarch64": {sha(OTHER): "2"}})
    assert elsewhere.have() == NoBuild(NOT_FETCHED)
    with pytest.raises(BuildChanged):
        elsewhere.ready(the_build(tmp_path, OTHER, "2"))
    # With the listed build beside them, every method gives that path and no other.
    source.body = LISTED
    got = [builds.ensure(anew=True), builds.have(), builds.ensure(), builds.ensure(anew=True)]
    for build in got:
        assert_listed(build, tmp_path)
        assert builds.ready(build) == build_path(tmp_path, LISTED)
    assert source.fetches == 3


def test_setup_does_not_take_a_changed_file_for_the_build(tmp_path):
    put(build_path(tmp_path, LISTED), b"not the build", 0o700)
    source = Source(LISTED)
    builds = make(tmp_path, source)
    got = builds.ensure(anew=True)
    assert source.fetches == 1
    assert_listed(got, tmp_path)                        # the name now holds the right bytes
    assert mode(got.path) == 0o600


# --- a build that does not start ---------------------------------------------------------------

def test_a_start_failure_is_remembered_for_that_build_only(tmp_path):
    source = Source(LISTED)
    builds = make(tmp_path, source)
    build = builds.ensure()
    builds.note_start_failure(build, "exit status 126")
    note = nostart_note(tmp_path, LISTED)
    assert held(tmp_path) == sorted([build.path.name, note.name])
    assert json.loads(note.read_text())["detail"] == "exit status 126"
    assert mode(note) == 0o600
    assert builds.have() == NoBuild(NO_START) and builds.ensure() == NoBuild(NO_START)
    assert source.fetches == 1
    # Every session of a release that lists the build reads the note, and fetches nothing.
    fresh_source = Source(OTHER)
    fresh = make(tmp_path, fresh_source)
    assert fresh.have() == NoBuild(NO_START) and fresh.ensure() == NoBuild(NO_START)
    wider = make(tmp_path, fresh_source, table={P: {sha(THIRD): "3", sha(LISTED): VERSION}})
    assert wider.have() == NoBuild(NO_START) and wider.ensure() == NoBuild(NO_START)
    assert fresh_source.fetches == 0
    # A table without that hash ignores the note.
    other_table = {P: {sha(OTHER): "2.0"}}
    other = make(tmp_path, fresh_source, table=other_table)
    assert other.have() == NoBuild(NOT_FETCHED)
    got = other.ensure()
    assert got == the_build(tmp_path, OTHER, "2.0")
    assert_listed(got, tmp_path, other_table)
    assert fresh_source.fetches == 1
    assert other.have() == got


def test_a_build_that_starts_is_taken_before_one_that_does_not(tmp_path):
    table = {P: {sha(LISTED): VERSION, sha(OTHER): "2.0"}}
    put(build_path(tmp_path, LISTED), LISTED)
    put(build_path(tmp_path, OTHER), OTHER)
    source = Source(THIRD)
    builds = make(tmp_path, source, table=table)
    builds.note_start_failure(the_build(tmp_path), "exit status 126")
    assert builds.have() == the_build(tmp_path, OTHER, "2.0")
    assert builds.ensure() == the_build(tmp_path, OTHER, "2.0")
    assert builds.ensure(anew=True) == the_build(tmp_path, OTHER, "2.0")
    builds.note_start_failure(the_build(tmp_path, OTHER, "2.0"), "exit status 126")
    assert builds.have() == NoBuild(NO_START)
    assert isinstance(builds.ensure(anew=True), Build)
    assert source.fetches == 0


def test_started_is_this_objects_memory_and_clears_the_note(tmp_path):
    builds = make(tmp_path, Source(LISTED))
    build = builds.ensure()
    assert not builds.has_started(build)
    builds.note_start_failure(build, "exit status 126")
    assert builds.have() == NoBuild(NO_START)
    before = held(tmp_path)
    builds.note_started(build)
    assert builds.has_started(build)
    assert not nostart_note(tmp_path, LISTED).exists()
    assert held(tmp_path) == [build.path.name]              # the note gone, nothing written
    assert before == sorted([build.path.name, nostart_note(tmp_path, LISTED).name])
    assert builds.have() == build
    # Of that build only, and of this object only.
    assert not builds.has_started(the_build(tmp_path, OTHER))
    assert not make(tmp_path, Source(LISTED)).has_started(build)
    builds.forget_started(build)
    assert not builds.has_started(build)
    builds.forget_started(build)                            # forgetting what is not remembered is nothing
    builds.note_started(build)                              # no note to remove is nothing either
    assert builds.has_started(build)
    # A note written later is on disk again; the memory is a separate fact.
    builds.note_start_failure(build, "changed")
    assert builds.have() == NoBuild(NO_START) and builds.has_started(build)


def test_setup_tries_again_what_failed_and_only_that(tmp_path):
    # After a start-failure note: the build, for the caller to try a start; no fetch.
    data = tmp_path / "nostart"
    source = Source(LISTED)
    builds = make(data, source)
    build = builds.ensure()
    builds.note_start_failure(build, "exit status 126")
    assert builds.ensure() == NoBuild(NO_START)
    got = builds.ensure(anew=True)
    assert got == build
    assert_listed(got, data)
    assert source.fetches == 1                              # the first one; none since
    assert nostart_note(data, LISTED).exists()              # only a start that ended well removes it
    assert builds.ensure() == NoBuild(NO_START)

    # After an unlisted build: nothing on its own, one fetch at set-up.
    data = tmp_path / "unlisted"
    source = Source(OTHER)
    builds = make(data, source)
    assert builds.ensure() == NoBuild(UNLISTED)
    assert builds.ensure() == NoBuild(UNLISTED)
    assert source.fetches == 1
    assert builds.ensure(anew=True) == NoBuild(UNLISTED)    # Google still serves that build
    assert source.fetches == 2
    assert builds.ensure() == NoBuild(UNLISTED)
    assert source.fetches == 2
    source.body = LISTED                                    # Google serves the listed one again
    got = builds.ensure(anew=True)
    assert got == the_build(data)
    assert_listed(got, data)
    assert source.fetches == 3
    assert builds.ensure() == got and builds.have() == got  # a build on disk comes before the note
    assert source.fetches == 3

    # After a failed download: the same.
    data = tmp_path / "failed"
    source = Source(LISTED, declared=len(LISTED) + 1)
    builds = make(data, source)
    assert builds.ensure() == NoBuild(FETCH_FAILED)
    assert builds.ensure() == NoBuild(FETCH_FAILED)
    assert source.fetches == 1
    assert builds.ensure(anew=True) == NoBuild(FETCH_FAILED)
    assert source.fetches == 2
    assert builds.ensure() == NoBuild(FETCH_FAILED)
    assert source.fetches == 2
    # A set-up that then brought an unlisted build: that is what the next look says.
    source.body, source.declared = OTHER, len(OTHER)
    assert builds.ensure(anew=True) == NoBuild(UNLISTED)
    assert source.fetches == 3
    assert builds.ensure() == NoBuild(UNLISTED) and builds.have() == NoBuild(UNLISTED)
    assert source.fetches == 3
    # And one that failed after a note was there says so again.
    source.declared = len(OTHER) + 1
    assert builds.ensure(anew=True) == NoBuild(FETCH_FAILED)
    assert builds.ensure() == NoBuild(FETCH_FAILED)
    assert source.fetches == 4
    source.body, source.declared = LISTED, len(LISTED)
    got = builds.ensure(anew=True)
    assert got == the_build(data)
    assert builds.ensure() == got
    assert source.fetches == 5


# --- the full erase's part ---------------------------------------------------------------------

def filled(tmp_path) -> tuple[Builds, Build]:
    """A cli folder as fetches leave it: the listed build, an unlisted one, a note of each kind and a partial
    download; and the object that fetched the listed build, which has seen it start."""
    builds = make(tmp_path, Source(LISTED))
    build = builds.ensure()
    builds.note_started(build)
    builds.note_start_failure(build, "exit status 126")
    put(build_path(tmp_path, OTHER), OTHER)
    put(unlisted_note(tmp_path), b"{}")
    leftover(tmp_path, b"the first bytes", 99)
    return builds, build


def test_remove_all_takes_everything_but_the_lock(tmp_path):
    builds, build = filled(tmp_path)
    lock = cli(tmp_path) / "fetch.lock"
    locked = lock.stat().st_ino
    assert len(held(tmp_path)) == 5
    assert builds.remove_all() == []
    assert held(tmp_path) == [] and lock.stat().st_ino == locked
    assert builds.remove_all() == []                    # nothing to remove is nothing left
    # A data folder with no cli folder yet: nothing to remove, and no error.
    assert make(tmp_path / "fresh", Source(LISTED)).remove_all() == []


def test_remove_all_forgets_what_this_object_remembered(tmp_path):
    """After a full erase the next transfer goes through every step anew: the fetch, and the `version` run."""
    builds, build = filled(tmp_path)
    assert builds.has_started(build)
    builds.remove_all()
    assert not builds.has_started(build) and builds.have() == NoBuild(NOT_FETCHED)
    # A download of its own that failed.
    source = Source(LISTED, declared=len(LISTED) + 1)
    failed = make(tmp_path / "failed", source)
    assert failed.ensure() == NoBuild(FETCH_FAILED) and failed.ensure() == NoBuild(FETCH_FAILED)
    assert source.fetches == 1                          # remembered: not fetched again
    assert failed.remove_all() == []
    assert failed.have() == NoBuild(NOT_FETCHED)
    source.declared = len(LISTED)
    assert failed.ensure() == the_build(tmp_path / "failed") and source.fetches == 2


def test_remove_all_names_what_would_not_go_and_takes_the_rest(tmp_path):
    assert os.geteuid() != 0, "a folder's mode does not stop the superuser"
    builds, build = filled(tmp_path)
    folder = cli(tmp_path) / "not-the-plugins"          # the plugin makes no folder here, and removes none
    folder.mkdir()
    (folder / "file").write_text("kept")
    assert builds.remove_all() == ["cli/not-the-plugins (Is a directory)"]
    assert held(tmp_path) == ["not-the-plugins"] and (folder / "file").read_text() == "kept"
    assert not builds.has_started(build)                # forgotten all the same
    (folder / "file").unlink()
    folder.rmdir()
    # A folder nothing can be removed from: every entry is named, with the system's words and no path.
    builds, build = filled(tmp_path)
    names = held(tmp_path)
    cli(tmp_path).chmod(0o500)
    try:
        left = builds.remove_all()
    finally:
        cli(tmp_path).chmod(0o700)
    assert left == [f"cli/{name} (Permission denied)" for name in names] and len(names) == 5
    assert held(tmp_path) == names and str(tmp_path) not in "".join(left)
    assert not builds.has_started(build)
    assert builds.remove_all() == [] and held(tmp_path) == []


def test_remove_all_waits_for_the_lock(tmp_path):
    builds, _ = filled(tmp_path)
    with holding_the_lock(tmp_path):
        thread, box = in_a_thread(builds.remove_all)
        thread.join(0.5)
        assert thread.is_alive() and len(held(tmp_path)) == 5       # a fetch is under way: nothing is removed
    thread.join(10)
    assert box == [[]] and held(tmp_path) == []


def test_no_note_is_written_about_a_build_that_is_no_longer_there(tmp_path):
    """Design 6.1: a note is written only when the build itself failed. A build an erase removed while a
    transfer was about to start it did not fail; a note would be held against the same build fetched anew."""
    builds = make(tmp_path, Source(LISTED))
    build = builds.ensure()
    build.path.unlink()
    builds.note_start_failure(build, "its file is not the build that was chosen")
    assert held(tmp_path) == []
    assert builds.ensure() == build and builds.have() == build     # fetched anew, with nothing held against it
    # A folder where the file should be is something there: that is noted.
    build.path.unlink()
    build.path.mkdir()
    builds.note_start_failure(build, "its file is not the build that was chosen")
    assert held(tmp_path) == sorted([build.path.name, nostart_note(tmp_path, LISTED).name])


def test_no_platform_entry_never_fetches(tmp_path):
    put(build_path(tmp_path / "a", LISTED), LISTED)         # a build another platform's table lists
    source = Source(LISTED)
    for data_dir, table in ((tmp_path / "a", TABLE), (tmp_path / "b", TABLE), (tmp_path / "c", {}),
                            (tmp_path / "d", {"plan9-mips": {}})):
        builds = make(data_dir, source, table=table, platform="plan9-mips")
        before = held(data_dir)
        assert builds.have() == NoBuild(NO_PLATFORM)
        assert builds.ensure() == NoBuild(NO_PLATFORM)
        assert builds.ensure(anew=True) == NoBuild(NO_PLATFORM)
        assert held(data_dir) == before
        with pytest.raises(BuildChanged):
            builds.ready(the_build(data_dir))
    assert source.fetches == 0
    assert not (tmp_path / "b").exists()
