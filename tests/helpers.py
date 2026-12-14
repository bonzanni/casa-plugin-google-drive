"""Shared test helpers."""
import functools

import anyio


def run(fn, /, **kwargs):
    """Run a coroutine function to completion; async tests are plain `def` tests."""
    return anyio.run(functools.partial(fn, **kwargs))
