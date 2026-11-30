import hashlib
import json
from pathlib import Path
import zipfile

import pytest

from apply_update import UpdateError,apply_update
from barley.common import ROOT,load_json


def release(tmp_path):
    source=tmp_path/'stage'/'barley_edge'
    source.mkdir(parents=True)
    config=(ROOT/'config.example.json').read_bytes()
    (source/'config.example.json').write_bytes(config)
    (source/'edge.py').write_text('# new application\n')
    files={name:hashlib.sha256((source/name).read_bytes()).hexdigest() for name in ('edge.py','config.example.json')}
    manifest={'version':'0.5.2','profile':'compact-4x6-hourly-v1','files':files,
              'legacy_files':['edge.py','configure_firebase.py','examples/full_tray.png']}
    (source/'release_manifest.json').write_text(json.dumps(manifest))
    return source


def test_update_removes_obsolete_files_and_preserves_credentials_images_and_environment(tmp_path):
    source=release(tmp_path)
    home=tmp_path/'home';target=home/'barley_edge'
    (target/'data').mkdir(parents=True)
    (target/'.venv').mkdir()
    (target/'examples').mkdir()
    (target/'edge.py').write_text('old source')
    (target/'configure_firebase.py').write_text('obsolete')
    (target/'examples/full_tray.png').write_bytes(b'old illustration')
    (target/'data/pending.png').write_bytes(b'unsent observation')
    (target/'.venv/keep').write_text('existing environment')
    (target/'notes.txt').write_text('unrelated file')
    secrets=home/'barley-secrets';secrets.mkdir()
    key=secrets/'supabase.key';key.write_text('private-test-placeholder')
    old=load_json(ROOT/'config.example.json')
    old['layout']['profile']='legacy-prototype'
    old['rows']=6;old['columns']=8
    old['naming']={'day':1,'capture_number':1,'interval_hours':6}
    old['camera']['backend']='pi'
    old['supabase'].update(url='https://example.supabase.co',secret_key_file=str(key),bucket='barley-seed')
    old['data_dir']='/dev/shm/barley-edge'
    (target/'config.json').write_text(json.dumps(old))
    archive=home/'Barley_Edge_Phase1.zip'
    with zipfile.ZipFile(archive,'w') as z:
        z.writestr('barley_edge/barley/__init__.py','__version__ = "0.3.1"')
    unknown=home/'personal.zip';unknown.write_bytes(b'keep')
    old_real=home/'Barley_RealTray_Update.zip'
    with zipfile.ZipFile(old_real,'w') as z:z.writestr('barley_edge/barley/__init__.py','__version__ = \"0.4.0\"')
    report=apply_update(source,target,home=home,check_processes=False)
    saved=load_json(target/'config.json')
    assert saved['rows']==4 and saved['columns']==6
    assert saved['camera']['backend']=='usb' and saved['camera']['engine']=='fswebcam'
    assert saved['supabase']==old['supabase']
    assert saved['experiment_id']!=old['experiment_id']
    assert saved['data_dir']=='/dev/shm/barley-edge'
    assert key.read_text()=='private-test-placeholder'
    assert (target/'data/pending.png').read_bytes()==b'unsent observation'
    assert (target/'.venv/keep').is_file() and (target/'notes.txt').is_file()
    assert not (target/'configure_firebase.py').exists() and not (target/'examples/full_tray.png').exists()
    assert not archive.exists() and not old_real.exists() and unknown.exists()
    assert report['cloud_settings_preserved']
    # Applying the release again must not create another experiment or reset calibration.
    again=apply_update(source,target,home=home,check_processes=False)
    assert again['experiment_id']==report['experiment_id']


def test_bad_integrity_and_escaping_paths_do_not_modify_old_files(tmp_path):
    source=release(tmp_path);target=tmp_path/'home'/'barley_edge';target.mkdir(parents=True)
    old=target/'edge.py';old.write_text('keep old')
    (source/'edge.py').write_text('corrupted source')
    with pytest.raises(UpdateError,match='integrity'):
        apply_update(source,target,check_processes=False)
    assert old.read_text()=='keep old'
    manifest=load_json(source/'release_manifest.json')
    manifest['files']['edge.py']=hashlib.sha256((source/'edge.py').read_bytes()).hexdigest()
    manifest['legacy_files'].append('../outside.txt')
    (source/'release_manifest.json').write_text(json.dumps(manifest))
    with pytest.raises(UpdateError,match='Invalid file path'):
        apply_update(source,target,check_processes=False)
    assert old.read_text()=='keep old'


def test_active_console_blocks_update_and_target_symlinks_are_rejected(tmp_path,monkeypatch):
    source=release(tmp_path);target=tmp_path/'home'/'barley_edge';target.mkdir(parents=True)
    monkeypatch.setattr('apply_update.blockers',lambda *args:['existing console'])
    with pytest.raises(UpdateError,match='Stop these'):
        apply_update(source,target)
    outside=tmp_path/'other';outside.mkdir()
    (target/'config.example.json').symlink_to(outside/'config.json')
    with pytest.raises(UpdateError,match='outside'):
        apply_update(source,target,check_processes=False)


def test_previous_usb_camera_settings_survive_profile_migration(tmp_path):
    source=release(tmp_path);home=tmp_path/'home';target=home/'barley_edge';target.mkdir(parents=True)
    old=load_json(ROOT/'config.example.json')
    old['layout']={'profile':'real-4x6-v1','rotation_degrees':0}
    old['naming']={'day':3,'capture_number':4,'interval_hours':6}
    old['camera'].update(backend='usb',device='/dev/video2',engine='opencv',pixel_format='MJPG',fps=15)
    old['local_storage']['max_cache_mb']=384
    (target/'config.json').write_text(json.dumps(old))
    apply_update(source,target,home=home,check_processes=False)
    saved=load_json(target/'config.json')
    assert saved['camera']==old['camera']
    assert saved['naming']['mode']=='manual_time' and saved['naming']['interval_hours']==1
    assert saved['layout']['rotation_degrees']==180
    assert saved['local_storage']['max_cache_mb']==384
