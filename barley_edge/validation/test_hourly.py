"""Regression checks for the final compact tray and manual observation clock."""
import copy
import io
import json
import shutil
import time
from pathlib import Path

import cv2
import numpy as np
import pytest

from barley.common import ROOT,load_config,load_json,write_json
from barley.naming import frame_filename,filename_sort_key,normalize_clock,parse_seed_filename,seed_filename
from barley.pipeline import process_image
from barley.timepoints import manual_datetime
from barley.vision import VisionError,detect_cells,read_image,rectify
from barley.cloud import CloudError,capture_paths,image_records,upload_and_cleanup
from barley.web import create_app
from receiver import download_observation


class MemoryStore:
    bucket_name='barley-seed'
    def __init__(self):self.objects={};self.fail=False;self.corrupt=False
    def info(self):return {'name':self.bucket_name,'public':False}
    def list(self,prefix,offset=0,limit=100):return []
    def get(self,key):
        value=self.objects.get(key)
        return b'corrupted' if self.corrupt and value is not None and not key.endswith('.json') else value
    def put_new(self,key,payload,content_type):
        if self.fail:raise ConnectionError('Simulated lost connection')
        if key in self.objects:raise ValueError('Existing object')
        self.objects[key]=payload
    def remove(self,key):self.objects.pop(key,None)


@pytest.fixture
def settings(tmp_path):
    c=load_config(ROOT/'config.example.json')
    c['data_dir']=str(tmp_path/'buffer')
    c['local_storage']['mode']='temporary_disk'
    c['_config_path']=str(tmp_path/'config.json')
    persisted={k:v for k,v in c.items() if not k.startswith('_')}
    write_json(Path(c['_config_path']),persisted)
    return c


@pytest.fixture(scope='module')
def observation(tmp_path_factory):
    folder=tmp_path_factory.mktemp('hourly-photo')
    c=load_config(ROOT/'config.example.json')
    m=process_image(ROOT/'examples/final_tray.png',folder,c,capture_id='final-tray-test',tray_override='101',
                    day=1,capture_date='2026-11-17',capture_time='14:00:00',capture_source='demo')
    return folder,m


@pytest.mark.parametrize('value,wanted',[('00:00','000000'),('14:00','140000'),('23:59:59','235959'),('080102','080102'),('07.27','072700'),('00.00','000000'),('23.59','235900'),(' 07.27 ','072700')])
def test_clock_normalization(value,wanted):assert normalize_clock(value)==wanted


@pytest.mark.parametrize('value',['24:00','14:60','12:00:60','9:00','-1:00','6','','24.00','07.60','07.2'])
def test_invalid_clock_is_rejected(value):
    with pytest.raises(ValueError):normalize_clock(value)


def test_names_contain_manual_tray_seed_day_and_clock():
    assert seed_filename('101',1,3,2,capture_time='14:15')=='101_1x3_Day2_141500.png'
    assert frame_filename('101',2,'14:15:00')=='101_Day2_141500.png'
    assert seed_filename('1',4,6,1,capture_time='00:00')=='1_4x6_Day1_000000.png'
    assert len({frame_filename('101',1,f'{hour:02d}:00') for hour in range(24)})==24
    assert frame_filename('101',1,'00:00')!=frame_filename('101',2,'00:00')
    assert seed_filename('101',1,1,1,capture_time='07.27')=='101_1x1_Day1_072700.png'
    assert frame_filename('101',1,'07.27')=='101_Day1_072700.png'


def test_numeric_sort_and_legacy_names_remain_readable():
    names=['101_1x1_Day10_080000.png','101_1x1_Day2_140000.png','101_1x1_Day2_090000.png']
    assert sorted(names,key=filename_sort_key)==[names[2],names[1],names[0]]
    assert parse_seed_filename('101_1x1_Day1_4.png')['capture']==4
    assert parse_seed_filename(names[0])['capture_time']=='08:00:00'


def test_entered_time_zone_and_clock_change_validation():
    c=manual_datetime('2026-11-17','14:00','Europe/London')
    assert c['filename_time']=='140000' and c['captured_at_utc']=='2026-11-17T14:00:00+00:00'
    summer=manual_datetime('2026-07-01','14:00','Europe/London')
    assert summer['captured_at_utc']=='2026-07-01T13:00:00+00:00'
    with pytest.raises(ValueError,match='does not exist'):manual_datetime('2026-03-29','01:30','Europe/London')
    with pytest.raises(ValueError,match='occurs twice'):manual_datetime('2026-10-25','01:30','Europe/London')


def test_conflicting_time_inputs_are_rejected_before_processing(settings,tmp_path):
    with pytest.raises(ValueError,match='conflicts'):
        process_image(ROOT/'examples/final_tray.png',tmp_path/'bad',settings,capture_id='conflicting-time',
                      tray_override='101',day=1,capture_date='2026-11-17',capture_time='14:00',
                      captured_at='2026-11-17T15:00:00+00:00')
    assert not (tmp_path/'bad').exists()


