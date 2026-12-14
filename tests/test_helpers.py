import helpers


def test_run_runs_a_coroutine_with_keywords():
    async def add(a, b):
        return a + b

    assert helpers.run(add, a=1, b=2) == 3
