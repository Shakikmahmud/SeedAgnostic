from dataclasses import dataclass
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
import re
from uuid import uuid4
from zipfile import ZIP_DEFLATED, BadZipFile, ZipFile

import numpy as np
import pandas as pd
from scipy.special import expit, logit

from .decision import _classify, _inputs
from .geometry import EXTRACTOR_VERSION, SHAPE, TIP_COLUMNS, clock_seconds
from .sequence import ROOT_FEATURES, Settings, prepare_sequences

ADAPTER = 'rbf_svm_sequence_v1'
WEIGHTS_FILE = 'svm_weights.npz'
FORMAT = 'barley-review-model/1'
NOT_YET = 'not_yet_germinated'
GERMINATED = 'germinated'
REVIEW = 'needs_review'
DRY = 'pre_soak_reference'
BINARY_STATES = (NOT_YET, GERMINATED)
DISPLAY_STATES = ('not_germinated', 'in_progress', GERMINATED)
CLASSES = {
    NOT_YET: 'Not yet germinated',
    GERMINATED: 'Germinated',
    REVIEW: 'Needs review',
    DRY: 'Pre-soak reference',
    'not_germinated': 'Not germinated',
    'in_progress': 'In progress',
}
FEATURES = (*ROOT_FEATURES, *SHAPE, *TIP_COLUMNS, *(f'{name}_minus_dry' for name in TIP_COLUMNS))
ARRAY_NAMES = ('mean', 'scale', 'support', 'dual', 'intercept', 'gamma', 'age_bands')
RULES = ('single', 'retain2', 'retain3', 'confirm2')
MAX_WEIGHT_BYTES = 24 * 1024 * 1024
DEFAULT_DYNAMIC = {
    'early_hours': 60.0, 'change_threshold': 0.7, 'threshold_rise_per_hour': 0.03,
    'maximum_change_threshold': 2.5, 'minimum_recent_pairs': 3,
}


def prepare(frame, settings=Settings()):
    table = prepare_sequences(frame, settings)
    reference = table.loc[table.is_pre_soak & table.quality_ok].set_index('seed_group')[list(TIP_COLUMNS)]
    prior = reference.reindex(table.seed_group).to_numpy(float)
    current = table[list(TIP_COLUMNS)].to_numpy(float)
    deltas = np.where(table.dry_available.to_numpy(bool)[:, None], current - prior, 0.0)
    if not np.isfinite(deltas).all():
        raise ValueError('Invalid seed-tip measurements.')
    columns = [f'{name}_minus_dry' for name in TIP_COLUMNS]
    return pd.concat([table, pd.DataFrame(deltas, columns=columns, index=table.index)], axis=1)


def clock_bands(frame, truth):
    counts = pd.DataFrame({'hours': frame.elapsed_days.to_numpy(float) * 24, 'positive': truth.to_numpy(int)})
    return counts.groupby('hours').positive.agg(['size', 'sum']).reset_index().to_numpy(float)


def age_scores(bands, age):
    hours, count, positive = bands.T
    weight = np.exp(-0.5 * np.square((age[:, None] - hours[None, :]) / 5))
    return (weight @ positive + 4) / (weight @ count + 8)


def root_scores(visual, age, weight):
    if weight == 0:
        return visual
    return expit(logit(np.clip(visual, 0.01, 0.99)) + weight * logit(np.clip(age, 0.01, 0.99)))


def display_predictions(table, predicted, rule=DEFAULT_DYNAMIC):
    negative = np.asarray(predicted) == NOT_YET
    enough = (
        table.four_hour_available.to_numpy(bool)
        & (table.reference_gap_h.to_numpy(float) <= 3.0)
        & (table.recent_change_count.to_numpy(int) >= rule['minimum_recent_pairs'])
    )
    elapsed = table.elapsed_days.to_numpy(float) * 24
    early = elapsed < rule['early_hours']
    cutoff = np.minimum(rule['maximum_change_threshold'],
                        rule['change_threshold'] + rule['threshold_rise_per_hour'] * np.maximum(elapsed - rule['early_hours'], 0))
    stable = enough & ~early & (np.maximum(table.four_hour_index, table.recent_change_median).to_numpy() < cutoff)
    stage = np.where(negative, np.where(stable, 'not_germinated', 'in_progress'), predicted)
    reason = np.select(
        [negative & early, negative & ~enough, negative & stable, negative],
        ['Early post-soak observation', 'Awaiting a comparable four-hour history',
         'Little measured change over recent captures', 'Recent RGB or mask measurements changed'],
        default='',
    )
    return stage, reason


