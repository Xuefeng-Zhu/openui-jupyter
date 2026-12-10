"""Regression tests for live frames and behavior outside the fixture suite."""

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
