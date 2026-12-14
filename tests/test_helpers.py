import helpers


def test_run_runs_a_coroutine_with_keywords():
    async def add(a, b):
        return a + b

    assert helpers.run(add, a=1, b=2) == 3


def test_the_fake_answers_in_order_and_records_each_call():
    fake = helpers.FakeGoogleMcp()
    fake.answers["search_files"] = [{"files": []}, ValueError("no")]
    fake.answers["get_file_metadata"] = {"id": "f1"}

    assert helpers.run(fake.call, tool="search_files", arguments={"query": "a"}) == {"files": []}
    try:
        helpers.run(fake.call, tool="search_files", arguments={"query": "b"}, confirm="once")
    except ValueError as exc:
        assert str(exc) == "no"
    else:
        raise AssertionError("the exception was not raised")
    assert helpers.run(fake.call, tool="get_file_metadata", arguments={"fileId": "f1"}) == {"id": "f1"}
    assert fake.calls == [("search_files", {"query": "a"}, "none"), ("search_files", {"query": "b"}, "once"),
                          ("get_file_metadata", {"fileId": "f1"}, "none")]


def test_the_fake_records_the_arguments_as_they_were_sent():
    fake = helpers.FakeGoogleMcp()
    fake.answers["update_file"] = {"id": "f1"}
    arguments = {"fileId": "f1", "addParents": ["p1"]}
    helpers.run(fake.call, tool="update_file", arguments=arguments)
    arguments["fileId"] = "f2"
    arguments["addParents"].append("p2")
    assert fake.calls == [("update_file", {"fileId": "f1", "addParents": ["p1"]}, "none")]
