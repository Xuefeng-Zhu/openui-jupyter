"""Regression tests for live frames and behavior outside the fixture suite."""

import asyncio

import pytest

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


def test_unindented_multiline_binding_is_preserved_in_batch_stream_and_patch():
    from openui_jupyter.render import Renderer

    patch = 'root = Input("x", null, "text", null,\n$x = $value + "!")'
    original = 'root = Input("old")\n$x = "start"'
    view = Renderer()
    try:
        expected = parse(patch, view.library)
        assert not expected.diagnostics
        stream = StreamingParser(view.library)
        for char in patch:
            stream.push(char)
        assert stream.end() == expected
        view.set_response(original)
        view.apply_patch(patch)
        assert not view.diagnostics
        binding = view.runtime.frame.root.props["value"]
        view.runtime.write_binding(binding, "changed")
        assert view.runtime.state["$x"] == "changed!"
    finally:
        view.close()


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


def test_query_polling_reconciles_interval_without_changing_arguments(library):
    async def scenario():
        calls = []
        polled = asyncio.Event()

        async def sample(args):
            calls.append(args)
            if len(calls) == 2:
                polled.set()
            return len(calls)

        runtime = Runtime(library, tools={"sample": sample})
        try:
            runtime.load(
                'root = Stack([Metric("Sample", result)])\n'
                'result = Query("sample", {limit: 3}, 0, $interval)\n$interval = 0'
            )
            runtime.start()
            await runtime.wait_idle()
            assert calls == [{"limit": 3}]

            runtime.set_state("$interval", 5)
            await asyncio.sleep(0.04)
            assert calls == [{"limit": 3}]

            runtime.set_state("$interval", 0.02)
            await asyncio.wait_for(polled.wait(), timeout=2)
            runtime.set_state("$interval", 0)
            await asyncio.sleep(0.08)
            await runtime.wait_idle()
            assert calls == [{"limit": 3}, {"limit": 3}]
            assert runtime.frame.root.props["children"][0].props["value"] == 2
        finally:
            await runtime.aclose()

    asyncio.run(scenario())


def test_queries_share_active_requests_and_queue_one_refetch(library):
    async def scenario():
        calls = []
        started, refetching = asyncio.Event(), asyncio.Event()
        release, finish = asyncio.Event(), asyncio.Event()

        async def fetch(args):
            calls.append(args)
            count = len(calls)
            signal, gate = (started, release) if count == 1 else (refetching, finish)
            signal.set()
            await gate.wait()
            return f"result {count}"

        runtime = Runtime(library, tools={"fetch": fetch})
        try:
            runtime.load(
                'root = Stack([Text(a), Text(b), Button("Refresh", @Run(b))])\n'
                'a = Query("fetch", {one: 1, two: 2}, "default A")\n'
                'b = Query("fetch", {two: 2, one: 1}, "default B")'
            )
            runtime.start()
            await asyncio.wait_for(started.wait(), timeout=2)
            a, b, button = runtime.frame.root.props["children"]
            assert (a.props["text"], b.props["text"]) == ("default A", "default B")
            assert runtime.query_status("a")["__openui_loading"]
            assert not runtime.query_status("a")["__openui_refetching"]
            await runtime.dispatch(button.props["action"])
            await runtime.dispatch(button.props["action"])
            await asyncio.sleep(0)
            assert len(calls) == 1
            release.set()
            await asyncio.wait_for(refetching.wait(), timeout=2)
            for name in ("a", "b"):
                assert runtime.query_status(name)["__openui_refetching"]
                assert not runtime.query_status(name)["__openui_loading"]
            finish.set()
            await runtime.wait_idle()
            patched = runtime.apply_patch('b = Query("fetch", {two: 2, one: 1}, "new default")')
            assert [node.props["text"] for node in patched.root.props["children"][:2]] == [
                "result 2", "result 2",
            ]
            await runtime.wait_idle()
            assert calls == [{"one": 1, "two": 2}] * 2
        finally:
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