def assess(table, visual, age, choice, settings, display_rule=DEFAULT_DYNAMIC):
    evidence = root_scores(visual, age, choice['age_weight'])
    inputs = _inputs(table, settings)
    code, hit, confirmed, direct = _classify(inputs, evidence, choice['threshold'], choice['rule'])
    code[(code == -2) & ~inputs['usable']] = -1
    binary = np.select([code == 1, code == 0, code == -2], [GERMINATED, NOT_YET, DRY], default=REVIEW)
    display, explanation = display_predictions(table, binary, display_rule)
    reason = np.select(
        [code == -2, confirmed, direct, code == 1, ~inputs['usable'], ~inputs['referenced'], hit],
        ['Dry reference stored', 'Root confirmed from consecutive captures', 'Clear root shape in this image',
         'Root evidence in this image', 'Crop or mask needs review', 'Add the Day 1 dry crop for this seed',
         'Additional root evidence needed'],
        default='Root score below the selected threshold',
    )
    return pd.DataFrame({
        'binary_state': binary,
        'display_state': display,
        'binary_reason': reason,
        'display_reason': explanation,
        'germination_score': np.where(inputs['usable'] & ~inputs['dry'] & inputs['referenced'], evidence, np.nan),
        'threshold': choice['threshold'],
        'confirmed': confirmed,
        'change_index': table.change_index,
        'four_hour_index': table.four_hour_index.where(table.four_hour_available),
        'recent_change_median': table.recent_change_median,
    }, index=table.index)


def _number(value, low, high, label, inclusive=True):
    if not isinstance(value, (int, float)) or isinstance(value, bool) or not np.isfinite(value):
        raise ValueError(f'{label} must be a finite number.')
    if not (low <= value <= high if inclusive else low < value < high):
        raise ValueError(f'{label} is outside the supported range.')
    return value


