from io import BytesIO
from zipfile import ZipFile

import numpy as np
import pytest

from conftest import png
from reviewer import models
from reviewer.naming import parse_asset
from reviewer.seed_svm.model import FEATURES, NOT_YET, manifest_template, save_bundle
from reviewer.web import create_app


def model_files(folder):
    manifest = manifest_template()
    blank = folder / 'blank.zip'
    save_bundle(blank, manifest)
    size = len(FEATURES)
    fitted = folder / 'fitted.zip'
    arrays = {
        'mean': np.zeros(size), 'scale': np.ones(size), 'support': np.zeros((1, size)),
        'dual': np.zeros(1), 'intercept': np.array([-4.0]), 'gamma': np.array([0.1]),
        'age_bands': np.array([[0.0, 1.0, 0.0]]),
    }
    manifest['training'] = {'tray_ids': ['201']}
    save_bundle(fitted, manifest, arrays)
    return blank, fitted


def add_capture(store, day, hour, minute=15):
    filename = f'201_1x1_Day{day}_{hour:02d}{minute:02d}00.png'
    rgb = store.ingest('study-main', parse_asset('rgb/' + filename), png())
    store.ingest('study-main', parse_asset('masks/' + filename), png(mask=True))
    return rgb['observation_id']


def test_blank_and_fitted_upload_use_causal_history(store, tmp_path):
    blank, fitted = model_files(tmp_path)
    store.add_tray('study-main', '201', dry_reference_clock='05:15')
    dry = add_capture(store, 1, 5)
    early = add_capture(store, 1, 6)
    for hour in range(5, 9):
        add_capture(store, 4, hour)
    stable = add_capture(store, 4, 9)
    implementation = create_app(store, testing=True)
    client = implementation.test_client()
    assert client.get('/').status_code == 200
    with client.session_transaction() as session:
        headers = {'X-CSRF-Token': session['csrf']}

    def upload(path):
        response = client.post('/api/models/upload', headers=headers, data={
            'file': (BytesIO(path.read_bytes()), path.name), 'own_data_confirmed': 'true', 'study_id': 'study-main',
        })
        assert response.status_code == 200, response.get_json()
        return response.get_json()

    framework = upload(blank)
    assert framework['trained'] is False
    with pytest.raises(ValueError, match='blank framework'):
        models.activate(store, framework['model_id'])

    model = upload(fitted)
    activation = client.post(f"/api/models/{model['model_id']}/activate", headers=headers, json={})
    assert activation.status_code == 200

    def predict(id_):
        response = client.post(f'/api/review/{id_}/predict', headers=headers, json={})
        assert response.status_code == 200, response.get_json()
        return response.get_json()

    before = store.csv_bytes()
    assert predict(dry)['display_state'] == 'pre_soak_reference'
    assert predict(early)['display_state'] == 'in_progress'
    baseline = predict(stable)
    assert baseline['display_state'] == 'not_germinated'
    assert baseline['binary_state'] == NOT_YET
    assert baseline['dry_reference_time'] == '05:15:00'
    add_capture(store, 6, 9)
    later = predict(stable)
    assert later['germination_score'] == baseline['germination_score']
    assert later['considered_captures'] == baseline['considered_captures']
    assert later['label_changed'] is False and before == store.csv_bytes()
    bundle = models.export_bundle(store, model['model_id'])
    with ZipFile(bundle) as saved:
        assert set(saved.namelist()) == {'model.json', 'svm_weights.npz'}


def test_svm_upload_rejects_changed_weights(store, tmp_path):
    blank, fitted = model_files(tmp_path)
    payload = BytesIO()
    with ZipFile(fitted) as source, ZipFile(payload, 'w') as target:
        target.writestr('model.json', source.read('model.json'))
        target.writestr('svm_weights.npz', source.read('svm_weights.npz') + b'x')
    with pytest.raises(ValueError, match='checksum'):
        models.import_model(store, payload.getvalue(), own_data_confirmed=True)
