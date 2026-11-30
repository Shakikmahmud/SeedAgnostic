"""Destructive operations are exercised only in isolated, disposable test stores."""
import io
import json
import zipfile
import pytest

from conftest import png
from reviewer.naming import parse_asset
from reviewer.store import dump,now,Store
from reviewer import purging,measurements
from reviewer.training import prepare_plan,train_baseline
from reviewer.models import activate,predict,export_bundle
from reviewer.web import create_app
from reviewer.cloud import preview_sync,perform_sync
from test_cloud import Reader,cloud_record,PREFIX


def seed(store,tray='201',row=1,column=1,hour=7,study='study-main'):
    key=parse_asset(f'rgb/{tray}_{row}x{column}_Day1_{hour:02d}1500.png')
    out=store.ingest(study,key,png(seed=row+column,hour=hour%6))
    store.ingest(study,key.with_kind('mask'),png(seed=row+column,hour=hour%6,mask=True))
    return out['observation_id']


def test_permanent_purge_removes_every_app_copy_but_keeps_shared_images(labelled_store):
    store=labelled_store
    obs=store.one('select id from observations order by id')['id'];first=store.observation(obs)
    shared=first['selected']['rgb'];private=store.observation(obs+1)['selected']['rgb']
    other=store.add_study('Separate test experiment')
    same=store.ingest(other,parse_asset('rgb/999_1x1_Day1_001500.png'),store.blob_path(shared['sha256'],shared['ext']).read_bytes())
    store.save_label(same['observation_id'],'not_germinated','Other reviewer')
    plan=prepare_plan(store,'study-main');trained=train_baseline(store,plan['id'],True);activate(store,trained['model_id']);predict(store,obs)
    model_export=export_bundle(store,trained['model_id'])
    training_zip=store.root/'exports'/('training-'+plan['id']+'.zip');training_zip.write_bytes(b'test dataset export')
    private_thumb=store.root/'thumbnails'/(private['sha256']+'-600.png');private_thumb.write_bytes(b'test thumbnail')
    scratch=store.root/'imports'/'cloud-plan-old.json';scratch.write_text('{"records":["201_1x1_Day1_001500.png"]}')
    with store.connect() as c:
        c.execute('insert into capture_metadata values(?,?,?,?,?)',('study-main','201',1,'001500','{"capture_date":"2026-11-20"}'))
        c.execute('insert into jobs values(?,?,?,?,?,?,?,?)',('old','import','done',1,'Done','{"tray_id":"201"}',now(),now()))
    p=purging.preview(store,'study-main','201')
    assert p['images']==144 and p['reviews']==72 and p['models']==1
    with pytest.raises(ValueError,match='exact tray'):purging.delete_tray(store,'study-main','201','999',p['revision'])
    result=purging.delete_tray(store,'study-main','201','201',p['revision'])
    assert result['cleanup']['complete']
    for table in ['assets','labels','observations']:
        assert store.one('select count(*) as n from '+table)['n']==1
    for table in ['sources','label_history']:
        assert store.one('select count(*) as n from '+table)['n']==1
    for table in ['features','capture_metadata','predictions','plans','models','jobs']:
        assert store.one('select count(*) as n from '+table)['n']==0
    assert store.blob_path(shared['sha256'],shared['ext']).is_file()
    assert not store.blob_path(private['sha256'],private['ext']).exists() and not private_thumb.exists()
    assert not model_export.exists() and not training_zip.exists() and not scratch.exists()
    assert not (store.root/'models'/trained['model_id']).exists()
    assert not (store.root/'exports'/'training'/plan['id']).exists()
    assert b'201_' not in (store.root/'exports/annotations.csv').read_bytes()
    assert '201' not in (store.root/'exports/annotation_history.csv').read_text()
    assert store.summary('study-main')['observations']==0 and store.summary(other)['observations']==1
    assert Store(store.root).tray_deleted('study-main','201')
    with pytest.raises(ValueError,match='deleted locally'):seed(store)
    store.allow_reimport('study-main','201');assert not store.tray_deleted('study-main','201')


def test_deletion_revision_blocks_stale_preview(store):
    obs=seed(store);p=purging.preview(store,'study-main','201')
    store.save_label(obs,'not_germinated','Reviewer')
    with pytest.raises(ValueError,match='dataset changed'):purging.delete_tray(store,'study-main','201','201',p['revision'])
    assert store.observation(obs)


