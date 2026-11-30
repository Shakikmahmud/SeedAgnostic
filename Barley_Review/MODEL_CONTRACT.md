# Model integration contract

For the binary RBF SVM ZIP and blank framework, see [RBF SVM setup](docs/RBF_SVM.md).

The reviewer does not depend on a particular CNN architecture. Train your architecture from your reviewed data, export a single embedded ONNX image graph, and bundle it with the manifest below.

## Supported bundles

- A JSON `numpy_softmax_v1` model exported by this app.
- An ONNX ZIP with `model.json`, `model.onnx` and an optional `README.md` or `README.txt` at the ZIP root.
- An [RBF SVM ZIP](docs/RBF_SVM.md) with `model.json` and fitted `svm_weights.npz`, or a manifest-only framework.

Python source, pickle/joblib files, `.pt` checkpoints, external ONNX tensor sidecars and arbitrary ZIP contents are not loaded. Uploads are limited to 120 MB compressed and 256 MB per expanded file. Architecture code is developed separately in VS Code; upload only its compatible inference artifact.

Install the optional inference dependency inside the app environment before activating an image model:

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements-onnx.txt
```

## Image model manifest

`examples/onnx_manifest.example.json` is a template, not a trained model. Match names, preprocessing and class order to your actual trained graph:

```json
{
  "format": "barley-review-model/1",
  "adapter": "onnx_image_v1",
  "name": "Seed image classifier",
  "training_origin": "own_reviewed_data",
  "pretrained_weights": false,
  "classes": ["not_germinated", "in_progress", "germinated"],
  "input": {
    "width": 224,
    "height": 224,
    "layout": "NCHW",
    "mean": [0.0, 0.0, 0.0],
    "std": [1.0, 1.0, 1.0]
  },
  "state_output": {"name": "state_logits", "type": "logits"},
  "confidence": {"calibrated": false},
  "limitations": "Document training collection, split, validation and known limitations here."
}
```

All three canonical class names are required exactly once. Their order is the graph’s score order. A self-declaration of training origin is recorded; the app cannot independently prove the provenance or performance of externally supplied weights.

### Input

The graph must accept exactly one float32 RGB image input. Declare `NCHW` for `[1,3,H,W]` or `NHWC` for `[1,H,W,3]`. Width/height must be 16–1024. Compatible symbolic batch/spatial dimensions are allowed. The app runs batch size 1 with CPUExecutionProvider and two intra-op threads.

Preprocessing is fixed and must match training:

1. Correct EXIF orientation and composite transparency onto black.
2. Convert RGB and resize directly to the declared width/height with bilinear interpolation. There is no automatic letterbox or aspect-ratio-preserving padding.
3. Divide channels by 255 to form floats in [0,1].
4. Apply `(channel - mean[channel]) / std[channel]` in RGB order. The defaults are zero mean and unit standard deviation. Use your actual training normalization, without implying pretrained weights.
5. Reorder the layout if NCHW and add the batch axis.

The ONNX adapter takes a single RGB image. Use a separate versioned adapter for models that require temporal frames, masks or multiple inputs. The dataset export includes available masks.

### State output

Declare the graph’s exact output name. It must return three finite scores as `[1,3]` or `[3]`:

- `type: "logits"`: the app applies stable softmax.
- `type: "probabilities"`: values must be in [0,1] and sum to 1 within a small rounding tolerance.

The highest score is displayed with the suggested state. Calibration is not inferred; authors may declare calibration in metadata, but the reviewer should inspect its evidence. Training/holdout membership can be shown when the manifest supplies the corresponding pixel-hash lists.

### Optional germination-time output

Only include this field if your trained graph really has a validated timing head:

```json
"forecast_output": {"name": "remaining_hours"}
```

It must return `[1,3]` or `[3]` ordered finite, non-negative values representing the **25th, 50th and 75th conditional remaining-hour quantiles from the current observation**. Values are hours, not absolute clock times, logits, days or time-bin indices. Model calibration/coverage and the biological threshold must be validated separately. Do not return zeroes merely to make an unavailable timing head appear functional.

Without this output, the app can use a supplied cohort timing model or explicitly report timing unavailable. Human-confirmed germination at the current observation suppresses a future-time estimate.

## Package and upload

From VS Code, after installing the core requirements:

```powershell
.\.venv\Scripts\python.exe tools\package_onnx.py --graph path\to\trained_model.onnx --manifest path\to\model.json --output own_barley_model.zip
```

The helper checks the manifest and packages the graph bytes. ONNX Runtime performs compatibility/shape and a zero-input score smoke check when the bundle is uploaded/activated. That smoke check is not model evaluation. Upload through **Models → Upload own model**, confirm training origin, then activate.

## Dataset export for your architecture

Prepare a dataset in the app, then select **Export dataset for your architecture**. The export contains:

```text
train/<state>/rgb/<Tray_RowxCol_Day_HHMMSS>.png
train/<state>/mask/<Tray_RowxCol_Day_HHMMSS>.png
validation/<state>/rgb/...
validation/<state>/mask/...
labels.csv
dataset.json
```

JPEG imports retain their actual extension. A missing mask is not fabricated. `labels.csv` links each image to its state, tray, permanent seed group, day/time, split group and hashes. `dataset.json` records label definitions, balancing and exclusions. Keep this grouped split or use a stronger independent-run split. Do not randomly scatter a seed’s adjacent hourly images across training and validation.

The current preparation path requires valid baseline image features. A future raw-image architecture may use a separate versioned eligibility planner while preserving labels, image identity, group separation and approval. Severe segmentation problems should be reviewed rather than hidden by an alternative planner.

## Training adapter interface

`reviewer/training.py::prepare_plan` creates an immutable reviewed snapshot. `materialize_dataset` provides local RGB/mask pairs. `web.py` exposes preparation and approval as separate operations. The shipped `train_baseline` is a NumPy 11-feature/3-state softmax model trained from zero weights.

An additional local trainer would use a versioned adapter and preserve checks for the approved plan ID, dataset revision, image hashes, grouped holdout and explicit activation. Model upload registers compatible inference artifacts. Training extensions are implemented in the source application.

## Timing baseline supplied with local training

The optional timing estimator is delayed-entry Kaplan–Meier over training-seed review histories. It requires actual Day 1 start clocks, at least 8 eligible training-seed trajectories and 5 observed negative-to-germinated transitions. Already-positive first observations are left-censored and excluded; unobserved germination is right-censored. Events use the first positive observation as the interval upper endpoint.

Remaining-time quantiles are conditional on elapsed cohort time. Unreached quantiles remain null, and 24-hour probabilities and time estimates are limited to supported follow-up within the cohort horizon.
