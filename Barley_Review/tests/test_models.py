import io
import json
import zipfile
import numpy as np
import pytest
from reviewer.training import prepare_plan,load_plan,train_baseline,forecast_from_survival
from reviewer.models import activate,predict,import_model,export_bundle

def test_training_preparation_prevents_seed_and_pixel_leakage(labelled_store):
    store=labelled_store;public=prepare_plan(store,'study-main');plan=load_plan(store,public['id'])
    assert len(set(plan['train_counts'].values()))==1
    for key in ['seed_group','pixel_sha','split_group']:
        assert set(s[key] for s in plan['train']).isdisjoint(s[key] for s in plan['validation'])
    assert not store.rows('select * from models')
    with pytest.raises(ValueError,match='explicit approval'):train_baseline(store,plan['id'])

def test_changed_labels_invalidate_approval(labelled_store):
    store=labelled_store;plan=prepare_plan(store,'study-main')
    obs=store.one('select observation_id from labels')['observation_id']
    store.save_label(obs,'not_germinated','Reviewer','Updated annotation')
    with pytest.raises(ValueError,match='changed after preparation'):train_baseline(store,plan['id'],True)

def test_train_activate_predict_and_export_own_model(labelled_store):
    store=labelled_store;plan=prepare_plan(store,'study-main');trained=train_baseline(store,plan['id'],True)
    assert trained['requires_activation'] and trained['metrics']['validation_images']>0
    assert 0<=trained['metrics']['accuracy']<=1 and len(trained['metrics']['confusion_matrix'])==3
    obs=store.one("select observation_id from labels where state='not_germinated'")['observation_id']
    before=store.csv_bytes()
    with pytest.raises(ValueError,match='activate'):predict(store,obs)
    activate(store,trained['model_id']);result=predict(store,obs)
    assert np.isclose(sum(result['scores'].values()),1) and 0<=result['confidence']<=1
    assert not result['confidence_calibrated'] and not result['label_changed'] and store.csv_bytes()==before
    assert result['sample_role'] in {'training','holdout'}
    bundle=export_bundle(store,trained['model_id'])
    assert import_model(store,bundle.read_bytes(),own_data_confirmed=True)['requires_activation']
    with zipfile.ZipFile(bundle) as z:
        model=json.loads(z.read('model.json'));assert model['training_origin']=='own_reviewed_data' and model['pretrained_weights'] is False
    assert trained['timing_model']['available']
    estimate=forecast_from_survival(trained['timing_model'],1)
    assert estimate['available'] and estimate['median_hours']>=0 and estimate['conditional_on_image'] is False
    assert not forecast_from_survival(trained['timing_model'],100)['available']

def test_timing_requires_temporal_training_data():
    result=forecast_from_survival({'available':False,'reason':'More temporal labels needed.'},3)
    assert not result['available'] and 'temporal' in result['reason']

def test_model_loader_rejects_pickle_and_traversal(store):
    with pytest.raises(ValueError,match='Python pickle'):import_model(store,b'\x80\x04pickle',own_data_confirmed=True)
    payload=io.BytesIO()
    with zipfile.ZipFile(payload,'w') as z:z.writestr('../model.json','{}')
    with pytest.raises(ValueError,match='unsafe'):import_model(store,payload.getvalue(),own_data_confirmed=True)
    with pytest.raises(ValueError,match='Confirm'):import_model(store,b'{}')
