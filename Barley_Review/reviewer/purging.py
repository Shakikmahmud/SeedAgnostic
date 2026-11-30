"""Permanent removal of app-managed local tray data. Never mutates cloud originals."""
import json
from pathlib import Path
import shutil
import sqlite3

from .store import now,dump


def _inside(store,path):
    path=Path(path).resolve()
    if not path.is_relative_to(store.root) or path==store.root:raise ValueError('Cleanup path is outside the local workspace.')
    return path


def _inventory(store,study_id,tray_id):
    tray=store.one('select * from trays where study_id=? and tray_id=?',(study_id,str(tray_id)))
    if not tray:raise ValueError('Tray not found in the selected experiment.')
    observations=store.rows('select id from observations where study_id=? and tray_id=?',(study_id,str(tray_id)))
    all_plans=store.rows('select * from plans where study_id=?',(study_id,))
    def includes_tray(manifest):
        return any(str(sample.get('tray_id',''))==str(tray_id) for part in ['train','validation','timing_samples'] for sample in manifest.get(part,[]) if isinstance(sample,dict))
    plan_manifests={plan['id']:json.loads(plan['manifest']) for plan in all_plans}
    plans=[plan for plan in all_plans if includes_tray(plan_manifests[plan['id']])]
    pixels={row['pixel_sha'] for row in store.rows('select a.pixel_sha from assets a join observations o on o.id=a.observation_id where o.study_id=? and o.tray_id=?',(study_id,str(tray_id)))}
    # Legacy uploads without ownership/provenance are included in the preview.
    # A genuinely empty tray cannot have contributed any training images.
    models=[]
    if observations:
        for model in store.rows('select * from models'):
            manifest=json.loads(model['manifest']);owner=manifest.get('study_id');training=manifest.get('training',{})
            if owner not in {None,study_id}:continue
            if owner is None:affected=True
            elif training.get('tray_ids') is not None:affected=str(tray_id) in {str(t) for t in training['tray_ids']}
            elif training.get('plan_id') in plan_manifests:affected=includes_tray(plan_manifests[training['plan_id']])
            elif training.get('train_pixel_hashes') or training.get('validation_pixel_hashes'):
                affected=bool(pixels.intersection(training.get('train_pixel_hashes',[])+training.get('validation_pixel_hashes',[]))) or bool(manifest.get('timing_model',{}).get('available'))
            else:affected=True
            if affected:models.append(model)
    unique=store.rows('''select distinct a.sha256,a.ext from assets a join observations o on o.id=a.observation_id
        where o.study_id=? and o.tray_id=? and not exists(select 1 from assets b join observations other on other.id=b.observation_id
        where b.sha256=a.sha256 and b.ext=a.ext and not(other.study_id=? and other.tray_id=?))''',(study_id,str(tray_id),study_id,str(tray_id)))
    paths=set()
    for item in unique:
        paths.add(store.blob_path(item['sha256'],item['ext']))
        paths.update((store.root/'thumbnails').glob(item['sha256']+'-*'))
    for plan in plans:
        paths.add(store.root/'exports'/'training'/plan['id']);paths.add(store.root/'exports'/('training-'+plan['id']+'.zip'))
    for model in models:
        paths.add(store.root/'models'/model['id']);paths.add(store.root/'exports'/('model-'+model['id']+'.zip'))
    # These are disposable app-generated inventories/uploads, not user backups.
    paths.update((store.root/'imports').iterdir())
    paths.update((store.root/'exports').glob('annotations.csv*'));paths.update((store.root/'exports').glob('annotation_history.csv*'))
    paths=[_inside(store,p) for p in paths if p.exists()]
    return tray,plans,models,paths


def preview(store,study_id,tray_id):
    if store.setting('pending_purge'):raise ValueError('Finish the earlier local cleanup before deleting another tray.')
    tray,plans,models,paths=_inventory(store,study_id,tray_id)
    counts=store.one('''select count(*) as observations,sum(case when row_no>0 then 1 else 0 end) as seed_observations
        from observations where study_id=? and tray_id=?''',(study_id,str(tray_id)))
    counts['images']=store.one('select count(*) as n from assets a join observations o on o.id=a.observation_id where o.study_id=? and o.tray_id=?',(study_id,str(tray_id)))['n']
    counts['reviews']=store.one('select count(*) as n from labels l join observations o on o.id=l.observation_id where o.study_id=? and o.tray_id=?',(study_id,str(tray_id)))['n']
    return {'study_id':study_id,'tray_id':str(tray_id),'name':tray['name'],'revision':store.revision(),**counts,'models':len(models),
            'model_names':[m['name'] for m in models],'training_plans':len(plans),'scope':'local_app_only',
            'note':'Permanently removes this tray’s app records, unshared images, cache and CSV rows. Dependent training exports/models (and older models without ownership metadata) are removed because their tray provenance cannot be separated. Cloud originals, source import folders and exports previously saved outside the workspace are not deleted.'}


