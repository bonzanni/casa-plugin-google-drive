"""The plugin's own first lines of the child process that becomes Google's CLI (design 6.1).

Run as `python -I -S cli_launch.py <parent pid> <note fd> <go fd> <program> <arguments...>`.
It ties the process's life to the plugin's, waits for the plugin's word, marks the
moment and becomes the program, in this same process. It reports on the note
descriptor, one byte at a time:

    S   the next thing is the program
    X   after S: the program could not be executed (the only byte that says something about it)
    G   the parent is gone, or it gave no go
    L   a step of this file's own failed

and after X, G or L it leaves with status 111. Nothing else: no import of the
plugin, no output, no argument in any text. Its command line holds the access
token from the start, as the program's own does: it is the same process.
"""
import os
import sys

ENV_NAMES = ("GWSCLI_TELEMETRY_ENABLED", "HOME", "XDG_CONFIG_HOME", "TMPDIR")
_PR_SET_PDEATHSIG = 1
_SIGKILL = 9


def _leave(note: int, byte: bytes) -> None:
    try:
        os.write(note, byte)
    finally:
        os._exit(111)


def main() -> None:
    note = -1
    try:
        parent, note, go = int(sys.argv[1]), int(sys.argv[2]), int(sys.argv[3])
        program, arguments = sys.argv[4], sys.argv[5:]
        # Neither pipe goes on to the program.
        os.set_inheritable(note, False)
        os.set_inheritable(go, False)
        # Killed when the plugin's process ends, so no transfer goes on unreported.
        import ctypes
        if ctypes.CDLL(None, use_errno=True).prctl(_PR_SET_PDEATHSIG, _SIGKILL, 0, 0, 0) != 0:
            raise OSError(ctypes.get_errno(), "prctl")
    except BaseException:
        _leave(note, b"L")
    try:
        # The signal is not sent for a death that already happened; and the plugin writes its go
        # only once it holds this process's handle, so it can end what it lets start.
        allowed = os.getppid() == parent and os.read(go, 1) == b"1"
    except BaseException:
        allowed = False
    if not allowed:
        _leave(note, b"G")
    try:
        # An explicit environment: Python has added LC_CTYPE to its own.
        environ = {name: os.environ[name] for name in ENV_NAMES if name in os.environ}
        os.write(note, b"S")
    except BaseException:
        _leave(note, b"L")
    try:
        os.execve(program, [program, *arguments], environ)
    except BaseException:
        _leave(note, b"X")


if __name__ == "__main__":
    try:
        main()
    finally:
        os._exit(111)