@pytest.mark.parametrize("iterator", ["item", '"item"'])
def test_each_action_captures_item_and_reads_live_state(library, iterator):
    async def scenario():
        runtime = Runtime(library)
        runtime.load(
            f'$prefix = "a"\nroot = Stack(@Each(["x", "y"], {iterator}, '
            "Button(item, @Set($picked, $prefix + item))))"
        )
        assert not runtime.program.unresolved
        assert [row.props["label"] for row in runtime.frame.root.props["children"]] == ["x", "y"]
        runtime.set_state("$prefix", "b")
        action = runtime.frame.root.props["children"][1].props["action"]
        await runtime.dispatch(action)
        assert runtime.state["$picked"] == "by"

    asyncio.run(scenario())


@pytest.mark.parametrize("iterator", ["item", '"item"'])
def test_each_iterator_shadows_query_names_only_in_its_template(library, iterator):
    program = parse(
        'root = Stack([])\nitem = Query("ignored", {}, 0)\nsource = Query("source", {}, [])\n'
        f'rows = Query("rows", {{rows: @Each(source, {iterator}, item + 1)}}, [])',
        library,
    )
    assert program.query_dependencies["rows"] == {"source"}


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


def test_render_adapter_keeps_last_good_view_and_signals_recovery(library):
    errors = []
    runtime = Runtime(library, on_errors=errors.append)
    runtime.load("root = Stack([])")
    assert runtime.render_view(lambda frame: frame.root.type) == "Stack"

    def broken(_frame):
        raise ValueError("could not display")

    assert runtime.render_view(broken) == "Stack"
    assert runtime.render_view(broken) == "Stack"
    assert [[error.code for error in group] for group in errors] == [["render-error"]]
    assert runtime.render_view(lambda frame: frame.root.type) == "Stack"
    assert errors[-1] == ()


def test_failed_function_is_null_inside_computed_array(library):
    def upper(_args):
        raise ValueError("function failed")

    runtime = Runtime(library, functions={"Upper": upper})
    frame = runtime.load('root = Stack([Metric("Count", @Count([@Upper("x")]))])')
    assert frame.root.props["children"][0].props["value"] == 1
    assert [error.code for error in frame.errors] == ["runtime-error"]


def test_bare_custom_function_is_a_reference(library):
    frame = Runtime(library).load('root = Stack([Text(Upper("ignored"))])\nUpper = "reference"')
    assert frame.root.props["children"][0].props["text"] == "reference"
    assert not frame.errors


def test_nested_literal_schema_argument_errors_are_reported_at_parse_time():
    from openui_jupyter.lang import LibrarySpec

    library = LibrarySpec.from_dict(
        {
            "schema": {
                "properties": {"Page": {"$ref": "#/$defs/Page"}},
                "$defs": {
                    "Page": {
                        "properties": {
                            "data": {
                                "type": "object",
                                "properties": {"label": {"type": "string"}},
                                "required": ["label"],
                            }
                        }
                    }
                },
            },
        }
    )
    program = parse("root = Page({label: 10})", library)
    assert [(error.source, error.code, error.path) for error in program.errors] == [
        ("parser", "type-mismatch", "/data/label")
    ]
    assert (program.errors[0].expected, program.errors[0].actual) == ("string", "number")
    assert Runtime(library).load(program).root.props == {}


def test_whitespace_or_partial_comment_does_not_freeze_a_ternary_boundary(library):
    source = 'root = true\n  // comment\n  ? Stack([])\n  : Card("alternate")\n'
    for offset in range(len(source) + 1):
        stream = StreamingParser(library)
        stream.push(source[:offset])
        stream.push(source[offset:])
        assert stream.end() == parse(source, library), offset


def test_parser_reports_static_no_root_and_runtime_reports_computed_no_root(library):
    static = parse("root = 1", library)
    assert [(error.source, error.code) for error in static.errors] == [("parser", "no-root")]
    computed = parse("root = $show ? Stack([]) : null", library)
    assert computed.errors == ()
    runtime = Runtime(library)
    assert [(error.source, error.code) for error in runtime.load(computed).errors] == [
        ("runtime", "no-root")
    ]
    frame = runtime.set_state("$show", True)
    assert frame.root.type == "Stack"
    assert not frame.errors


