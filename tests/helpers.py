"""Shared test helpers."""
import copy
import functools

import anyio


def run(fn, /, **kwargs):
    """Run a coroutine function to completion; async tests are plain `def` tests."""
    return anyio.run(functools.partial(fn, **kwargs))


class FakeGoogleMcp:
    """Google's MCP server, as `GoogleMcp.call` answers.

    `answers[tool]` is a result, a list of results given in order, or an
    exception raised when the tool is called. `calls` records each call as
    `(tool, arguments, confirm)`, the
    arguments copied as they were sent."""

    def __init__(self):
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
        return answer
