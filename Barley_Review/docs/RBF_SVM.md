# RBF SVM adapter

Barley Review accepts compatible binary sequence models trained on reviewed seed images. The adapter measures the selected RGB and mask, uses the seed’s dry-reference image and earlier available captures, and applies the fitted decision and review-suggestion settings. The app displays the binary result separately from any suggested human review state.

## Activate a fitted model

1. Import each seed’s Day 1 dry-reference crop and the subsequent images. Under **Settings → Tray settings → Edit**, enter the tray’s dry-reference clock if it differs from the clock recorded in the model manifest.
2. In **Models → Upload own model**, choose the fitted ZIP and confirm its training origin. Select **Validate & add model**, then **Activate for predictions** on the saved model.
3. In **Review seeds**, choose an observation and select **Predict this observation**. The adapter uses captures at or before the selected time. A prediction remains separate from the saved human annotation.

A fitted ZIP contains `model.json` and `svm_weights.npz` at its root. The manifest declares adapter `rbf_svm_sequence_v1`, two classes in the order `not_yet_germinated`, `germinated`, the feature version and order, dry-reference and crop settings, a decision policy, and a checksum of the weights. The adapter validates numeric arrays and dimensions. See `reviewer/seed_svm/model.py` for the manifest schema, feature names and weight array definitions.

## Register a blank framework

From the `Barley_Review` directory with its Python environment active, create a manifest-only ZIP with the supplied helpers. Replace the example clock with the actual Day 1 dry-reference clock for the training data.

```python
from reviewer.seed_svm.model import manifest_template, save_bundle

manifest = manifest_template()
manifest['image']['pre_soak_time'] = '07:27:00'
save_bundle('barley_rbf_framework.zip', manifest)
```

Upload this ZIP under **Models** to register it as a framework. Fit the SVM externally using the corresponding feature extraction, feature order and grouped validation. Use `save_bundle()` with the fitted weights to export a bundle for activation. The built-in **Approve & train** route fits the three-state NumPy classifier. The RBF SVM route loads compatible fitted artifacts for inference.
