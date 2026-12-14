"""Stand-ins for the tests of cli_builds: Google's download address, and a second session as a process.

Nothing here reaches the network, and nothing here is Google's program. The sockets
are Unix-domain ones (`Far`, `Listening`): the far side of the real download's connection,
for its tests. No socket of an Internet family is made here.

Run as a script it is one session of the plugin in a process of its own: it calls
`Builds.ensure()` once and prints what it got, so the lock the two-session tests
exercise is the real one, between real processes.
"""
from __future__ import annotations

import email.message
import json
import os
import socket
import sys
import threading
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
                 error=None, refuses=None, on_read=None, on_fetch=None):
        self.body = body
        self.declared = declared
        self.piece = piece
        self.breaks_after = breaks_after
        self.error = error
        self.refuses = refuses
        self.on_read = on_read
        self.on_fetch = on_fetch            # the wait for the answer's head
        self.urls: list[str] = []
        self.answers: list[Answer] = []

    @property
    def fetches(self) -> int:
        return len(self.urls)

    def __call__(self, url: str, deadline: float) -> Answer:
        self.urls.append(url)
        if self.on_fetch is not None:
            self.on_fetch()
        if self.refuses is not None:
            raise self.refuses
        declared = len(self.body) if self.declared is SAME else self.declared
        answer = Answer(self.body, declared, piece=self.piece, breaks_after=self.breaks_after,
                        error=self.error, on_read=self.on_read)
        self.answers.append(answer)
        return answer


class Far:
    """The far side of a download's connection, with no network in it: one end of a
    `socket.socketpair()`, which is a pair of Unix-domain sockets. `end` is the end the code
    under test gets; a thread serves the other with `serve(connection, self)`, then waits
    for the near side to end.
    """

    def __init__(self, serve):
        self.end, far = socket.socketpair()
        self.requests: list[str] = []       # the head of a request, when `serve` reads one
        self.got = b""                      # anything else `serve` chooses to keep
        self._serving = _Serving(serve, self, far)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self._serving.stop()
        self.end.close()
        return False


class Listening:
    """The same far side behind a listening socket, for code that makes its own connection:
    a Unix-domain socket with a name in the abstract namespace (no file, no Internet family).
    `address` is what `socket.getaddrinfo` is made to answer with. It serves one connection.
    """

    def __init__(self, serve):
        self.requests: list[str] = []
        self.got = b""
        self._listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self._listener.bind(b"\0cli-builds-standin-" + os.urandom(8).hex().encode())
        self._listener.listen(0)
        self.address = (socket.AF_UNIX, socket.SOCK_STREAM, 0, "", self._listener.getsockname())
        self._serving = None
        self._thread = threading.Thread(target=self._accept, args=(serve,), daemon=True)
        self._thread.start()

    def _accept(self, serve) -> None:
        try:
            far, _ = self._listener.accept()
        except OSError:
            return
        self._serving = _Serving(serve, self, far)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        try:
            self._listener.shutdown(socket.SHUT_RDWR)   # wakes the thread that waits in accept()
        except OSError:
            pass
        self._listener.close()
        self._thread.join(10)
        if self._serving is not None:
            self._serving.stop()
        return False


class _Serving:
    def __init__(self, serve, side, far: socket.socket):
        self._far = far
        self._thread = threading.Thread(target=self._run, args=(serve, side), daemon=True)
        self._thread.start()

    def _run(self, serve, side) -> None:
        with self._far as connection:
            connection.settimeout(5)                    # a near side that never ends is not waited for
            try:
                serve(connection, side)
                while connection.recv(4096):
                    pass
            except OSError:
                pass                        # the near side went away, or the test is over

    def stop(self) -> None:
        try:
            self._far.shutdown(socket.SHUT_RDWR)    # wakes a thread that still waits
        except OSError:
            pass
        self._thread.join(10)


def request_head(connection, side) -> None:
    """Reads one request's head, to its empty line, into `side.requests`."""
    head = b""
    while b"\r\n\r\n" not in head:
        more = connection.recv(4096)
        if not more:
            break
        head += more
    side.requests.append(head.decode("latin-1"))


def answers(status: int, body: bytes = b"", *headers: str, declared=SAME):
    """A `serve`: reads the request, then sends one whole answer. `declared` None leaves the
    Content-Length out, for a test that writes its own framing into `headers`."""
    def serve(connection, side) -> None:
        request_head(connection, side)
        length = len(body) if declared is SAME else declared
        lines = [f"HTTP/1.1 {status} Stand-in"]
        lines += [] if length is None else [f"Content-Length: {length}"]
        lines += [*headers, "", ""]
        connection.sendall("\r\n".join(lines).encode("latin-1") + body)
    return serve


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

    def fetch(url: str, deadline: float) -> Answer:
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