def test_final_photo_orientation_and_complete_names(observation):
    folder,m=observation
    assert m['rows']==4 and m['columns']==6 and m['seed_count']==24
    assert m['naming_mode']=='manual_time' and m['capture_number'] is None and m['interval_hours']==1
    assert m['tray_id_source']=='manual_entry' and m['layout']['rotation_degrees']==180
    assert m['reported_seed_spacing_cm']==1.0
    assert m['seeds'][0]['filename']=='101_1x1_Day1_140000.png'
    assert m['seeds'][-1]['filename']=='101_4x6_Day1_140000.png'
    assert Path(m['frame_assets']['original']).name=='101_Day1_140000.png'
    raw=cv2.imread(str(folder/m['frame_assets']['original']))
    aligned=cv2.imread(str(folder/m['frame_assets']['rectified']))
    assert np.array_equal(raw,read_image(ROOT/'examples/final_tray.png'))
    assert np.array_equal(aligned,cv2.rotate(raw,cv2.ROTATE_180))
    assert [x['text'] for x in m['label_ocr']['rows']]==list('1234')


def test_masks_are_binary_background_black_and_native_pixels_preserved(observation):
    folder,m=observation
    for seed in m['seeds']:
        crop=cv2.imread(str(folder/seed['assets']['crop']))
        rgb=cv2.imread(str(folder/seed['assets']['masked_rgb']))
        mask=cv2.imread(str(folder/seed['assets']['binary_mask']),cv2.IMREAD_GRAYSCALE)
        assert crop.shape==rgb.shape and mask.shape==crop.shape[:2]
        assert set(np.unique(mask))=={0,255}
        assert np.all(rgb[mask==0]==0) and np.array_equal(rgb[mask>0],crop[mask>0])
        assert cv2.connectedComponents(mask)[0]==2
        assert all(Path(p).name==seed['filename'] for p in seed['assets'].values())


def test_kernel_bodies_are_not_cut_away_by_panel_notches(observation):
    folder,m=observation
    for index in (1,13):
        mask=cv2.imread(str(folder/m['seeds'][index]['assets']['binary_mask']),cv2.IMREAD_GRAYSCALE)
        contours,_=cv2.findContours(mask,cv2.RETR_EXTERNAL,cv2.CHAIN_APPROX_SIMPLE)
        contour=max(contours,key=cv2.contourArea)
        assert cv2.contourArea(contour)/cv2.contourArea(cv2.convexHull(contour))>.9
        assert np.count_nonzero(mask)>2800


def test_missing_panel_stops_without_renumbering(settings):
    aligned=rectify(read_image(ROOT/'examples/final_tray.png'),settings['layout'])
    cells=detect_cells(aligned,settings);x,y,w,h=cells[8]['box']
    aligned[y-3:y+h+3,x-3:x+w+3]=255
    with pytest.raises(VisionError,match='Nothing was renumbered'):detect_cells(aligned,settings)


def test_cloud_grouping_and_all_77_objects_are_verified_before_cleanup(observation,settings,tmp_path):
    source,m=observation;folder=tmp_path/'capture';shutil.copytree(source,folder)
    store=MemoryStore()
    result=upload_and_cleanup(folder,settings,confirmed=True,backend=store)
    assert result['verified_objects']==77 and result['cleanup']['complete']
    assert len(store.objects)==77
    assert any('/tray_101/Day1/140000/rgb/101_1x1_Day1_140000.png' in key for key in store.objects)
    assert not list(folder.rglob('*.png')) and not list(folder.rglob('*.jpg'))
    assert upload_and_cleanup(folder,settings,confirmed=True,backend=store)['already_uploaded']
    downloaded=download_observation(store,result['marker_key'],tmp_path/'received')
    assert downloaded['capture_time']=='14:00:00'
    assert len(list((tmp_path/'received').rglob('rgb/*.png')))==24


def test_failed_readback_retains_images(observation,settings,tmp_path):
    source,m=observation;folder=tmp_path/'capture';shutil.copytree(source,folder)
    store=MemoryStore();store.corrupt=True
    with pytest.raises(CloudError,match='verification failed'):
        upload_and_cleanup(folder,settings,confirmed=True,backend=store)
    assert (folder/m['frame_assets']['original']).is_file()
    assert len(list((folder/'masks').glob('*.png')))==24


def test_existing_timepoint_cannot_be_silently_overwritten(observation,settings,tmp_path):
    source,m=observation
    first=tmp_path/'first';second=tmp_path/'second'
    shutil.copytree(source,first);shutil.copytree(source,second)
    store=MemoryStore();upload_and_cleanup(first,settings,confirmed=True,backend=store)
    changed=load_json(second/'manifest.json');changed['capture_id']='different-observation'
    write_json(second/'manifest.json',changed)
    with pytest.raises(CloudError,match='Nothing was overwritten'):
        upload_and_cleanup(second,settings,confirmed=True,backend=store)
    assert (second/m['frame_assets']['original']).is_file()


