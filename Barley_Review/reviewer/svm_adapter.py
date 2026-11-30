from functools import lru_cache
from hashlib import sha256
from pathlib import Path

from .naming import clock_label
from .store import dump, now

ADAPTER = 'rbf_svm_sequence_v1'
WEIGHTS_FILE = 'svm_weights.npz'


def runtime():
    try:
        from .seed_svm import model
    except ImportError as error:
        raise ValueError('Install the packages in requirements.txt to use RBF SVM models.') from error
    return model


def activate_bundle(folder, manifest):
    if not manifest['trained']:
        raise ValueError('Train the blank framework externally and upload the fitted ZIP before activation.')
    path = Path(folder) / WEIGHTS_FILE
    if not path.is_file():
        raise ValueError('The fitted SVM weights are missing. Upload the fitted ZIP again.')
    weights = runtime().read_weights(path.read_bytes(), manifest)
    return runtime().Predictor(manifest, weights)


@lru_cache(maxsize=512)
def measure_cached(rgb_path, rgb_hash, mask_path, mask_hash, size, margin):
    from .seed_svm.geometry import measure_pair
    return measure_pair(rgb_path.read_bytes(), mask_path.read_bytes() if mask_path else None, size, margin)


def _measure(store, observation, image):
    from .seed_svm.geometry import NATIVE, ROOT_FEATURES, SHAPE, TIP_COLUMNS

    rgb = observation['selected'].get('rgb')
    mask = observation['selected'].get('mask')
    try:
        if observation['conflict']:
            raise ValueError('Resolve the image versions before including this capture.')
        if not rgb or not store.blob_ok(rgb):
            raise ValueError('The local RGB crop is missing or corrupt.')
        if mask and not store.blob_ok(mask):
            raise ValueError('The local mask is missing or corrupt.')
        rgb_path = store.blob_path(rgb['sha256'], rgb['ext'])
        mask_path = store.blob_path(mask['sha256'], mask['ext']) if mask else None
        value = measure_cached(rgb_path, rgb['sha256'], mask_path, mask['sha256'] if mask else '',
                               image['size'], image['margin'])
        return value, ''
    except (ValueError, OSError) as error:
        value = dict.fromkeys((*NATIVE, *ROOT_FEATURES, *SHAPE, *TIP_COLUMNS), 0.0)
        value['touches_edge'] = 1.0
        return value, str(error)


def predict(store, row, manifest, obs_id):
    import pandas as pd

    model = runtime()
    predictor = activate_bundle(row['path'], manifest)
    with store.lock:
        current = store.observation(obs_id, False)
        if current['row_no'] < 1:
            raise ValueError('Choose an individual seed crop.')
        if current['conflict']:
            raise ValueError('Resolve the current image conflict before prediction.')
        rgb = current['selected'].get('rgb')
        mask = current['selected'].get('mask')
        if not rgb:
            raise ValueError('No RGB image is available.')
        group = f"{current['study_id']}:{current['tray_id']}:{current['row_no']}:{current['column_no']}"
        dry = store.setting(f"svm_dry_reference:{current['study_id']}:{current['tray_id']}")
        settings = predictor.settings(clock_label(dry) if dry else None)
        sequence = store.rows(
            '''select o.id from observations o
            join assets a on a.observation_id=o.id and a.kind='rgb' and a.active=1
            where o.study_id=? and o.tray_id=? and o.row_no=? and o.column_no=? and o.axis_seconds<=?
            order by o.axis_seconds''',
            (current['study_id'], current['tray_id'], current['row_no'], current['column_no'], current['axis_seconds']),
        )
        measurements, inputs, rejected = [], [], ''
        for capture in sequence:
            observation = current if capture['id'] == obs_id else store.observation(capture['id'], False)
            value, error = _measure(store, observation, manifest['image'])
            observations_rgb = observation['selected']['rgb']
            observations_mask = observation['selected'].get('mask')
            filename = (f"{observation['tray_id']}_{observation['row_no']}x{observation['column_no']}"
                        f"_Day{observation['day']}_{observation['clock']}{observations_rgb['ext']}")
            measurements.append({
                'filename': filename, 'seed_group': group, 'day': observation['day'],
                'axis_seconds': observation['axis_seconds'], **value,
            })
            inputs.append([observation['axis_seconds'], observations_rgb['sha256'],
                           observations_mask['sha256'] if observations_mask else '', error])
            if capture['id'] == obs_id:
                rejected = error
        table = model.prepare(pd.DataFrame(measurements), settings)
        result = predictor.predict(table, settings).iloc[-1]
        state, stage = result.binary_state, result.display_state
        score = result.germination_score
        score = float(score) if pd.notna(score) else None
        proposed = stage if stage in model.DISPLAY_STATES else None
        reason = result.binary_reason
        if rejected and not result.confirmed:
            reason = rejected
        if stage == model.REVIEW and not table.dry_available.iat[-1] and not rejected:
            reason = f"Add this seed’s Day 1 dry crop captured at {settings.pre_soak_time}."
        sample = 'training' if rgb['pixel_sha'] in manifest.get('training', {}).get('train_pixel_hashes', []) else 'new image'
        reported = {
            'state': proposed, 'display_state': stage, 'binary_state': state,
            'binary_label': model.CLASSES[state], 'display_label': model.CLASSES[stage],
            'binary_reason': reason, 'display_reason': result.display_reason,
            'germination_score': score, 'threshold': float(result.threshold), 'confirmed': bool(result.confirmed),
            'change_index': float(result.change_index) if pd.notna(result.change_index) else None,
            'four_hour_index': float(result.four_hour_index) if pd.notna(result.four_hour_index) else None,
            'dry_reference_time': settings.pre_soak_time, 'considered_captures': len(sequence),
            'model_id': row['id'], 'model_name': row['name'], 'adapter': ADAPTER, 'created': now(),
            'label_changed': False, 'confidence_calibrated': False, 'sample_role': sample,
            'input_sha256': rgb['sha256'], 'mask_sha256': mask['sha256'] if mask else None,
        }
        signature = sha256(dump([settings.pre_soak_time, inputs]).encode()).hexdigest()
        with store.connect() as connection:
            connection.execute(
                '''insert into predictions(observation_id,model_id,input_sha,value,created) values(?,?,?,?,?)
                on conflict(observation_id,model_id,input_sha) do update set value=excluded.value,created=excluded.created''',
                (obs_id, row['id'], signature, dump(reported), now()),
            )
    return reported
