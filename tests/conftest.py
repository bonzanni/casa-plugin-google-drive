"""Path setup: `server/` for the plugin's modules, `server/vendor/` for its
vendored dependencies. Then the sign-in library's fixtures (`no_network` runs
under every test) and Drive's own world."""
import os
import sys

_SERVER = os.path.join(os.path.dirname(__file__), "..", "server")
sys.path.insert(0, _SERVER)
sys.path.insert(1, os.path.join(_SERVER, "vendor"))

import pytest  # noqa: E402

from casa_google_signin.testing.fixtures import *  # noqa: E402,F401,F403
from drive_config import CONFIG  # noqa: E402
from helpers import FakeGoogleMcp  # noqa: E402


@pytest.fixture
def fake():
    """Google's Drive MCP server as the plugin's tools see it."""
    return FakeGoogleMcp()


@pytest.fixture
def world(make_signin_world, fake, monkeypatch):
    """Drive's sign-in world, signed in and in service, with `fake` as the
    client for Google's MCP server and `CLAUDE_PLUGIN_DATA` on its data
    directory (under `tmp_path`)."""
    w = make_signin_world(CONFIG)
    monkeypatch.setenv("CLAUDE_PLUGIN_DATA", str(w.dir))
    w.active()
    signin = w.signin()
    signin.require()
    monkeypatch.setattr(signin, "google_mcp", lambda **_: fake)
    return w
