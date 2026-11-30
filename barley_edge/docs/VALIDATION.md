# Capture validation

From the `barley_edge` directory with the capture dependencies installed, run:

```bash
.venv/bin/python -m pip install pytest
.venv/bin/python -m pytest -q validation
```

| Tests | Coverage |
| --- | --- |
| `test_hourly.py` | Clock parsing, filename identities, complete captures, RGB and mask properties, buffering and verified transfer |
| `test_panel_rotation.py` | Grid ordering, rotated panel detection, segmentation and orientation controls |
| `test_update.py` | Migration integrity, path checks and preservation of local settings and pending data |

The tests use the included tray photograph, generated fixtures and a simulated Storage bucket. Inspect the sample overlay in the capture console and verify the camera alignment and private Storage connection before collecting observations.