def finish_cleanup(store):
    pending=store.setting('pending_purge')
    if not pending:return {'complete':True,'pending_files':0}
    failed=[]
    for relative in pending['paths']:
        path=_inside(store,store.root/relative)
        try:
            if path.is_dir():shutil.rmtree(path)
            else:path.unlink(missing_ok=True)
        except OSError:failed.append(relative)
    pending['paths']=failed
    store.set_setting('pending_purge',pending)
    store.export_labels()
    if store.setting('csv_export_error'):
        return {'complete':False,'pending_files':len(failed),'message':'The tray records were removed, but an exported file is locked. Close Excel/image viewers and click Finish local cleanup.'}
    if failed:
        return {'complete':False,'pending_files':len(failed),'message':'Some local files are still in use. Close image/model viewers and click Finish local cleanup.'}
    try:
        with store.connect() as c:
            c.execute("delete from settings where key='pending_purge'")
        # Reclaim deleted DB pages and truncate the WAL after the row transaction.
        with sqlite3.connect(store.db_path,timeout=30,isolation_level=None) as c:
            c.execute('pragma secure_delete=ON');c.execute('pragma wal_checkpoint(TRUNCATE)');c.execute('vacuum');c.execute('pragma wal_checkpoint(TRUNCATE)')
    except sqlite3.Error:
        store.set_setting('pending_purge',{'paths':[]})
        return {'complete':False,'pending_files':0,'message':'File cleanup finished; database compaction is pending. Click Finish local cleanup when other tabs are idle.'}
    return {'complete':True,'pending_files':0}


def delete_tray(store,study_id,tray_id,confirmation,revision):
    with store.lock:
        summary=preview(store,study_id,tray_id)
        if str(confirmation).strip()!=str(tray_id):raise ValueError('Type the exact tray number to confirm permanent local deletion.')
        if revision!=summary['revision']:raise ValueError('The dataset changed. Reopen the deletion preview before confirming.')
        tray,plans,models,paths=_inventory(store,study_id,tray_id)
        # Leave a retryable list of app-owned paths if an OS file lock prevents
        # unlinking. No copy of the research data is placed in a hidden trash.
        pending={'paths':sorted(p.relative_to(store.root).as_posix() for p in paths)}
        with store.connect() as c:
            c.execute('pragma secure_delete=ON')
            target='select id from observations where study_id=? and tray_id=?';params=(study_id,str(tray_id))
            c.execute('delete from sources where asset_id in (select id from assets where observation_id in ('+target+'))',params)
            for table in ['predictions','features','label_history','labels','assets']:
                c.execute('delete from '+table+' where observation_id in ('+target+')',params)
            c.execute('delete from observations where study_id=? and tray_id=?',params)
            c.execute('delete from capture_metadata where study_id=? and tray_id=?',params)
            c.execute('delete from trays where study_id=? and tray_id=?',params)
            c.execute('delete from settings where key=?', (f'svm_dry_reference:{study_id}:{tray_id}',))
            for plan in plans:c.execute('delete from plans where id=?',(plan['id'],))
            for model in models:
                c.execute('delete from predictions where model_id=?',(model['id'],));c.execute('delete from models where id=?',(model['id'],))
            c.execute('delete from jobs')
            c.execute('insert into deleted_trays values(?,?,?) on conflict(study_id,tray_id) do update set deleted_at=excluded.deleted_at',(study_id,str(tray_id),now()))
            c.execute('insert into settings values(?,?) on conflict(key) do update set value=excluded.value',('pending_purge',dump(pending)))
            store.bump(c)
        store._validated_blobs.clear()
        from .models import _onnx_cache
        _onnx_cache.clear()
        from .svm_adapter import measure_cached
        measure_cached.cache_clear()
        cleanup=finish_cleanup(store)
        return {'deleted':True,'tray_id':str(tray_id),'scope':'local_app_only','cleanup':cleanup,'counts':summary}
