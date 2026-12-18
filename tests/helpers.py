"""Shared test helpers."""
import copy
import functools

import anyio


def run(fn, /, **kwargs):
    """Run a coroutine function to completion; async tests are plain `def` tests."""
    return anyio.run(functools.partial(fn, **kwargs))


ASKED = "<the file asked for>"      # an answer's `id` that the fake fills in from the call


class FakeGoogleMcp:
    """Google's MCP server of one service (Drive, Sheets or Docs), as `GoogleMcp.call` answers.

    `answers[tool]` is a result, a list of results given in order, or an
    exception raised when the tool is called. `calls` records each call as
    `(tool, arguments, confirm)`, the
    arguments copied as they were sent; which server took them is the fake's
    own `service`."""

    def __init__(self, service: str = "drive"):
        self.service = service
        self.answers: dict = {}
        self.calls: list[tuple[str, dict, str]] = []

    async def call(self, tool, arguments, *, confirm="none"):
        self.calls.append((tool, copy.deepcopy(arguments), confirm))
        if tool not in self.answers:
            raise AssertionError(f"no answer set for {tool}")
        answer = self.answers[tool]
        if isinstance(answer, list):
            if not answer:
                raise AssertionError(f"no answer left for {tool}")
            answer = answer.pop(0)
        if isinstance(answer, BaseException):
            raise answer
        if isinstance(answer, dict) and answer.get("id") == ASKED:
            answer = {**answer, "id": arguments["fileId"]}      # as Google names the file it was asked for
        return answer


def without_help(stderr: str) -> str:
    """What Google's CLI printed, up to its help text, which follows every error."""
    said, _, rest = stderr.partition("Usage:\n  gwscli ")
    assert rest, "no help text in it"
    return said
