# Review validation

After installation, run from the `Barley_Review` directory.

**Linux or macOS**

```bash
.venv/bin/python -m pip install -r requirements-dev.txt
.venv/bin/python -m pytest -q
```

**Windows PowerShell**

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
.\.venv\Scripts\python.exe -m pytest -q
```

| Tests | Coverage |
| --- | --- |
| `test_data.py`, `test_cloud.py` | Import identity, conflicts, annotation revisions and cloud gap filling |
| `test_cleanup_and_charts.py` | Local tray cleanup, shared image retention and measurement summaries |
| `test_models.py` | Training approval, grouped data, native fitting and model activation |
| `test_svm_sequence.py`, `test_onnx_optional.py` | Model bundle validation and fixture predictions |
| `test_web.py` | Local API, import and review |

To run the ONNX checks, install `requirements-onnx.txt` and the `onnx` package in the same environment. The tests use temporary workspaces and a simulated cloud service. Their fixtures check software behaviour. Evaluate biological detection separately on reviewed data.
