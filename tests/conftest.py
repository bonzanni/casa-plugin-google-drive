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
from drive_config import CONFIG, SERVICES  # noqa: E402
from helpers import FakeGoogleMcp  # noqa: E402


@pytest.fixture
def fake():
    """Google's Drive MCP server as the plugin's tools see it."""
    return FakeGoogleMcp()


@pytest.fixture
def fakes(fake):
    """Google's three MCP servers by service: `drive` is `fake`; `sheets` and `docs` are their own."""
    return {"drive": fake, **{name: FakeGoogleMcp(name) for name in SERVICES}}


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


@pytest.fixture
def served(world, fake, fakes, monkeypatch):
    """The server module as a process of `world`: its sign-in a new session on the world's data
    directory, started with the server's own hooks, holding the stored sign-in but not yet in
    service (the first tool call brings it in); `fake` as Google's Drive MCP server and the other
    `fakes` as the clients `_client` builds for Sheets and Docs; its builds an empty
    table (no build for any platform, so nothing is fetched) and its run folders in the data
    directory. A test that needs builds sets `server._builds` before the first call."""
    import server
    from cli_builds import Builds
    from cli_run import RunDirs
    world.restart(on_activate=server._on_activate, on_leave=server._on_leave)
    signin = world.signin()
    monkeypatch.setattr(signin, "google_mcp", lambda **_: fake)
    monkeypatch.setattr(server, "_signin", signin)
    clients = {config.mcp.url: fakes[name] for name, config in SERVICES.items()}
    monkeypatch.setattr(server, "_client", lambda config: clients[config.mcp.url])
    monkeypatch.setattr(server, "_google", None)
    monkeypatch.setattr(server, "_services", {})
    monkeypatch.setattr(server, "_files", None)
    monkeypatch.setattr(server, "_builds", Builds(world.dir, table={}))
    monkeypatch.setattr(server, "_run_dirs", RunDirs(world.dir))
    return world