def test_misnamed_seed_is_refused(observation):
    _,m=observation;bad=copy.deepcopy(m)
    bad['seeds'][0]['filename']='101_1x1_Day1_150000.png'
    with pytest.raises(CloudError):image_records(bad)


def test_manual_inputs_survive_acquisition_reprocessing_and_cloud_preview(settings,monkeypatch,tmp_path):
    import barley.web as web
    calls=[]
    def frame(destination,camera):
        calls.append(destination);shutil.copyfile(ROOT/'examples/final_tray.png',destination)
    monkeypatch.setattr(web,'capture_once',frame)
    monkeypatch.setattr(web,'utc_now',lambda:'2026-11-17T19:25:30+00:00')
    store=MemoryStore()
    upload=web.upload_and_cleanup;read=web.read_cloud_asset
    monkeypatch.setattr(web,'upload_and_cleanup',lambda folder,c,**kw:upload(folder,c,backend=store,**kw))
    monkeypatch.setattr(web,'read_cloud_asset',lambda folder,c,relative:read(folder,c,relative,backend=store))
    app=create_app(settings);client=app.test_client()
    code=(Path(settings['data_dir'])/'access_code.txt').read_text().strip()
    client.post('/login',data={'code':code})
    with client.session_transaction() as session:headers={'X-CSRF-Token':session['csrf_token']}
    def finished(identifier):
        deadline=time.monotonic()+30
        while time.monotonic()<deadline:
            value=client.get(f'/api/captures/{identifier}').json
            if value['state']['phase'] in {'ready','error'}:
                assert value['state']['phase']=='ready',value
                return value['manifest']
            time.sleep(.03)
        pytest.fail('Processing timed out')
    try:
        # Missing time is refused before touching the camera.
        response=client.post('/api/acquire',data={'mode':'camera','tray_id':'101','day':'1'},headers=headers)
        assert response.status_code==400 and not calls
        form={'mode':'camera','tray_id':'101','day':'2','capture_date':'2026-11-17','capture_time':'07.27','rotation_degrees':'180'}
        response=client.post('/api/acquire',data={**form,'capture_time':'07.60'},headers=headers)
        assert response.status_code==400 and not calls
        response=client.post('/api/acquire',data=form,headers=headers)
        assert response.status_code==202
        first=finished(response.json['capture_id'])
        assert first['captured_at_utc']=='2026-11-17T07:27:00+00:00'
        assert first['device_acquired_at_utc']=='2026-11-17T19:25:30+00:00'
        assert first['seeds'][0]['filename']=='101_1x1_Day2_072700.png'
        assert first['frame_assets']['original']=='full_trays/101_Day2_072700.png'
        assert first['capture_time']=='07:27:00'
        assert client.get(f"/alignment-image/{first['capture_id']}").status_code==200
        response=client.post(f"/api/captures/{first['capture_id']}/upload",json={'confirmed':True},headers=headers)
        assert response.status_code==202
        deadline=time.monotonic()+30
        while time.monotonic()<deadline:
            state=client.get(f"/api/captures/{first['capture_id']}").json['state']
            if state['phase'] in {'uploaded','upload_error'}:break
            time.sleep(.03)
        assert state['phase']=='uploaded',state
        assert len(store.objects)==77
        assert any('/tray_101/Day2/072700/masks/101_1x1_Day2_072700.png' in key for key in store.objects)
        assert not list((Path(settings['data_dir'])/'captures'/first['capture_id']).rglob('*.png'))
        assert client.get(f"/files/{first['capture_id']}/{first['frame_assets']['original']}").status_code==200
        assert client.get(f"/alignment-image/{first['capture_id']}").status_code==200
        # The capture form's current day/time/rotation must not silently relabel an old image.
        response=client.post('/api/acquire',data={'mode':'reprocess','previous_capture':first['capture_id'],
                                                 'tray_id':'101','day':'8','capture_date':'2026-11-20',
                                                 'capture_time':'09:00','rotation_degrees':'0'},headers=headers)
        second=finished(response.json['capture_id'])
        assert second['day']==2 and second['capture_time']=='07:27:00'
        assert second['layout']['rotation_degrees']==180
        assert second['device_acquired_at_utc']==first['device_acquired_at_utc']
        assert len(calls)==1
        page=client.get('/').data
        assert b'Hour (HH.MM)' in page and b'name="capture_number"' not in page
        assert b'name="capture_time" type="text"' in page and b'placeholder="07.27"' in page
    finally:app.extensions['barley_pool'].shutdown(wait=True)