def test_mutation_rejects_a_second_run_while_loading(library):
    async def scenario():
        started, finish = asyncio.Event(), asyncio.Event()
        calls = []

        async def save(args):
            calls.append(args)
            started.set()
            await finish.wait()
            return "done"

        runtime = Runtime(library, tools={"save": save})
        runtime.load(
            'root = Stack([Button("save", @Run(task)), Text(task.status)])\n'
            'task = Mutation("save", {name: "one"})'
        )
        action = runtime.frame.root.props["children"][0].props["action"]
        first = asyncio.create_task(runtime.dispatch(action))
        await asyncio.wait_for(started.wait(), timeout=2)
        assert runtime.frame.root.props["children"][1].props["text"] == "loading"
        assert not await runtime.dispatch(action)
        finish.set()
        assert await first
        assert runtime.frame.root.props["children"][1].props["text"] == "success"
        assert calls == [{"name": "one"}]
        await runtime.aclose()

    asyncio.run(scenario())


def test_rejected_statements_recover_at_a_following_header(library):
    src = (
        "]]>openui:thought\r\nignore = ()\r\n]]>openui:content\r\n"
        "Here's the UI\r\n```openui\r\n"
        "  malformed line // keep the original text\r\n"
        "  bad = [1,\r\n"
        "    2\r\n"
        "root = Stack([Text(s)])\r\n"
        "broken = true ?\r\n"
        's = "good"\r\n'
        "  noValue =\r\n"
        "```\r\n"
    )
    program = parse(src, library)
    assert list(program.statements) == ["root", "s"]
    assert [(d.line, d.column, d.statement, d.reason) for d in program.diagnostics] == [
        (6, 3, "malformed line // keep the original text",
         "Expected a statement of the form name = expression"),
        (7, 3, "bad = [1,\r\n    2", "Unclosed delimiter, expected ']'"),
        (10, 1, "broken = true ?", "Unfinished conditional expression"),
        (12, 3, "noValue =", "Expected an expression"),
    ]
    runtime = Runtime(library)
    assert runtime.load(src).root.props["children"][0].props["text"] == "good"
    assert runtime.diagnostics == program.diagnostics


def test_streaming_diagnostics_follow_fence_selection_and_batch(library):
    stream = StreamingParser(library)
    raw = 'bogus prose\nbad = [1,\nroot = Stack([Text("raw")])\n'
    assert len(stream.push(raw).diagnostics) == 2
    fenced = '```openui\nroot = Stack([t])\n  broken = 3 +\nt = Text("fenced")\n```'
    for character in fenced:
        stream.push(character)
    final = stream.end()
    assert final == parse(raw + fenced, library)
    assert [(d.line, d.column, d.statement) for d in final.diagnostics] == [
        (6, 3, "broken = 3 +"),
    ]
    assert stream.push('root = Stack([])', final=True).diagnostics == ()


def test_multiline_quotes_brackets_and_ternaries_remain_valid(library):
    program = parse(
        'root = Stack([\nText("a\n'
        'looksLikeAStatement = 7\nb"), t])\n'
        't = false\n ?\n Text("no")\n :\n Text("yes")\n',
        library,
    )
    assert program.diagnostics == ()
    frame = Runtime(library).load(program)
    assert [child.props["text"] for child in frame.root.props["children"]] == [
        "a\nlooksLikeAStatement = 7\nb", "yes",
    ]


def test_sum_and_avg_accumulate_left_to_right_in_binary64(library):
    frame = Runtime(library).load(
        'root = Stack([Metric("sum", @Sum(nums)), Metric("avg", @Avg(nums))])\n'
        'nums = [1e16, 1.5, -1e16]'
    )
    assert [child.props["value"] for child in frame.root.props["children"]] == [2, 2 / 3]