def test_locked_local_cleanup_is_reported_and_retryable(store,monkeypatch):
    obs=seed(store);asset=store.observation(obs)['selected']['rgb'];path=store.blob_path(asset['sha256'],asset['ext'])
    original=type(path).unlink
    def locked(self,*args,**kwargs):
        if self==path:raise PermissionError('Test OS file lock')
        return original(self,*args,**kwargs)
    p=purging.preview(store,'study-main','201')
    with monkeypatch.context() as m:
        m.setattr(type(path),'unlink',locked)
        result=purging.delete_tray(store,'study-main','201','201',p['revision'])
    assert not result['cleanup']['complete'] and path.exists() and store.setting('pending_purge')
    assert purging.finish_cleanup(store)['complete'] and not path.exists()


def test_cloud_sync_does_not_recreate_permanently_deleted_tray(store):
    seed(store);p=purging.preview(store,'study-main','201');purging.delete_tray(store,'study-main','201','201',p['revision'])
    reader=Reader(cloud_record(3,'231500'));plan=preview_sync(store,'study-main',reader,PREFIX)
    assert plan['objects']==0 and 'deleted locally' in ' '.join(plan['issues'])
    reader.downloads=[];assert perform_sync(store,plan['plan_id'],reader)['added']==0
    assert reader.downloads==[] and store.summary('study-main')['observations']==0


def test_native_unit_pair_comparison_includes_every_parameter_and_zero_is_not_divided(store):
    before=store.observation(seed(store,hour=7));current=store.observation(seed(store,hour=8))
    before['features']['whiteness']=0
    measures=measurements.compare(current,before)
    assert len(measures)==13 and {m['id'] for m in measures}=={m['id'] for m in measurements.METRICS}
    white=next(m for m in measures if m['id']=='whiteness');assert white['relative_change_percent'] is None
    area=next(m for m in measures if m['id']=='area_pixels');assert area['change']==area['current']-area['previous']
    assert all(m['previous'] is None for m in measurements.compare(current))


def test_overall_charts_wait_for_all_positions_and_reviews(store):
    store.add_tray('study-main','201',rows=1,columns=2)
    ids=[seed(store,column=c,hour=h) for h in [7,8] for c in [1,2]]
    store.save_label(ids[0],'not_germinated','Reviewer')
    pending=measurements.tray_report(store,'study-main','201');assert not pending['ready'] and not pending['points']
    for index,obs in enumerate(ids[1:]):store.save_label(obs,'in_progress' if index<1 else 'germinated','Reviewer')
    done=measurements.tray_report(store,'study-main','201')
    assert done['ready'] and done['completed_seeds']==2 and len(done['points'])==2
    assert sum(done['latest_states'].values())==2 and done['latest_states']['germinated']==2
    assert set(done['points'][0]['means'])=={m['id'] for m in measurements.METRICS}
    store.add_tray('study-main','201',rows=1,columns=3)
    assert not measurements.tray_report(store,'study-main','201')['ready']


def test_delete_api_requires_confirmation_and_rejects_running_jobs(store):
    obs=seed(store);app=create_app(store,True);client=app.test_client()
    try:
        client.get('/')
        with client.session_transaction() as session:headers={'X-CSRF-Token':session['csrf']}
        preview=client.get('/api/trays/delete-preview?study_id=study-main&tray_id=201').json
        payload={'study_id':'study-main','tray_id':'201','confirmation':'wrong','revision':preview['revision']}
        assert client.post('/api/trays/delete',json=payload,headers=headers).status_code==400
        payload['confirmation']='201';app.extensions['jobs'].active='test-running'
        assert client.post('/api/trays/delete',json=payload,headers=headers).status_code==400
        app.extensions['jobs'].active=None
        result=client.post('/api/trays/delete',json=payload,headers=headers)
        assert result.status_code==200 and result.json['cleanup']['complete']
        assert client.get('/api/review/'+str(obs)).status_code==400
        assert client.get('/api/observations?study_id=study-main').json['total']==0
        boot=client.get('/api/bootstrap').json;assert not boot['trays'] and boot['deleted_trays'][0]['tray_id']=='201'
    finally:app.extensions['jobs'].pool.shutdown(wait=True)

def test_deleting_an_empty_tray_preserves_existing_models_and_other_tray_data(labelled_store):
    store=labelled_store;plan=prepare_plan(store,'study-main');trained=train_baseline(store,plan['id'],True)
    store.add_tray('study-main','999')
    p=purging.preview(store,'study-main','999');assert p['models']==0 and p['training_plans']==0
    result=purging.delete_tray(store,'study-main','999','999',p['revision'])
    assert result['cleanup']['complete'] and store.one('select count(*) as n from models')['n']==1
    assert store.one('select count(*) as n from plans')['n']==1
    assert store.summary('study-main')['observations']==72
