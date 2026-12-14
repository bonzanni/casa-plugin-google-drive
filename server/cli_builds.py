"""Which build of Google's Workspace CLI (`gwscli`) may ever be run (design 6.1).

The release carries a table of known builds: platform, SHA-256, version. A build
is kept in the data folder under the name of its own content,
`cli/gwscli-<sha256>`. A file gets such a name only when it was downloaded whole
and hashes to it. A session hands out, and makes executable, only the path of a
hash its own table lists for this platform, hashed just before each start. So
sessions of two plugin versions, which share the data folder, cannot hand each
other a build, and neither takes one away from the other: nothing whole is
deleted here.

Standard library only. `Builds.ensure` and `Builds.sweep_partials` block (a lock
that is waited for, a download): async callers run them in a worker thread
(`asyncio.to_thread`), or no running transfer's time limit can fire meanwhile.
"""
from __future__ import annotations

import fcntl
import hashlib
import http.client
import json
import os
import platform as _platform
import re
import secrets
import sys
import time
import urllib.parse
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Iterator

# Platform, then SHA-256 to version. linux x86-64 is the build measured (11,673,751 bytes).
KNOWN_BUILDS: dict[str, dict[str, str]] = {
    "linux-x86_64": {"443a4905c521df18484805fe6e789c02abf79435b4ac8fea3219eb3a3115b1d5": "1.0.6.1026726559"},
}
# The address always serves Google's latest build: there is none per version and no published checksum.
SOURCES = {"linux-x86_64": "https://dl.google.com/workspace-cli/linux/gwscli"}

FETCH_SECONDS = 120

NOT_FETCHED = "Google's file-transfer program has not been downloaded yet"
FETCH_FAILED = "Google's file-transfer program could not be downloaded"
UNLISTED = "Google now serves a build of its file-transfer program that this plugin version does not know"
NO_PLATFORM = "this plugin version knows no build of Google's file-transfer program for this machine"
NO_START = "Google's file-transfer program could not be started on this machine"


def platform_key() -> str:
    return f"{sys.platform}-{_platform.machine()}"


@dataclass(frozen=True)
class Build:
    path: Path
    sha256: str
    version: str


@dataclass(frozen=True)
class NoBuild:
    reason: str     # one of the five sentences above


class BuildChanged(Exception):
    """The file is not, or is no longer, a build this release lists at the path of its hash."""


_GO_ON = NoBuild(NOT_FETCHED)
_LEFTOVER = re.compile(r"fetch-([0-9]+)-[0-9a-f]+\.part")
_CHUNK = 1 << 20
_now = time.monotonic


_Connection = http.client.HTTPSConnection    # TLS, the certificate and the host name checked


class _Get:
    """One GET that was answered 200, as a context manager with `.headers` and `.read1(n)`.

    http.client and not urllib, for two things. It follows no redirect, so nothing comes from
    an address other than the one asked, and nothing without TLS. And every wait can be given
    what is left of the download's time: the connection, the answer, each receive of the body.
    An answer other than 200, and a wait that has no time left, raise.
    """

    def __init__(self, url: str, deadline: float):
        self._deadline = deadline
        self._answer = None
        address = urllib.parse.urlsplit(url)
        self._connection = _Connection(address.netloc, timeout=self._left())
        try:
            self._connection.connect()
            # Kept here: the connection lets go of its socket once an answer says it will close.
            self._socket = self._connection.sock
            self._connection.request("GET", address._replace(scheme="", netloc="").geturl())
            self._socket.settimeout(self._left())
            self._answer = self._connection.getresponse()
            if self._answer.status != 200:
                raise http.client.HTTPException("an answer other than 200")
            self.headers = self._answer.headers
        except BaseException:
            self._close()
            raise

    def read1(self, amount: int) -> bytes:
        self._socket.settimeout(self._left())
        return self._answer.read1(amount)

    def _left(self) -> float:
        left = self._deadline - _now()
        if left <= 0:
            raise TimeoutError("the time for the download is over")
        return left

    def _close(self) -> None:
        if self._answer is not None:
            self._answer.close()
        self._connection.close()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self._close()
        return False