def validate_manifest(manifest):
    if manifest.get('adapter') != ADAPTER or manifest.get('format') != FORMAT:
        raise ValueError('Choose a Barley Review RBF SVM bundle.')
    if manifest.get('training_origin') != 'own_reviewed_data' or manifest.get('pretrained_weights') is not False:
        raise ValueError('Use the own-reviewed-data RBF SVM framework.')
    if manifest.get('classes') != list(BINARY_STATES):
        raise ValueError('The RBF SVM bundle requires the two binary classes in the specified order.')
    if manifest.get('feature_version') != EXTRACTOR_VERSION or manifest.get('feature_names') != list(FEATURES):
        raise ValueError('The model feature order does not match this reviewer version.')
    if not isinstance(manifest.get('trained'), bool):
        raise ValueError('Declare whether the framework has fitted weights.')
    image = manifest.get('image')
    rule = manifest.get('display_rule')
    decision = manifest.get('decision')
    if not all(isinstance(item, dict) for item in (image, rule, decision)):
        raise ValueError('The bundle needs image, decision and display settings.')
    if image.get('size') != 224 or image.get('margin') != 0.2:
        raise ValueError('This feature version uses 224-pixel crops with margin 0.2.')
    clock_seconds(image.get('pre_soak_time'))
    _number(image.get('maximum_gap_hours'), 0.5, 6, 'Maximum capture gap')
    _number(decision.get('threshold'), 0, 1, 'SVM threshold', inclusive=False)
    _number(decision.get('age_weight'), 0, 1, 'Age weight')
    if decision.get('rule') not in RULES:
        raise ValueError('Unknown root confirmation rule.')
    _number(rule.get('early_hours'), 0, 120, 'Early window')
    change = _number(rule.get('change_threshold'), 0, 10, 'Change threshold', inclusive=False)
    _number(rule.get('maximum_change_threshold'), change, 10, 'Maximum change threshold')
    _number(rule.get('threshold_rise_per_hour'), 0, 0.25, 'Threshold rise per hour')
    pairs = rule.get('minimum_recent_pairs')
    if type(pairs) is not int or not 1 <= pairs <= 12:
        raise ValueError('Choose between one and twelve recent comparisons.')
    if manifest['trained'] and not re.fullmatch(r'[0-9a-f]{64}', str(manifest.get('weights_sha256', ''))):
        raise ValueError('The trained RBF SVM bundle needs a weights checksum.')
    metrics = manifest.get('metrics')
    if metrics is not None:
        if not manifest['trained'] or not isinstance(metrics, dict):
            raise ValueError('Evaluation metrics require a fitted model.')
        for key in ('accuracy', 'macro_f1'):
            _number(metrics.get(key), 0, 1, key)
        count = metrics.get('validation_images')
        if type(count) is not int or count < 1:
            raise ValueError('Evaluation metadata needs the number of held-out images.')
        classes = metrics.get('by_class')
        if not isinstance(classes, list) or len(classes) != 2 or not all(isinstance(row, dict) for row in classes):
            raise ValueError('Evaluation metadata must cover both binary classes.')
        if [row.get('state') for row in classes] != list(BINARY_STATES):
            raise ValueError('Invalid evaluation class order.')
        for row in classes:
            for key in ('precision', 'recall', 'f1'):
                _number(row.get(key), 0, 1, key)
            if type(row.get('support')) is not int or row['support'] < 0:
                raise ValueError('Invalid held-out class count.')
    return manifest


def _read_array(archive, name, max_elements):
    entry = archive.getinfo(f'{name}.npy')
    if entry.file_size > (max_elements * 8 + 512):
        raise ValueError('The model weights exceed the allowed array size.')
    with archive.open(entry) as stream:
        if np.lib.format.read_magic(stream) != (1, 0):
            raise ValueError('Use NumPy .npy version 1.0 arrays in the fitted bundle.')
        shape, fortran, dtype = np.lib.format.read_array_header_1_0(stream, max_header_size=512)
        if dtype != np.dtype('<f8') or fortran or not shape or len(shape) > 2:
            raise ValueError('Model weights must be row-major float64 numerical arrays.')
        length = int(np.prod(shape, dtype=object))
        if not 0 < length <= max_elements:
            raise ValueError('Invalid model weight dimensions.')
        data = stream.read(length * 8 + 1)
        if len(data) != length * 8:
            raise ValueError('Invalid model weight data.')
    array = np.frombuffer(data, dtype='<f8').reshape(shape)
    if not np.isfinite(array).all():
        raise ValueError('The model contains non-finite weights.')
    return array


