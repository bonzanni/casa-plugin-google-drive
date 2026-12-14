"""Path setup: `server/` for the plugin's modules, `server/vendor/` for its
vendored dependencies. Task 8 extends this file."""
import os
import sys

_SERVER = os.path.join(os.path.dirname(__file__), "..", "server")
sys.path.insert(0, _SERVER)
sys.path.insert(1, os.path.join(_SERVER, "vendor"))
