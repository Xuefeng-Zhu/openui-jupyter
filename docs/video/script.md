# openui-jupyter demo

| In | Out | Shot | Narration |
| --- | --- | --- | --- |
| 00:00.20 | 00:02.72 | Title | Open U I in Jupyter. |
| 00:03.25 | 00:08.90 | Run the prompt | Run a prompt with the Open U I cell magic. This answer uses an offline replay. |
| 00:09.30 | 00:17.90 | Dashboard builds in place | As the answer arrives, cards, a chart, and a table appear in the same cell output. |
| 00:19.95 | 00:29.75 | Submit the form and run the next cell | The handoff form calls a Python function. The next cell prints what it received and the current widget state. |
| 00:30.95 | 00:40.45 | Switch from Pacific to Mountain | Pick Mountain to query a pandas data frame. Both the chart and table refresh with the new rows. |
| 00:41.85 | 00:51.60 | Click the chat follow-up | The checklist button sends a To Assistant action. The next response streams into the conversation. |
| 00:53.05 | 00:59.25 | Coverage | Eighty-four components. Both conformance suites pass, along with all one hundred five tests. |
| 00:59.45 | 00:61.65 | Install command | Install it with pip. |
| 00:62.05 | 00:64.75 | End card | Try it in your notebook. |

## Rebuild locally

Run these commands from the repository root. The project virtual environment needs
JupyterLab, Playwright, and the project's `render`, `charts`, and `dataframes`
extras. Use FFmpeg and ffprobe on PATH, with the libx264 encoder available. Linux
also needs the Chromium system libraries and DejaVu Sans and DejaVu Sans Mono.

```sh
uv pip install --python .venv/bin/python -e '.[render,charts,dataframes]' \
    'jupyterlab==4.6.7' 'playwright==1.65.3'
.venv/bin/python -m playwright install chromium

video_work=$(mktemp -d)
uv venv --python .venv/bin/python "$video_work/tts"
uv pip install --python "$video_work/tts/bin/python" 'kokoro-onnx==0.6.1' 'soundfile==0.14.0'
.venv/bin/python docs/video/record.py "$video_work"
"$video_work/tts/bin/python" docs/video/assemble.py "$video_work" \
    --models /workspace/work/tts
```

The recorder copies the notebook and replay fixture into the scratch directory.
The first notebook cell starts an HTTP server bound to loopback. The cell magic
and chat consume its paced Chat Completions responses through the project's SSE
client. The recorded form and filter run through the normal renderer and Python
kernel. For a manual replay, run the notebook cells in order and submit the form
before running the state cell.

The cut uses 25 fps and runs 65 seconds. Assembly removes the browser startup and
preroll, speeds up only the four-second typing window to 2× (disclosed on screen),
and leaves the dashboard and chat streams at their captured pace. The scratch
directory holds the raw WebM, local narration WAV, and JupyterLab log.
