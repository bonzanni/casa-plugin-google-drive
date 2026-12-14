"""server/casa_handoff.py is Casa's own module, copied byte for byte."""
import hashlib
import os

# SHA-256 of casa/rootfs/opt/casa/casa_handoff.py at ha-casa-app tag v0.397.1.
CASA_HANDOFF_SHA256 = "2e33208dc382b37f71982d5e856cad89927be2529f327c7956df6ba8dd75c519"

_PATH = os.path.join(os.path.dirname(__file__), "..", "server", "casa_handoff.py")


def test_the_handoff_module_is_casas_own():
    with open(_PATH, "rb") as f:
        assert hashlib.sha256(f.read()).hexdigest() == CASA_HANDOFF_SHA256