def read_weights(payload, manifest):
    validate_manifest(manifest)
    if not manifest['trained']:
        if payload:
            raise ValueError('A blank framework must contain only its manifest and instructions.')
        return None
    if not payload or len(payload) > MAX_WEIGHT_BYTES:
        raise ValueError('Upload the fitted RBF SVM bundle with its weights.')
    try:
        with ZipFile(BytesIO(payload)) as archive:
            members = archive.namelist()
            expected = {f'{name}.npy' for name in ARRAY_NAMES}
            if len(members) != len(expected) or set(members) != expected:
                raise ValueError('The RBF SVM weights contain unexpected arrays.')
            limits = {'mean': len(FEATURES), 'scale': len(FEATURES), 'support': 8192 * len(FEATURES),
                      'dual': 8192, 'intercept': 1, 'gamma': 1, 'age_bands': 8192 * 3}
            weights = {name: _read_array(archive, name, limits[name]) for name in ARRAY_NAMES}
    except (BadZipFile, EOFError, RuntimeError, OSError) as error:
        raise ValueError('The RBF SVM weights could not be read.') from error
    support = weights['support']
    ages = weights['age_bands']
    if support.ndim != 2 or support.shape[1] != len(FEATURES) or weights['dual'].shape != (len(support),):
        raise ValueError('SVM support vectors and coefficients do not match.')
    if any(weights[name].shape != (len(FEATURES),) for name in ('mean', 'scale')):
        raise ValueError('The exported scaler dimensions do not match.')
    if any(weights[name].shape != (1,) for name in ('gamma', 'intercept')):
        raise ValueError('The SVM gamma and intercept must be scalars.')
    if np.any(weights['scale'] <= 0) or weights['gamma'][0] <= 0 or np.any(np.abs(support) > 10.01):
        raise ValueError('Invalid scaler, support vectors or RBF gamma.')
    if ages.ndim != 2 or ages.shape[1] != 3 or np.any(ages[:, 2] > ages[:, 1]) or np.any(ages < 0):
        raise ValueError('Invalid training-age counts.')
    if sha256(payload).hexdigest() != manifest['weights_sha256']:
        raise ValueError('The RBF SVM weights failed checksum verification.')
    return weights


@dataclass
class Predictor:
    manifest: dict
    weights: dict

    def settings(self, dry_time=None):
        details = self.manifest['image']
        return Settings(pre_soak_time=dry_time or details['pre_soak_time'],
                        max_learned_gap_hours=details['maximum_gap_hours'])

    def scores(self, table):
        weights = self.weights
        values = table[list(FEATURES)].to_numpy(float)
        scaled = np.clip((values - weights['mean']) / weights['scale'], -10, 10)
        support = weights['support']
        distance = np.square(scaled).sum(axis=1)[:, None] + np.square(support).sum(axis=1)[None, :]
        distance -= 2 * scaled @ support.T
        kernel = np.exp(-weights['gamma'][0] * np.maximum(distance, 0))
        visual = expit(1.65 * (kernel @ weights['dual'] + weights['intercept'][0]))
        age = age_scores(weights['age_bands'], table.elapsed_days.to_numpy(float) * 24)
        return visual, age

    def predict(self, prepared, settings):
        visual, age = self.scores(prepared)
        return assess(prepared, visual, age, self.manifest['decision'], settings, self.manifest['display_rule'])


def manifest_template():
    return {
        'format': FORMAT,
        'adapter': ADAPTER,
        'name': 'Barley RBF SVM framework',
        'training_origin': 'own_reviewed_data',
        'pretrained_weights': False,
        'trained': False,
        'classes': list(BINARY_STATES),
        'feature_version': EXTRACTOR_VERSION,
        'feature_names': list(FEATURES),
        'image': {'size': 224, 'margin': 0.2, 'pre_soak_time': '04:15:00', 'maximum_gap_hours': 3.0},
        'decision': {'threshold': 0.54, 'rule': 'confirm2', 'age_weight': 0.5},
        'display_rule': dict(DEFAULT_DYNAMIC),
        'confidence': {'calibrated': False},
    }


def save_bundle(path, manifest, weights=None, instructions=None):
    payload = None
    manifest = manifest.copy()
    if weights is not None:
        stream = BytesIO()
        np.savez(stream, **{key: np.array(weights[key], dtype='<f8', order='C') for key in ARRAY_NAMES})
        payload = stream.getvalue()
        manifest['trained'] = True
        manifest['weights_sha256'] = sha256(payload).hexdigest()
    read_weights(payload, manifest)
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f'{path.name}.{uuid4().hex}.part')
    try:
        with ZipFile(temporary, 'w', ZIP_DEFLATED) as output:
            output.writestr('model.json', json.dumps(manifest, indent=2, allow_nan=False))
            if payload is not None:
                output.writestr(WEIGHTS_FILE, payload)
            if instructions:
                output.writestr('README.md', instructions)
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)
    return manifest