def _sha256_of(path: Path) -> str | None:
    """The SHA-256 of the file's content now; None when there is no such file to read."""
    digest = hashlib.sha256()
    try:
        with open(path, "rb") as file:
            while chunk := file.read(_CHUNK):
                digest.update(chunk)
    except OSError:
        return None
    return digest.hexdigest()


def _declared_length(answer) -> int | None:
    value = answer.headers.get("Content-Length")
    if value is None or not (value.isascii() and value.isdigit()):
        return None
    try:
        return int(value)
    except ValueError:
        return None             # more digits than Python turns into a number: no usable length


def _write_note(path: Path, note: dict) -> None:
    with open(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as out:
        json.dump(note, out)


def _at() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class Builds:
    """The builds in `<data_dir>/cli` as one release sees them: its table, for one platform.

    `fetch(url, deadline)` gives a context manager whose value has
    `.headers.get("Content-Length")` and `.read1(n)`, one receive; `deadline` is on
    `time.monotonic`'s clock. Left out, it is `_Get`, the real download. Tests inject
    a stand-in; nothing else reaches the network.

    The object lives as long as the server's process. It remembers two things that
    are on no disk: that a download of its own failed, and which builds it has seen
    start.
    """

    def __init__(self, data_dir: Path, *, table: dict[str, dict[str, str]] = KNOWN_BUILDS,
                 platform: str | None = None, fetch: Callable | None = None):
        self._platform = platform if platform is not None else platform_key()
        self._listed: dict[str, str] = dict(table.get(self._platform, {}))
        self._cli = Path(data_dir) / "cli"
        self._fetch = fetch if fetch is not None else _Get
        self._fetch_failed = False
        self._started: set[str] = set()

    # --- what there is ---

    def have(self) -> Build | NoBuild:
        """The build this session may use, or why there is none. No network, no lock."""
        if not self._listed:
            return NoBuild(NO_PLATFORM)
        on_disk = self._on_disk()
        if on_disk:
            build, noted = on_disk[0]
            return NoBuild(NO_START) if noted else build
        if self._fetch_failed:
            return NoBuild(FETCH_FAILED)
        if self._unlisted_note().exists():
            return NoBuild(UNLISTED)
        return NoBuild(NOT_FETCHED)

    def ensure(self, *, anew: bool = False) -> Build | NoBuild:
        """`have()`, after one fetch when nothing was fetched yet. Blocks: see the module's text.

        `anew` is set-up, the operator's "try again": a build on disk is given whatever a
        start-failure note says (the caller tries a start; no fetch); without one it fetches,
        whatever an unlisted note or the memory of a failed download says.
        """
        if anew:
            if not self._listed:
                return NoBuild(NO_PLATFORM)
            look = self._on_disk_whatever_noted
        else:
            look = self.have
            got = look()
            if got != _GO_ON:
                return got
        with self._locked():
            got = look()                    # step 1: another session may have brought it, or left a note
            if got != _GO_ON:
                return got
            self._recover_leftovers()       # step 2
            got = look()
            if got != _GO_ON:
                return got
            return self._download()         # steps 3 and 4

    def ready(self, build: Build) -> Path:
        """The path to start, executable, hashed just now. Called immediately before every start."""
        path = self._path_of(build.sha256)
        if build.sha256 not in self._listed or build.path != path or _sha256_of(path) != build.sha256:
            raise BuildChanged("the file is not a build this plugin version lists, at the path of its hash")
        try:
            os.chmod(path, 0o700)
        except FileNotFoundError:
            # Removed since it was hashed a line ago (another session erasing the folder).
            raise BuildChanged("the build is no longer there") from None
        return path

    # --- whether a build starts on this machine ---

    def note_start_failure(self, build: Build, detail: str) -> None:
        """For every session of a release that lists this build: it did not start here."""
        _write_note(self._nostart_note(build.sha256), {"sha256": build.sha256, "detail": detail, "at": _at()})

    def note_started(self, build: Build) -> None:
        self._nostart_note(build.sha256).unlink(missing_ok=True)
        self._started.add(build.sha256)

    def forget_started(self, build: Build) -> None:
        self._started.discard(build.sha256)

    def has_started(self, build: Build) -> bool:
        """Whether this process has seen the build start. Nothing on disk says so."""
        return build.sha256 in self._started

    # --- what an interrupted fetch left ---

    def sweep_partials(self) -> None:
        """Step 2 alone, under the lock. Blocks."""
        with self._locked():
            self._recover_leftovers()

    # --- inside ---

    def _path_of(self, sha256: str) -> Path:
        return self._cli / f"gwscli-{sha256}"

    def _nostart_note(self, sha256: str) -> Path:
        return self._cli / f"nostart-{sha256}.json"

    def _unlisted_note(self) -> Path:
        table_id = hashlib.sha256("".join(sorted(self._listed)).encode()).hexdigest()[:16]
        return self._cli / f"unlisted-{table_id}-{self._platform}.json"

    def _on_disk(self) -> list[tuple[Build, bool]]:
        """This table's builds whose file is there and hashes to its name, each with whether a
        start-failure note exists for it; those without one first."""
        found = []
        for sha256, version in self._listed.items():
            path = self._path_of(sha256)
            if _sha256_of(path) == sha256:
                found.append((Build(path, sha256, version), self._nostart_note(sha256).exists()))
        return sorted(found, key=lambda pair: pair[1])

    def _on_disk_whatever_noted(self) -> Build | NoBuild:
        on_disk = self._on_disk()
        return on_disk[0][0] if on_disk else _GO_ON

    @contextmanager
    def _locked(self) -> Iterator[None]:
        """One session fetches or sweeps at a time. The system releases the lock when the process ends."""
        self._cli.mkdir(parents=True, exist_ok=True)
        fd = os.open(self._cli / "fetch.lock", os.O_RDWR | os.O_CREAT, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            yield
        finally:
            os.close(fd)

    def _recover_leftovers(self) -> None:
        """Step 2. A temporary file as long as the length in its name is a whole download whose
        rename was cut off: it gets its name. Any other is a partial download and is deleted."""
        for part in sorted(self._cli.glob("fetch-*.part")):
            named = _LEFTOVER.fullmatch(part.name)
            whole = named is not None and part.stat().st_size == int(named[1])
            sha256 = _sha256_of(part) if whole else None
            if sha256 is None:
                part.unlink()
            else:
                self._name_by_content(part, sha256)

    def _download(self) -> Build | NoBuild:
        """Steps 3 and 4."""
        whole = self._download_whole()
        if whole is None:
            self._fetch_failed = True
            return NoBuild(FETCH_FAILED)
        self._fetch_failed = False
        part, sha256 = whole
        self._name_by_content(part, sha256)
        if sha256 in self._listed:
            return Build(self._path_of(sha256), sha256, self._listed[sha256])
        _write_note(self._unlisted_note(), {"sha256": sha256, "at": _at()})
        return NoBuild(UNLISTED)

    def _download_whole(self) -> tuple[Path, str] | None:
        """Step 3. A whole download as a closed temporary file with its SHA-256; None, and no
        file, for one that failed, came without a declared length or ended short of it."""
        part = None
        deadline = _now() + FETCH_SECONDS
        try:
            with self._fetch(SOURCES[self._platform], deadline) as answer:
                declared = _declared_length(answer)
                if declared is None:
                    return None
                name = self._cli / f"fetch-{declared}-{secrets.token_hex(8)}.part"
                fd = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                part = name
                digest = hashlib.sha256()
                written = 0
                with open(fd, "wb") as out:
                    while written < declared:
                        # One receive at most, so the clock is looked at between any two:
                        # `read(n)` waits until all n bytes are there, however slowly they come.
                        # The real download ends the receive itself when the time is over.
                        chunk = answer.read1(min(_CHUNK, declared - written))
                        if not chunk or _now() > deadline:
                            break
                        out.write(chunk)
                        digest.update(chunk)
                        written += len(chunk)
                # Closed here, before it gets its name: a file open for writing cannot be executed.
                if written == declared:
                    return part, digest.hexdigest()
        except (OSError, http.client.HTTPException):
            pass
        if part is not None:
            part.unlink(missing_ok=True)
        return None

    def _name_by_content(self, part: Path, sha256: str) -> None:
        """Step 4's rename: a whole file gets the name of its hash, whatever that hash is, not
        executable. A file of that name that hashes to it is left untouched; any other is replaced."""
        named = self._path_of(sha256)
        if _sha256_of(named) == sha256:
            part.unlink()
        else:
            os.chmod(part, 0o600)
            os.replace(part, named)
