#!/usr/bin/env python3
"""A stand-in for Google's CLI, for the tests: the only program they ever start. Never the real one.

What it does is its plan: the JSON file `<its own path>.plan`, a list of steps
carried out in order. Standard library only, and no import of the plugin.

    ["mark", path]                  append a line to a file (the proof that it ran)
    ["pid", path]                   write its process id to a file
    ["args", stream]                print its arguments as a JSON list
    ["args_to", path]               write them, as a JSON list, to a file
    ["ids", stream]                 print its process, parent, group and session ids as JSON
    ["environ", stream]             print the environment it was started with, from /proc/self/environ
    ["cwd", stream]                 print its working directory
    ["fds", stream]                 print the descriptors it holds
    ["write", stream, text]         write the text, at once
    ["write_hex", stream, hex]      write those bytes
    ["fill", stream, count]         write `count` bytes of "."
    ["stdin_to", path]              read standard input to its end, into a file
    ["close_stdin"]
    ["sleep", seconds]
    ["grandchild", {...}]           start a process that sleeps `seconds` and holds this one's output
                                    pipes; `leave_group` puts it in a session of its own; `pid` is
                                    the file its process id is written to
    ["kill_self", signal]           end by that signal
    ["exit", status]

`stream` is 1 (standard output) or 2 (standard error). Without an "exit" it ends with status 0.
"""
import json
import os
import subprocess
import sys
import time


def _write(stream: int, data: bytes) -> None:
    while data:
        data = data[os.write(stream, data):]


def _grandchild(spec: dict) -> None:
    child = subprocess.Popen(
        [sys.executable, "-c", "import sys, time; time.sleep(float(sys.argv[1]))", str(spec["seconds"])],
        stdin=subprocess.DEVNULL, start_new_session=bool(spec.get("leave_group")))
    with open(spec["pid"], "w") as out:
        out.write(str(child.pid))


def main() -> int:
    with open(sys.argv[0] + ".plan") as file:
        plan = json.load(file)
    for do, *rest in plan:
        if do == "mark":
            with open(rest[0], "a") as out:
                out.write("ran\n")
        elif do == "pid":
            with open(rest[0], "w") as out:
                out.write(str(os.getpid()))
        elif do == "args":
            _write(rest[0], (json.dumps(sys.argv[1:]) + "\n").encode())
        elif do == "args_to":
            with open(rest[0], "w") as out:
                json.dump(sys.argv[1:], out)
        elif do == "ids":
            ids = {"pid": os.getpid(), "parent": os.getppid(), "group": os.getpgid(0), "session": os.getsid(0)}
            _write(rest[0], (json.dumps(ids) + "\n").encode())
        elif do == "environ":
            with open("/proc/self/environ", "rb") as file:
                pairs = [item.split(b"=", 1) for item in file.read().split(b"\0") if item]
            _write(rest[0], (json.dumps({k.decode(): v.decode() for k, v in pairs}) + "\n").encode())
        elif do == "cwd":
            _write(rest[0], (os.getcwd() + "\n").encode())
        elif do == "fds":
            held = sorted(int(name) for name in os.listdir("/proc/self/fd"))
            _write(rest[0], (json.dumps(held) + "\n").encode())
        elif do == "write":
            _write(rest[0], rest[1].encode())
        elif do == "write_hex":
            _write(rest[0], bytes.fromhex(rest[1]))
        elif do == "fill":
            _write(rest[0], b"." * rest[1])
        elif do == "stdin_to":
            with open(rest[0], "wb") as out:
                while chunk := os.read(0, 65536):
                    out.write(chunk)
        elif do == "close_stdin":
            os.close(0)
        elif do == "sleep":
            time.sleep(rest[0])
        elif do == "grandchild":
            _grandchild(rest[0])
        elif do == "kill_self":
            os.kill(os.getpid(), rest[0])
            time.sleep(30)
        elif do == "exit":
            return rest[0]
        else:
            raise SystemExit(f"cli_standin: no such step {do!r}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
