# Barley Review

Barley Review 1.2.1 is a local application for reviewing successive images of the same seed. It pairs RGB images with their masks, merges local and cloud sources by capture identity, and keeps annotations tied to the selected RGB version.

## Install and start

Use 64-bit Python 3.11–3.13. On Windows, run `INSTALL_WINDOWS.bat`, then `START_WINDOWS.bat`. On Linux or macOS, open this directory and run:

```bash
bash install.sh
bash start.sh
```

Open `http://127.0.0.1:8765`. Select **Explore the supplied tray** for a demonstration or follow the [user guide](../USER_GUIDE.md#1-install-barley-review) to import your own data. The app runs locally and stores its images, SQLite database, labels and model artifacts in a separate workspace. To choose a workspace explicitly, pass `--data-dir` to `run.py`.

## Review and model workflows

- Compare the current image with the previous observation and the previous day. Save and export records by seed and experiment.
- Resolve conflicting image versions before training. Selecting a different RGB version flags the previous label for renewed review.
- Prepare a grouped dataset, inspect the split and approve the prepared revision before fitting the built-in three-state NumPy classifier.
- Activate a compatible fitted model for predictions. The [model integration contract](MODEL_CONTRACT.md) covers baseline JSON and ONNX bundles. The [RBF SVM adapter](docs/RBF_SVM.md) covers compatible binary sequence bundles.

Local import, review and native training can run without cloud access. Removing a tray through the app deletes its local workspace records and associated artifacts. Keep original files and backups separately.

## Development

| Path | Responsibility |
| --- | --- |
| `run.py`, `reviewer/web.py` | Loopback server, local API and background jobs |
| `reviewer/store.py`, `reviewer/importing.py`, `reviewer/cloud.py` | Versioned observations, import, sync and annotation exports |
| `reviewer/measurements.py`, `reviewer/training.py`, `reviewer/models.py` | Measurements, dataset preparation, model training and inference |
| `tests/`, `tools/package_onnx.py` | Regression tests and ONNX packaging helper |

Use the [review tests](docs/VALIDATION.md) to check a development installation.
