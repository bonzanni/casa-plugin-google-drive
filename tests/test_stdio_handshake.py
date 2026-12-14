"""The real server process, spoken to over stdio the way Casa's Claude CLI does.

Every other test calls the server module in-process, so none would notice an SDK that stopped answering the
handshake the CLI opens with. Raw newline-delimited JSON-RPC is written here on purpose: it is what the CLI
sends, and it does not depend on the vendored SDK's own client.

The server is a separate process, so the tests' network guard does not cover it. It gets an empty data
directory and settings that name no real OAuth client, and an audit hook in it records every process it
starts and every connection it opens."""
import json
import os
import subprocess
import sys
from pathlib import Path

from test_manifest import _manifest, _qualified

ROOT = Path(__file__).resolve().parent.parent
CLIENT_PROTOCOL = "2025-11-25"
TIMEOUT_S = 30

# Run first in the child: writes the name of each such event to the file named by its first argument.
_AUDIT = """
import os, sys
_log = os.open(sys.argv[1], os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
_SEEN = ("subprocess.Popen", "os.fork", "os.forkpty", "os.posix_spawn", "os.exec", "os.spawn", "os.system",
         "socket.connect", "socket.getaddrinfo", "urllib.Request")
sys.addaudithook(lambda event, args: event in _SEEN and os.write(_log, (event + "\\n").encode()))
"""
_SERVE = _AUDIT + f"""
import runpy
sys.path.insert(0, {str(ROOT / "server")!r})
runpy.run_path({str(ROOT / "server" / "server.py")!r}, run_name="__main__")
"""


def _environment(data_dir) -> dict:
    """What Casa starts the server with, and its three settings."""
    return {
        "PATH": os.environ.get("PATH", ""),
        "PYTHONPATH": str(ROOT / "server" / "vendor"),
        "PYTHONDONTWRITEBYTECODE": "1",
        "GOOGLE_DRIVE_CLIENT_ID": "dummy-client-id.apps.googleusercontent.com",
        "GOOGLE_DRIVE_CLIENT_SECRET": "dummy-secret",
        "GOOGLE_DRIVE_USER_EMAIL": "operator@example.com",
        "CLAUDE_PLUGIN_ROOT": str(ROOT),
        "CLAUDE_PLUGIN_DATA": str(data_dir),
    }


def _child(program: str, data: Path, log: Path, messages: list[dict]) -> list[dict]:
    """Run `program` with `messages` waiting on its input, which ends after them; the lines it answered."""
    done = subprocess.run(
        [sys.executable, "-c", program, str(log)], input="".join(json.dumps(m) + "\n" for m in messages),
        capture_output=True, text=True, env=_environment(data), cwd=str(data), timeout=TIMEOUT_S)
    assert done.returncode == 0, done.stderr
    return [json.loads(line) for line in done.stdout.splitlines()]


def test_the_handshake_lists_the_twenty_five_and_starts_nothing(tmp_path):
    data, log = tmp_path / "data", tmp_path / "events"
    data.mkdir()
    answers = _child(_SERVE, data, log, [
        {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
            "protocolVersion": CLIENT_PROTOCOL, "capabilities": {"roots": {}},
            "clientInfo": {"name": "claude-code", "version": "2.1.293"}}},
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
    ])
    by_id = {answer["id"]: answer for answer in answers if "id" in answer}
    initialized = by_id[1]["result"]
    assert initialized["protocolVersion"] == CLIENT_PROTOCOL
    assert initialized["serverInfo"]["name"] == "google-drive"

    listed = by_id[2]["result"]["tools"]
    names = [tool["name"] for tool in listed]
    assert len(names) == len(set(names)) == 25
    assert {full for name in names for full in _qualified(name)} == set(_manifest()["casa"]["provides_tools"])
    assert not [tool["name"] for tool in listed if not tool.get("description", "").strip()]

    assert log.read_text() == ""                                # no process, no connection
    assert not list(data.rglob("fetch*"))                       # no download of Google's program begun


def test_the_record_of_what_the_server_starts_sees_a_start(tmp_path):
    """The control for the empty record above: the same hook does write down a process and a connection."""
    log = tmp_path / "events"
    program = _AUDIT + """
import socket, subprocess
subprocess.run([sys.executable, "-c", ""], check=True)
with socket.socket(socket.AF_UNIX) as s:
    s.connect_ex("nobody-listens-here")
"""
    _child(program, tmp_path, log, [])
    assert {"subprocess.Popen", "socket.connect"} <= set(log.read_text().split())