def test_string_access_uses_utf16_and_arrays_coerce_indices(library):
    frame = Runtime(library).load(
        'root = Stack([Metric("length", "😀".length), Text("😀a"[0]), Text("😀a"[1]), '
        'Text("😀a"[2]), Text(items["1"]), Text(items["01"]), Text(items[true])])\n'
        'items = ["zero", "one"]'
    )
    length, *text = frame.root.props["children"]
    assert length.props["value"] == 2
    assert [child.props["text"] for child in text] == ["\ud83d", "\ude00", "a", "one", "one", "one"]


def test_fences_in_multiline_argument_are_text_in_batch_stream_and_patch(library):
    body = "Example:\n```openui\ninner = 123\n```\nEnd"
    source = f'root = Stack([Text(\n"{body}"\n)])'
    expected = parse(source, library)
    stream = StreamingParser(library)
    for char in source:
        stream.push(char)
    assert stream.end() == expected
    runtime = Runtime(library)
    assert runtime.load(expected).root.props["children"][0].props["text"] == body
    runtime.load('root = Stack([Text("old")])')
    assert runtime.apply_patch(source).root.props["children"][0].props["text"] == body


# Visible Text props from lang-core 1d57534 createStreamingParser at each chunk boundary.
@pytest.mark.parametrize(
    ("chunks", "frames"),
    [
        (
            ['root = Text("Raw")\n', "```openui\n", 'root = Text("Fenced', ' text")\n```'],
            ["Raw", "Raw", "Fenced", "Fenced text"],
        ),
        (
            ['root = Text(\n', '"Example:\n```openui', '\ninner = 123\n```', '\nDone")'],
            [
                None,
                "Example:\n```openui",
                "Example:\n```openui\ninner = 123\n```",
                "Example:\n```openui\ninner = 123\n```\nDone",
            ],
        ),
        (
            ['broken = 1 +\n', 'root = Text("Healthy', ' sibling")'],
            [None, "Healthy", "Healthy sibling"],
        ),
    ],
    ids=["late-fence", "embedded-fence", "malformed-statement"],
)
def test_stream_visible_prefixes_match_lang_core(library, chunks, frames):
    stream = StreamingParser(library)
    runtime = Runtime(library)
    for chunk, expected in zip(chunks, frames, strict=True):
        root = runtime.load(stream.push(chunk)).root
        assert (root.props["text"] if root else None) == expected
    assert runtime.load(stream.end()).root.props["text"] == frames[-1]
    assert stream.end() == parse("".join(chunks), library)


def test_patch_keeps_complete_statements_and_reports_an_incomplete_tail(library):
    runtime = Runtime(library)
    runtime.load('root = Stack([Text(title)])\ntitle = "Original"')
    patch = '```openui\ntitle = "Updated"\n  root = Stack([Text("Unfinished'
    frame = runtime.apply_patch(patch)
    assert frame.root.props["children"][0].props["text"] == "Updated"
    [diagnostic] = runtime.diagnostics
    assert (diagnostic.line, diagnostic.column) == (3, 3)
    assert diagnostic.statement == 'root = Stack([Text("Unfinished'


def test_stream_compiles_only_the_changing_tail_until_finalization(library, monkeypatch):
    from openui_jupyter.lang import parser

    names = []
    original = parser._Compiler.compile

    def compile_(compiler, statement):
        names.append(statement.name)
        return original(compiler, statement)

    monkeypatch.setattr(parser._Compiler, "compile", compile_)
    source = 'root = Stack([Text(shared), tail])\nshared = "before"\n'
    source += "".join(f'fixed{i} = Text("{i}")\n' for i in range(100))
    stream = StreamingParser(library)
    stream.push(source + 'tail = Text("')
    names.clear()
    for char in "x" * 25:
        stream.push(char)
    assert names == ["tail"] * 25
    update = 'x" )\nshared = "after"\n'
    frame = Runtime(library).load(stream.push(update))
    assert frame.root.props["children"][0].props["text"] == "after"
    assert stream.end() == parse(source + 'tail = Text("' + "x" * 25 + update, library)
    stream.push(source + 'tail = Text("raw")\n')
    fenced = '```openui\nroot = Stack([Text("fenced")])\n```'
    assert stream.push(fenced).statements.keys() == {"root"}
    assert stream.end() == parse(source + 'tail = Text("raw")\n' + fenced, library)
