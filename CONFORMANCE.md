# OpenUI Lang conformance

These results cover the fixture suite and targeted replays in the notebook renderer.
The links identify related automated tests.

| Check | Behavior | Status | Tests |
| --- | --- | --- | --- |
| C1 | OpenUI Lang 1.0 programs and interactions | Pass | [Program, headless and widget fixtures](tests/test_conformance.py) |
| C2 | Signup validates both fields and submits only the signup form | Pass | [Form validation](tests/test_notebook.py#L1114) |
| C6 | Rejected actions stay inert and a button without an action sends its label | Pass | [Custom button actions](tests/test_notebook.py#L47) |
| C15 | Final streamed programs match batch parsing across chunk boundaries | Pass | [Streaming and batch fixtures](tests/test_conformance.py#L66) |
| C17 | Text and form controls appear before completion, with actions disabled until the stream ends | Pass | [JupyterLab replay](tests/test_jupyterlab.py#L170) |
| C24 | Decoded content appears progressively and interrupted responses remain incomplete | Pass | [Live streams](tests/test_llm.py#L20) and [interruption](tests/test_llm.py#L83) |
| C26 | Mixed scalar children keep their order and null list entries preserve visible siblings | Pass | [Scalar children](tests/test_notebook.py#L568) and [nullable lists](tests/test_notebook.py#L594) |
| H1 | Native widgets skip null entries in tags, images and slider ranges while keeping both slider handles editable | Unverified | [Nullable widget lists](tests/test_notebook.py#L594) |
| H2 | Extension signatures and defaults, registration validation, recovery from factory errors, and library setup diagnostics | Unverified | [Library and renderer tests](tests/test_library.py) |
| H3 | CI rejects error output on either stream and failed commands while allowing warnings | Pass | [CI shell probes](tests/test_ci.py) |
| H4 | A clean wheel install renders Hello and the offline demo streams a dashboard, saves and submits a note, and refreshes the shipment table | Unverified | [Distribution setup](tests/check_distribution.sh) and [installed examples](tests/check_examples.py) |
| H5 | The notebook cell and widget show only the final program after a streamed replacement, keeping protocol markers and context private | Unverified | [Notebook output](tests/test_llm.py#L350) and [interrupted stream](tests/test_llm.py#L83) |
