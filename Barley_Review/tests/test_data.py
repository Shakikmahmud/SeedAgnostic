import csv
import hashlib
import io
import json
import zipfile
import pytest
from reviewer.importing import import_entries,import_zip
from reviewer.naming import parse_asset,normalize_clock
from conftest import png

def test_identity_and_clock():
    key=parse_asset('Barley Dataset/tray_201/Day3/231500/rgb/201_1x2_Day3_231500.png')
    assert (key.tray,key.row,key.column,key.day,key.clock,key.kind)==('201',1,2,3,'231500','rgb')
    assert normalize_clock('07.27')=='072700'
    with pytest.raises(ValueError):normalize_clock('07.60')
    with pytest.raises(ValueError):parse_asset('../rgb/201_1x2_Day3_231500.png')

def test_duplicates_preserve_distinct_hours(store):
    key=parse_asset('rgb/201_1x2_Day1_091500.png');image=png()
    first=store.ingest('study-main',key,image)
    duplicate=store.ingest('study-main',key,image,'supabase','remote/rgb/'+key.filename)
    later=store.ingest('study-main',parse_asset('rgb/201_1x2_Day1_101500.png'),image)
    assert [first['action'],duplicate['action'],later['action']]==['added','duplicate','added']
    assert store.summary('study-main')['observations']==2
    assert len(list((store.root/'blobs').rglob('*.png')))==1
    assert len(store.timeline('study-main','201',1,2))==2

def test_reencoded_same_pixels_are_one_logical_asset(store):
    key=parse_asset('rgb/201_1x2_Day1_091500.png')
    first,second=png(compress=0),png(compress=9)
    assert hashlib.sha256(first).hexdigest()!=hashlib.sha256(second).hexdigest()
    a=store.ingest('study-main',key,first)
    b=store.ingest('study-main',key,second,'supabase','remote/rgb/'+key.filename)
    assert b['action']=='duplicate' and a['asset_id']==b['asset_id']
    assert store.existing_exact('study-main',key,hashlib.sha256(second).hexdigest())

def test_conflict_keeps_versions_and_invalidates_old_review(store):
    key=parse_asset('rgb/201_1x2_Day1_091500.png')
    original=store.ingest('study-main',key,png())
    store.save_label(original['observation_id'],'not_germinated','Reviewer')
    other=store.ingest('study-main',key,png(1,1))
    assert other['action']=='conflict' and store.observation(original['observation_id'])['conflict']
    store.choose_variant(other['asset_id'])
    current=store.observation(original['observation_id'])
    assert current['label']['needs_review'] and not current['conflict'] and len(current['assets'])==2
    assert store.summary('study-main')['reviewed']==0
    rows=list(csv.DictReader(io.StringIO(store.csv_bytes().decode('utf-8-sig'))))
    assert rows[0]['needs_review']=='1'

def test_corrupt_local_blob_is_repaired(store):
    key=parse_asset('rgb/201_1x2_Day1_091500.png');image=png()
    result=store.ingest('study-main',key,image);asset=store.asset(result['asset_id'])
    path=store.blob_path(asset['sha256'],asset['ext']);path.write_bytes(b'corrupt')
    assert store.existing_exact('study-main',key,asset['sha256']) is None
    result=store.ingest('study-main',key,image,expected_sha=asset['sha256'])
    assert result['action']=='repaired' and path.read_bytes()==image

def test_features_use_the_paired_mask(store):
    rgb=store.ingest('study-main',parse_asset('rgb/201_1x2_Day1_091500.png'),png())
    store.ingest('study-main',parse_asset('masks/201_1x2_Day1_091500.png'),png(mask=True))
    f=store.observation(rgb['observation_id'])['features']
    assert f['valid'] and f['area_pixels']>100 and f['mean_rgb']==[150.,110.,45.]
    assert f['flags']==[] and len(f['vector'])==11

def test_csv_revisions_undo_and_spreadsheet_safety(store):
    result=store.ingest('study-main',parse_asset('rgb/201_1x2_Day1_091500.png'),png());obs=result['observation_id']
    first=store.save_label(obs,'in_progress','Reviewer','=unsafe',expected_revision=0)
    with pytest.raises(ValueError,match='Another review'):store.save_label(obs,'germinated','Reviewer',expected_revision=0)
    assert store.save_label(obs,'germinated','Reviewer',expected_revision=first['revision'])['revision']==2
    store.undo_label(obs)
    assert store.observation(obs)['label']['state']=='in_progress'
    rows=list(csv.DictReader(io.StringIO(store.csv_bytes().decode('utf-8-sig'))))
    assert rows[0]['filename']=='201_1x2_Day1_091500.png' and rows[0]['note']=="'=unsafe"
    assert len(store.rows('select * from label_history'))==3

def test_previous_hour_and_day_stay_with_the_same_seed(store):
    for name in ['201_1x2_Day1_091500.png','201_1x2_Day2_081500.png','201_1x2_Day2_091500.png','201_1x3_Day2_091500.png']:
        store.ingest('study-main',parse_asset('rgb/'+name),png())
    result=store.comparison(3)
    assert result['previous']['clock']=='081500' and result['previous']['exact_target']
    assert result['previous_day']['day']==1 and result['previous_day']['exact_target'] and len(result['timeline'])==3

def test_metadata_survives_batches_and_checks_experiment_identity(store):
    key=parse_asset('rgb/201_1x2_Day1_091500.png');first=store.ingest('study-main',key,png())
    document=json.dumps({'tray_id':'201','day':1,'filename_time':'091500','capture_date':'2026-11-18'}).encode()
    import_entries(store,'study-main',[('manifest.json',lambda:document)])
    assert store.observation(first['observation_id'])['capture_date']=='2026-11-18'
    second=store.ingest('study-main',parse_asset('masks/'+key.filename),png(mask=True))
    assert store.observation(second['observation_id'])['capture_date']=='2026-11-18'
    with pytest.raises(ValueError,match='different capture date'):
        store.capture_metadata('study-main',{('201',1,'091500'):{'capture_date':'2026-11-24'}})

def test_zip_cannot_write_outside_workspace(store,tmp_path):
    path=tmp_path/'bad.zip'
    with zipfile.ZipFile(path,'w') as z:z.writestr('../outside.png',png())
    with pytest.raises(ValueError,match='unsafe'):import_zip(store,'study-main',path)
    assert not (tmp_path/'outside.png').exists()

def test_later_mask_import_invalidates_old_measurements(store):
    key=parse_asset('rgb/201_1x1_Day1_071500.png')
    result=store.ingest('study-main',key,png())
    store.observation(result['observation_id'])
    assert store.one('select count(*) as n from features')['n']==1
    store.ingest('study-main',key.with_kind('mask'),png(mask=True))
    assert store.one('select count(*) as n from features')['n']==0
    measured=store.observation(result['observation_id'])['features']
    assert measured['valid'] and not any('Mask missing' in flag for flag in measured['flags'])
