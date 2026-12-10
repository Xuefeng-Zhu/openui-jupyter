"""Regression tests for live frames and behavior outside the fixture suite."""

import asyncio

from openui_jupyter.lang import Runtime, StreamingParser, merge, parse


def test_stream_reconciles_fences_and_provisional_defaults(library):
    stream = StreamingParser(library)
    runtime = Runtime(library)
    first = stream.push('root = Stack([Text($x)])\n$x = "old')
    assert first.incomplete
    assert runtime.load(first).summary()["state"] == {"$x": "old"}
    second = stream.push('"\n```openui\nroot = Stack([Text($x)])\n$x = "new"\n')
    assert runtime.load(second).summary()["state"] == {"$x": "new"}
    runtime.set_state("$x", "typed")
    assert runtime.load(stream.end()).summary()["state"] == {"$x": "typed"}


def test_provisional_duplicate_cannot_replace_completed_statement(library):
    stream = StreamingParser(library)
    program = stream.push('root = Stack([title])\ntitle = Text("first")\ntitle = Text("last')
    runtime = Runtime(library)
    assert runtime.load(program).root.props["children"][0].props["text"] == "first"
    assert runtime.load(stream.end()).root.props["children"][0].props["text"] == "last"


def test_merge_keeps_dependencies_of_tools_and_parses_multiline_patch(library):
    source = 'root = Stack([old])\nold = Text("old")\ndata = Query("find", args, [])\nargs = {}'
    patch = 'root = true\n ? Stack([Text("new")])\n : Stack([])\n'
    program = parse(merge(source, patch), library)
    assert list(program.statements) == ["root", "data", "args"]
    assert Runtime(library).load(program).root.props["children"][0].props["text"] == "new"


def test_query_dependencies_recompute_through_aliases(library):
    async def scenario():
        calls = []

        def find(args):
            calls.append(("find", args))
            return {"rows": [args["term"]]}

        def detail(args):
            calls.append(("detail", args))
            return args["first"]

        runtime = Runtime(library, tools={"find": find, "detail": detail})
        runtime.load(
            '$term = "a"\nroot = Stack([Text(details)])\nfilters = {term: $term}\n'
            'items = Query("find", filters, {rows: []})\n'
            'first = @First(items.rows)\ndetails = Query("detail", {first: first}, "waiting")'
        )
        assert runtime.frame.root.props["children"][0].props["text"] == "waiting"
        runtime.start()
        await runtime.wait_idle()
        assert runtime.frame.root.props["children"][0].props["text"] == "a"
        runtime.set_state("$term", "b")
        await runtime.wait_idle()
        assert runtime.frame.root.props["children"][0].props["text"] == "b"
        assert calls == [
            ("find", {"term": "a"}),
            ("detail", {"first": "a"}),
            ("find", {"term": "b"}),
            ("detail", {"first": "b"}),
        ]
        await runtime.aclose()

    asyncio.run(scenario())


def test_stale_results_cannot_overwrite_newer_query_results(library):
    async def scenario():
        started = asyncio.Event()
        release = asyncio.Event()

        async def find(args):
            if args["term"] == "old":
                started.set()
                await release.wait()
            return args["term"]

        runtime = Runtime(library, tools={"find": find})
        runtime.load(
            '$term = "old"\nroot = Stack([Text(items)])\n'
            'items = Query("find", {term: $term}, "default")'
        )
        runtime.start()
        await started.wait()
        runtime.set_state("$term", "new")
        await asyncio.sleep(0)
        release.set()
        await runtime.wait_idle()
        assert runtime.frame.root.props["children"][0].props["text"] == "new"
        await runtime.aclose()

    asyncio.run(scenario())


def test_query_cycle_keeps_defaults_and_does_not_call_tools(library):
    async def scenario():
        calls = []
        runtime = Runtime(library, tools={"find": calls.append})
        runtime.load(
            'root = Stack([Text(a)])\na = Query("find", {b: b}, "A")\n'
            'b = Query("find", {a: a}, "B")\nc = Query("find", {a: a}, "C")'
        )
        runtime.start()
        await runtime.wait_idle()
        assert not calls
        assert runtime.frame.root.props["children"][0].props["text"] == "A"
        assert [error.code for error in runtime.frame.errors] == ["query-cycle"]
        await runtime.aclose()

    asyncio.run(scenario())


def test_each_action_captures_item_and_reads_live_state(library):
    async def scenario():
        runtime = Runtime(library)
        runtime.load(
            '$prefix = "a"\nroot = Stack(@Each(["x", "y"], "item", '
            "Button(item, @Set($picked, $prefix + item))))"
        )
        runtime.set_state("$prefix", "b")
        action = runtime.frame.root.props["children"][1].props["action"]
        await runtime.dispatch(action)
        assert runtime.state["$picked"] == "by"

    asyncio.run(scenario())


def test_edits_keep_written_state_and_last_good_query_data_on_error(library):
    async def scenario():
        async def find(args):
            if args["choice"] == 2:
                raise ValueError("unavailable")
            return "good"

        runtime = Runtime(library, tools={"find": find})
        runtime.load(
            "$choice = 1\nroot = Stack([Text(result)])\n"
            'result = Query("find", {choice: $choice}, "default")'
        )
        runtime.start()
        await runtime.wait_idle()
        runtime.set_state("$choice", 2)
        await runtime.wait_idle()
        assert runtime.frame.root.props["children"][0].props["text"] == "good"
        assert runtime.frame.errors[0].source == "query"
        runtime.apply_patch('$choice = null\nroot = Stack([Metric("Choice", $choice)])')
        assert runtime.state["$choice"] == 2
        await runtime.aclose()

    asyncio.run(scenario())
