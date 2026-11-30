"""Panel identity must survive paper rotation without inventing missing cells."""
from pathlib import Path
import shutil
import time

import cv2
import numpy as np
import pytest

from barley.common import ROOT,load_config
from barley.vision import VisionError,detect_cells
from barley.web import create_app


def scene(angle=18,missing=False):
    image=np.full((760,1200,3),235,np.uint8)
    for r in range(4):
        for c in range(6):
            if missing and (r,c)==(1,5):continue
            center=(120+c*180,120+r*160)
            corners=np.rint(cv2.boxPoints((center,(80,80),angle if (r,c)==(1,5) else 0))).astype(np.int32)
            cv2.fillConvexPoly(image,corners,(25,25,25))
            cv2.ellipse(image,center,(15,6),20,0,360,(80,150,190),-1)
    # A sizeable dark triangle is not a rectangular panel and must not fill a gap.
    cv2.fillConvexPoly(image,np.array([[1090,660],[1180,660],[1180,735]],np.int32),(25,25,25))
    return image


@pytest.mark.parametrize('angle',[15,30,45])
def test_rotated_panel_is_kept_without_relaxing_shape_threshold(angle):
    config=load_config(ROOT/'config.example.json')
    assert config['layout']['min_panel_fill']==.70
    cells=detect_cells(scene(angle),config)
    assert len(cells)==24
    assert [(c['row'],c['column']) for c in cells]==[(r,c) for r in range(1,5) for c in range(1,7)]
    rotated=cells[11]
    assert rotated['panel_axis_fill']<.70
    assert rotated['panel_rotated_fill']>.95


def test_missing_panel_is_not_replaced_by_a_dark_non_panel():
    config=load_config(ROOT/'config.example.json')
    with pytest.raises(VisionError,match='Found 23 dark panels.*Nothing was renumbered'):
        detect_cells(scene(missing=True),config)


def test_auto_panel_mode_does_not_use_fixed_grid_box():
    config=load_config(ROOT/'config.example.json')
    config['layout']['fixed_grid_roi']=[.7,.7,.9,.9]
    assert len(detect_cells(scene(),config))==24


def test_calibration_explains_auto_mode_and_shows_app_version(tmp_path):
    config=load_config(ROOT/'config.example.json')
    config['data_dir']=str(tmp_path/'buffer')
    config['local_storage']['mode']='temporary_disk'
    app=create_app(config)
    try:
        client=app.test_client()
        code=(Path(config['data_dir'])/'access_code.txt').read_text().strip()
        client.post('/login',data={'code':code})
        (Path(config['data_dir'])/'captures'/'test-panel-layout').mkdir()
        page=client.get('/layout/test-panel-layout')
        assert page.status_code==200
        assert b'Automatic panel detection searches the whole image' in page.data
        assert b'used only in fixed-grid mode' in page.data
        assert b'Research capture \xc2\xb7 v0.5.2' in page.data
    finally:app.extensions['barley_pool'].shutdown(wait=True)


def test_failed_capture_can_retry_after_restart_without_changing_time_or_recapturing(tmp_path,monkeypatch):
    import barley.pipeline as pipeline
    import barley.web as web
    config=load_config(ROOT/'config.example.json')
    config['data_dir']=str(tmp_path/'buffer')
    config['local_storage']['mode']='temporary_disk'
    camera_calls=[]
    def capture(destination,settings):
        camera_calls.append(destination)
        shutil.copyfile(ROOT/'examples/final_tray.png',destination)
    monkeypatch.setattr(web,'capture_once',capture)
    actual_detector=pipeline.detect_cells
    def previous_failure(*args):raise VisionError('Found 23 dark panels; expected 24. Nothing was renumbered.')
    monkeypatch.setattr(pipeline,'detect_cells',previous_failure)
    def login(app):
        client=app.test_client()
        code=(Path(config['data_dir'])/'access_code.txt').read_text().strip()
        client.post('/login',data={'code':code})
        with client.session_transaction() as session:headers={'X-CSRF-Token':session['csrf_token']}
        return client,headers
    def wait(client,identifier,phase):
        deadline=time.monotonic()+30
        while time.monotonic()<deadline:
            response=client.get(f'/api/captures/{identifier}').json
            if response['state']['phase'] in {'error','ready'}:
                assert response['state']['phase']==phase,response
                return response
            time.sleep(.03)
        pytest.fail('Capture processing timed out')
    app=create_app(config)
    try:
        client,headers=login(app)
        response=client.post('/api/acquire',data={'mode':'camera','tray_id':'101','day':'1',
                             'capture_date':'2026-11-17','capture_time':'06.10','rotation_degrees':'180'},headers=headers)
        assert response.status_code==202
        identifier=response.json['capture_id']
        failed=wait(client,identifier,'error')
        assert failed['state']['capture_time']=='06:10:00'
        assert client.get('/alignment-image/'+identifier).status_code==200
    finally:app.extensions['barley_pool'].shutdown(wait=True)
    # Applying an update restarts the app, preserving its RAM capture workspace.
    monkeypatch.setattr(pipeline,'detect_cells',actual_detector)
    app=create_app(config)
    try:
        client,headers=login(app)
        response=client.post('/api/acquire',data={'mode':'reprocess','previous_capture':identifier,
                             'tray_id':'101','day':'9','capture_date':'2026-11-20','capture_time':'09.00',
                             'rotation_override':'180'},headers=headers)
        assert response.status_code==202
        result=wait(client,response.json['capture_id'],'ready')['manifest']
        assert result['day']==1 and result['capture_time']=='06:10:00'
        assert result['seed_count']==24 and len(camera_calls)==1
        assert result['frame_assets']['original']=='full_trays/101_Day1_061000.png'
        assert result['seeds'][0]['filename']=='101_1x1_Day1_061000.png'
        assert result['seeds'][0]['panel_detection']['panel_rotated_fill']>.7
        assert len(list((Path(config['data_dir'])/'captures'/result['capture_id']/'masks').glob('*.png')))==24
    finally:app.extensions['barley_pool'].shutdown(wait=True)
