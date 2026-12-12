# OpenUI Jupyter

[![CI](https://github.com/Xuefeng-Zhu/openui-jupyter/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/Xuefeng-Zhu/openui-jupyter/actions/workflows/ci.yml)
[![PyPI version](https://img.shields.io/pypi/v/openui-jupyter)](https://pypi.org/project/openui-jupyter/)
[![Python 3.10, 3.11 and 3.12](https://img.shields.io/badge/python-3.10%20%7C%203.11%20%7C%203.12-blue)](#install)
[![Open demo in Binder](https://mybinder.org/badge_logo.svg)](https://mybinder.org/v2/gh/Xuefeng-Zhu/openui-jupyter/main?labpath=examples%2Fdemo.ipynb)

**AI answers in your notebook as real widgets wired to your Python.** Stream OpenUI Lang
into native Jupyter controls, query a pandas DataFrame from a dropdown, or submit a form
back to a Python function. With `Chat`, buttons can ask the model follow-up questions
and each answer gets its own interactive view.

[Watch the 75-second demo](https://youtu.be/mQqUyNqZsQk) · [Burn the Chat Renderer entry](https://www.burnthechat.com/?project=28ae9594-aab6-4aae-9a8e-2028c47303e7)

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/screenshots/dashboard-dark.png">
  <img alt="OpenUI dashboard in JupyterLab with delivery metrics and a chart" src="docs/screenshots/dashboard-light.png">
</picture>

## Install

Requires Python 3.10 or later. For a fresh local JupyterLab setup, clone the repository
and run these commands from its root in your Python environment.

```bash
git clone https://github.com/Xuefeng-Zhu/openui-jupyter.git
cd openui-jupyter
python -m venv .venv
source .venv/bin/activate
python -m pip install -r binder/requirements.txt
python -m jupyterlab examples/demo.ipynb
```

On Windows PowerShell, activate with `.venv\Scripts\Activate.ps1`.
The same requirements file configures Binder. Once installed, the examples run
locally without an API key. To install the current fixes from this Git checkout
into an existing JupyterLab kernel environment, run this from the repository root:

```bash
python -m pip install ".[render,charts,dataframes]"
```

[PyPI](https://pypi.org/project/openui-jupyter/) serves **0.1.0**. That release
can enable actions after a provider ends a partial response with `length` or
`content_filter`. The Git checkout reports the interruption and keeps actions disabled.

```bash
python -m pip install "openui-jupyter[render,charts,dataframes]==0.1.0"
```

For headless parsing and evaluation, install the package without extras.

### Build and install the renderer wheel

From the checkout, use Python 3.10+ and pip to build a wheel and install it
in a fresh environment. These Bash commands leave the wheel in `$work/dist`
for use in another project.

```bash
work=$(mktemp -d)
python -m pip wheel --no-deps --wheel-dir "$work/dist" .
python -m venv "$work/consumer"
wheel=("$work"/dist/*.whl)
"$work/consumer/bin/python" -m pip install "${wheel[0]}[render]"
"$work/consumer/bin/python" -I tests/check_examples.py hello
```

The `render` extra supplies IPython, ipywidgets, anywidget, Markdown rendering
and Matplotlib. The wheel includes the component schema, Lucide icons and
widget JavaScript. The last command runs the notebook example below and checks
the native widget content. To see it interactively, install the same wheel with
`[render]` in a Jupyter kernel and run the cell there. The full demo also uses
`charts` for bqplot and `dataframes` for pandas.

## Quickstart

Open the [demo in Binder](https://mybinder.org/v2/gh/Xuefeng-Zhu/openui-jupyter/main?labpath=examples%2Fdemo.ipynb)
or use the local setup above. Choose **Run → Run All Cells**, then try these examples.

- In [demo.ipynb](examples/demo.ipynb), watch the dashboard appear as OpenUI Lang
  streams in. Enter `Confirm Reno pickup`, click **Save note** once and rerun
  the state cell to see the submitted value and one saved note. Select **Mountain**
  to refresh the table with Reno and Salt Lake City.
- In [custom_component.ipynb](examples/custom_component.ipynb), move the slider
  and click **Record** to send its value to a Python callback.
- In [quickstart.ipynb](examples/quickstart.ipynb), use the cell magic and stream a
  short response directly from Python.

Leave `OPENUI_API_KEY` and `OPENUI_MODEL` unset for the offline demo.

To export the completed dashboard program, run this in the demo kernel.
The file contains OpenUI Lang source. Live widget state and Python callbacks
stay in the kernel.

```python
from pathlib import Path

Path("dashboard.oui").write_text(dashboard.source, encoding="utf-8")
```

### Render in a notebook cell

```python
from IPython.display import display
from openui_jupyter.render import Renderer

view = Renderer()
display(view)
view.push("root = Stack([title])\n")
view.push('title = TextContent("**Hello from OpenUI**")')
view.end()
```

Use `view.set_response(program)` for a complete response or `await view.wait_idle()`
to wait for any active queries and actions. Unresolved children appear as their
references resolve, and a selected tab or accordion page stays selected when
earlier siblings arrive.

The renderer follows the notebook's light or dark theme, including chart colors.
Use `Renderer(theme="light")` or `Renderer(theme="dark")` for a fixed theme.

### Errors and retry

Query and render failures appear above the widget content. A failed query keeps
its last successful result or its declared default. Use **Retry** after the tool
is available again. When a custom component factory fails, its last successful
widget stays visible and healthy siblings continue to update.

`Renderer(on_error=callback)` or `view.on_error(callback)` receives a tuple of
`OpenUIError` objects whenever the diagnostics change. Each error carries a
`source`, `code`, and `message`, plus a statement ID or tool name when available.
A factory failure includes the failing widget's `component_id`. Type mismatches
include the expected and actual types when available.
An empty tuple signals full recovery. If a model stream is interrupted or ends
at the token limit or a content filter, `view.stream_status` becomes `"failed"`.
Any partial answer stays visible with its actions and queries disabled.

### Parser diagnostics

Inspect `view.diagnostics`, `runtime.diagnostics`, or
`openui_jupyter.lang.parse(source, spec).diagnostics` to find rejected statements.
Each `ParseDiagnostic` has a one-based `line` and `column` in the original input,
the rejected `statement` text, and a `reason`. Final rejected statements also
reach `on_error` with a source range. Patch coordinates refer to the patch input.
A patch applies its complete statements and reports a truncated final statement.

## Cell magic

Load the extension in a notebook cell.

```ipython
%load_ext openui_jupyter
```

Render literal OpenUI Lang in another cell.

```text
%%openui --raw
root = Stack([CardHeader("Offline preview"), TextContent("Powered by ipywidgets.")])
```

To generate and stream a UI, put a question in the cell body.

```text
%%openui
Show a compact dashboard with example delivery metrics and a bar chart.
```

Set `OPENUI_MODEL`, `OPENUI_API_KEY`, and, for a custom endpoint, `OPENUI_BASE_URL`
in the kernel environment. The base URL defaults to OpenAI. The magic also supports
`--model`, `--base-url` (alias `--endpoint`), `--preset`, `--tools` with the name of
a notebook variable, and `--dataframes`.

| Preset | OpenAI-compatible base URL |
| --- | --- |
| `gateway` (OpenUI Gateway) | `https://api.thesys.dev/v1` |
| `nebius` (Nebius Token Factory) | `https://api.tokenfactory.nebius.com/v1` |
| `openai` | `https://api.openai.com/v1` |
| `ollama` or `local` | `http://localhost:11434/v1` |

From Python, use `await LLM().render(view, question)` with
`from openui_jupyter.llm import LLM`. `LLM` and `Chat` accept explicit
`model=`, `api_key=`, `base_url=`, and `preset=` settings. For a local endpoint that
accepts unauthenticated requests, use `api_key=""`. The client streams Chat Completions
through httpx and uses the system instructions generated by `openui_jupyter.prompt()`.

### Edit an existing view

Run `await LLM().edit(view, "Make the bar chart horizontal")` to send the current
`view.source` and an edit instruction to the model. The current view stays visible
with its inputs and action buttons disabled while the patch streams. The method
returns the patch text and applies it in place after the stream finishes.
If the edit is interrupted, the previous view becomes interactive again.
To replay a saved patch offline, pass it to `view.apply_patch(patch_source)`.

Both methods retain form values and bindings and reuse results from unchanged
queries with the same inputs. The demo notebook includes an offline chart edit.

## Chat

```python
from IPython.display import display
from openui_jupyter.chat import Chat

chat = Chat()
display(chat)
await chat.ask(
    "Show a packing checklist with a button that asks for a carry-on version."
)
```

Type in the chat box or click a button with an `@ToAssistant` action to continue.
Chat sends the action's message, form values, and any action context to the model.
Use `chat.answers` to access the rendered views and `chat.messages` to read the
conversation history.

For `@OpenUrl`, Chat shows a clickable HTTP(S) link beneath the answer. Pass
`Chat(on_action=callback)` to handle `open_url` and custom events in Python
instead. The callback can be synchronous or asynchronous and receives the same
event dictionary as `Renderer.on_action`, including `params` and `formState`.
Use `Chat(library=spec, on_action=callback)` when the program uses actions declared
in a custom `LibrarySpec`. Buttons with `@ToAssistant` still continue the chat.

## Custom components

Start with `Library()` to add native widgets, Python functions, and actions to
the bundled library. A component's `params` is a JSON Schema object. Its
`properties` order determines positional arguments. Pass a readable
`signature` to describe binding props with `$binding<type>`.

```python
import ipywidgets as widgets
from IPython.display import display

from openui_jupyter import Library, prompt
from openui_jupyter.render import ComponentContext, Renderer

library = Library()

@library.component(
    "Progress", description="Completion percentage.", group="Notebook",
    params={"type": "object", "properties": {"percent": {"type": "number"}},
            "required": ["percent"]},
)
def progress(ctx: ComponentContext, props) -> widgets.IntProgress:
    bar = ctx.widget(widgets.IntProgress, min=0, max=100)
    bar.value = int(props["percent"])
    return bar

view = Renderer(library)
view.set_response("root = Progress(65)")
display(view)
```

Get reusable widget models with `ctx.widget()` and use distinct keys for multiple
widgets. Render a child slot with `ctx.children("slot_name")` or a nested path
such as `ctx.children("content.buttons.0")`. Child widgets inherit `ctx.form`.
Read a binding with `ctx.read(prop)` and register a widget with
`ctx.bind(widget, binding, rules={"required": True})`. For an unbound field, use
`ctx.read_field(field)` and `ctx.register_field(widget, field)`.
Use `ctx.on_click(button, action)` for a button created with `ctx.widget()`.

Factories run on each render by default. Set `memoize=True` on `Library.component`
when the factory's output depends only on its props and context reads.

`prompt(library=library)`, `LLM.render(view, ...)`, and `Chat(library=library)`
include the registered signatures in their system prompt. `Library.function()`
registers a synchronous callback that takes named arguments as a dict.
`Library.action()` declares an event for the renderer or Chat `on_action`
callback. The [offline custom component notebook](examples/custom_component.ipynb)
shows a custom widget, an `@function`, and a custom action in one raw program.

## Python tools and form state

Pass a callable, a list of callables, or a name-to-callable mapping as `tools=`
on `Renderer` or `Chat`. OpenUI calls tools through `Query` and `Mutation`. The
model prompt includes tool names, signatures, and docstrings.

```python
from IPython.display import display
from openui_jupyter.render import Renderer

notes = []


def save_note(note: str) -> str:
    """Append a note to the notebook's log."""
    notes.append(note)
    return note


view = Renderer(tools=[save_note])
view.set_response("""
root = Stack([form])
form = Form("notes", buttons, [control])
buttons = Buttons([Button("Save", @Run(save))])
control = FormControl("Note", Input("note", "Write a note", "text", {required: true}, $note))
$note = ""
save = Mutation("save_note", {note: $note})
""")
display(view)
```

After typing, read `view.state["forms"]["notes"]["note"]` or `view.state["$note"]`.
The **Save** button appends the note to `notes`. Register a sync or async callback
with `view.on_action(callback)` to handle emitted events, such as a form button's
`@ToAssistant` action. You can combine actions with
`Action([@Run(save), @ToAssistant("Note saved")])`.

To restore bindings and form values in a fresh view, pass `Renderer(initial_state=view.state)`
before loading the program. Queries use the restored values on their first fetch.
`on_state_change=callback` receives the same snapshot shape when state changes.

With `Renderer(dataframes=True)`, `Chat(dataframes=True)`, or `%%openui --dataframes`,
a DataFrame named `sales` becomes `query_sales`. Pass equality filters in `where`,
select `columns`, or supply a row `limit`. The result has `rows` and a matching
row count `total`. A bound argument such as `$region` reruns the query when its
value changes.

```text
data = Query("query_sales", {where: {region: $region}, columns: ["product"], limit: 10}, {rows: []})
```

### MCP tools

Use `MCPTools` with an initialized Python MCP SDK session. Keep the session
open while the renderer can send queries or mutations.

```python
from openui_jupyter.render import Renderer
from openui_jupyter.tools import MCPTools

tools = await MCPTools.from_session(session)
view = Renderer(tools=tools)
```

The adapter includes discovered tool schemas in the prompt and prefers
structured results when available. MCP-reported errors appear in the
query or mutation diagnostics.

### Accessibility

`FormControl` supplies the native label for single inputs such as text fields
and dropdowns, with its hint and any current validation message included in the
native description. Validation messages also appear as inline alerts. Fields
and submit buttons follow their rendered order in the keyboard tab sequence.
Read-only `Table` values use HTML tables with column headers. Tables with widget
cells keep those cells interactive.

## Conformance

See the [conformance checks and related tests](CONFORMANCE.md).

The vendored fixture suite targets [OpenUI Lang 1.0][language-spec]. Level 1 covers
syntax, evaluation, intermediate streaming frames, final streaming equivalence,
edits, round trips, and validation. Level 2 replays clicks and input changes through both the
headless runtime and the ipywidgets renderer and checks tool calls in order.

| Suite | Passing |
| --- | ---: |
| Full suite, including Chromium | 189 / 189 |
| Level 1 program fixtures | 59 / 59 |
| Level 2 headless interaction fixtures | 12 / 12 |
| Level 2 native ipywidgets interaction fixtures | 12 / 12 |

To check the distribution from a clean checkout with Bash, uv and Python
3.10–3.12, start with an empty `dist/` directory. The first command caches
the locked dependencies. The remaining commands build the wheel from the
source archive and run Hello and the offline demo in separate temporary
environments.

```bash
uv sync --locked --no-install-project --no-build --extra charts --group ci
source .venv/bin/activate
uv build --offline --no-build-isolation
bash tests/check_distribution.sh
```

The optional browser test uses a local JupyterLab server and Playwright Chromium.
It replays a response without model access and checks text growth, late siblings,
widget identity, focus during text updates and sibling insertion, query results,
form keyboard order, editor labels, modal dismissal, and theme changes.
Pytest skips the replay when JupyterLab, Playwright, or Chromium is unavailable.

```bash
python -m pip install jupyterlab ipykernel playwright pytest
python -m playwright install chromium
python -m pytest -q -m browser tests
```

On Linux, use `python -m playwright install --with-deps chromium` if Chromium
needs system libraries.

[language-spec]: https://github.com/thesysdev/openui/blob/1e48099628c80956c88a495553ab64945b6db6cb/spec/language.md

## Component coverage

The table lists all 82 components in the bundled default library and the two
follow-up components from the upstream chat library.

| OpenUI components | Jupyter representation |
| --- | --- |
| `Stack`, `Card` | Flexbox ipywidgets `Box` with theme-aware card styles |
| `CardHeader`, `InlineHeader`, `Label` | Text and headings in `HTML` widgets |
| `TextContent`, `MarkDownRenderer` | Markdown rendered in `HTML` widgets |
| `Callout`, `TextCallout` | Styled `HTML` banners with status semantics |
| `Image`, `ImageBlock`, `ImageGallery` | Images in `HTML` widgets |
| `ImageText`, `ImageTextLarge` | Images and text in `HTML` widgets |
| `CodeBlock`, `Separator` | Preformatted code and rules in `HTML` widgets |
| `Table`, `Col` | HTML tables for read-only values, `GridBox` for widget cells |
| `EditableTable` | `GridBox` with text, number, date and dropdown editors and a save button |
| `BarChart`, `HorizontalBarChart`, `SingleStackedBarChart` | bqplot bars or Matplotlib in an `Output` widget |
| `LineChart`, `AreaChart` | bqplot lines or filled lines, with a Matplotlib fallback |
| `PieChart` | bqplot pie or donut marks, with a Matplotlib fallback |
| `ScatterChart` | bqplot scatter marks, with a Matplotlib fallback |
| `RadarChart`, `RadialChart` | Matplotlib polar plots in `Output` widgets |
| `Series`, `ScatterSeries`, `Point`, `Slice` | Data signatures for chart values, with no standalone controls |
| `Form`, `FormControl` | `Box` and `VBox` layout with field labels, hints and validation feedback |
| `Input`, `TextArea` | `Text`, `Password` and `Textarea` widgets |
| `Select`, `SelectItem` | `Dropdown` and its options |
| `DatePicker` | One date picker, or a pair for a range |
| `Slider` | `FloatSlider` or `FloatRangeSlider` |
| `CheckBoxGroup`, `CheckBoxItem` | `VBox` of native checkboxes |
| `SwitchGroup`, `SwitchItem` | `VBox` of native checkboxes |
| `RadioGroup`, `RadioItem` | `RadioButtons` and its options |
| `Chips`, `ChipItem`, `OptionCards`, `OptionCard` | `ToggleButtons` or `SelectMultiple`, with individually labeled `ToggleButton` controls and inline Lucide SVGs for icon-bearing groups |
| `Button`, `IconButton`, `Buttons` | Native `Button` widgets, inline Lucide SVGs for icon buttons, and a flexbox button group |
| `Tabs`, `TabItem` | Native `Tab` and its pages |
| `Accordion`, `AccordionItem` | Native `Accordion` and its panels |
| `Carousel` | A native `Tab` with one page per slide |
| `Steps`, `StepsItem`, `ListBlock`, `ListItem` | `VBox` of rows with text, optional thumbnails and list actions |
| `Tag`, `TagBlock` | Styled tags in `HTML` widgets, with an optional inline Lucide SVG for `Tag` |
| `Icon`, `IconText` | Inline Lucide SVGs in `HTML` widgets, with titles and subtitles for `IconText` and category or generic fallbacks for unknown names |
| `EntityList` | Description list in an `HTML` widget |
| `Text`, `BoldText` | Styled text in `HTML` widgets |
| `MetricIndicatorInline`, `MetricIndicatorWithStrikethrough` | Metric value, comparison and trend markup in `HTML` widgets |
| `SnippetCardBlock`, `SnippetCardItem`, `OverviewCardBlock`, `OverviewCardItem` | Flexbox card collection and card `VBox` |
| `ContextCardBlock`, `ContextCardItem`, `CompositeCardBlock`, `CompositeCardItem` | Flexbox card collection and card `VBox` |
| `VisualCardBlock`, `VisualCardItem` | Flexbox card collection and card `VBox` with image content |
| `Modal` | Named dialog with keyboard focus management and binding-based dismissal |
| `FollowUpBlock`, `FollowUpItem` | `VBox` of follow-up buttons |

## Architecture

`openui_jupyter.lang` parses and evaluates OpenUI Lang in pure Python. The same
runtime drives headless tests and the notebook renderer, including bindings,
validation, queries, mutations, and action dispatch. `Renderer` reconciles the
runtime's frames with existing widget models as deltas arrive. The IPython magic
and `Chat` build on that renderer and the httpx streaming client.

## License and credits

OpenUI Jupyter is MIT-licensed. The OpenUI Lang 1.0 fixtures and component
signatures come from Thesys's OpenUI project. [MIT license](LICENSE),
[upstream OpenUI](https://github.com/thesysdev/openui),
[fixture license](tests/fixtures/LICENSE).

The bundled Lucide 0.562.0 SVGs and aliases come from `lucide-static` and
`lucide-react`. Lucide Contributors license the icons under ISC, with portions
from Feather by Cole Bemis under MIT. [Lucide](https://lucide.dev/),
[license notices](src/openui_jupyter/data/lucide-LICENSE).
