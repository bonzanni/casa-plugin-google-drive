"""Stand-ins for the tests of cli_builds: Google's download address, and a second session as a process.

Nothing here opens a socket, and nothing here is Google's program.

Run as a script it is one session of the plugin in a process of its own: it calls
`Builds.ensure()` once and prints what it got, so the lock the two-session tests
exercise is the real one, between real processes.
"""
from __future__ import annotations

import email.message
import json
import os
import sys
import time
from pathlib import Path

SAME = object()


class Answer:
    """What the address answers: its headers, then a body that arrives in pieces.

    `read1` is one receive: at most `piece` bytes, after `on_read` (the wait for them).
    `read` is as http.client's: receive after receive until it has all it was asked for,
    or the body ended, however long that takes.
    """

    def __init__(self, body: bytes, declared, *, piece=None, breaks_after=None, error=None, on_read=None):
        self.headers = email.message.Message()
        if declared is not None:
            self.headers["Content-Length"] = str(declared)
        self._body = body
        self._at = 0
        self._piece = piece
        self._breaks_after = breaks_after
        self._error = error
        self._on_read = on_read
        self.closed = False

    def read(self, amount: int) -> bytes:
        assert amount > 0, "the reader asks for a number of bytes, never for the rest"
        data = b""
        while len(data) < amount:
            more = self.read1(amount - len(data))
            if not more:
                break
            data += more
        return data

    def read1(self, amount: int) -> bytes:
        assert amount > 0, "the reader asks for a number of bytes, never for the rest"
        if self._on_read is not None:
            self._on_read()
        end = min(self._at + amount, len(self._body))
        if self._piece is not None:
            end = min(end, self._at + self._piece)
        if self._breaks_after is not None:
            if self._at >= self._breaks_after:
                raise self._error
            end = min(end, self._breaks_after)
        data = self._body[self._at:end]
        self._at = end
        return data

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.closed = True
        return False


class Source:
    """Google's download address: serves chosen bytes with a chosen declared length, and counts the fetches."""

    def __init__(self, body: bytes = b"", *, declared=SAME, piece=None, breaks_after=None,
                 error=None, refuses=None, on_read=None):
        self.body = body
        self.declared = declared
        self.piece = piece
        self.breaks_after = breaks_after
        self.error = error
        self.refuses = refuses
        self.on_read = on_read
        self.urls: list[str] = []
        self.answers: list[Answer] = []

    @property
    def fetches(self) -> int:
        return len(self.urls)

    def __call__(self, url: str) -> Answer:
        self.urls.append(url)
        if self.refuses is not None:
            raise self.refuses
        declared = len(self.body) if self.declared is SAME else self.declared
        answer = Answer(self.body, declared, piece=self.piece, breaks_after=self.breaks_after,
                        error=self.error, on_read=self.on_read)
        self.answers.append(answer)
        return answer


def wait_for(condition, what: str, seconds: float = 30.0) -> None:
    """Poll until `condition()` is true; a test that would otherwise hang fails with `what`."""
    deadline = time.monotonic() + seconds
    while not condition():
        if time.monotonic() > deadline:
            raise AssertionError(f"waited {seconds:.0f} s for {what}")
        time.sleep(0.01)


def _session(spec: dict) -> dict:
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "server"))
    from cli_builds import Build, Builds

    body = Path(spec["serves"]).read_bytes()

    def fetch(url: str) -> Answer:
        with open(spec["fetch_log"], "a") as log:
            log.write(f"{os.getpid()} {url}\n")
        # The download lasts until the test lets it end, so the other session meets the lock held.
        wait_for(Path(spec["hold_until"]).exists, "the test to let the download end", 60.0)
        return Answer(body, len(body))

    class Session(Builds):
        def have(self):
            got = super().have()
            # Tells the test that this session has looked without the lock; the lock comes next.
            Path(spec["looked"]).touch()
            return got

    got = Session(Path(spec["data_dir"]), table=spec["table"], platform=spec["platform"], fetch=fetch).ensure()
    if isinstance(got, Build):
        return {"build": {"path": str(got.path), "sha256": got.sha256, "version": got.version}}
    return {"no_build": got.reason}


if __name__ == "__main__":
    print(json.dumps(_session(json.loads(sys.argv[1]))))
