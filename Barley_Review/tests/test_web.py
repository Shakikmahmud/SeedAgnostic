import io
import time
import zipfile
from reviewer import __version__
from reviewer.web import create_app
from conftest import png

def test_import_review_export_and_local_csrf_protection(store):
    app=create_app(store,True);client=app.test_client()
    try:
        assert client.get('/').status_code==200
        with client.session_transaction() as session:headers={'X-CSRF-Token':session['csrf']}
        assert client.get('/api/bootstrap').json['version'] == __version__
        assert client.post('/api/studies',json={'name':'Wrong origin'}).status_code==403
        assert client.post('/api/studies',json={'name':'Wrong origin'},headers={**headers,'Origin':'https://outside.example'}).status_code==403
        assert client.get('/api/bootstrap',headers={'Host':'outside.example'}).status_code==403
        archive=io.BytesIO()
        with zipfile.ZipFile(archive,'w') as z:
            z.writestr('tray_201/Day3/231500/rgb/201_1x2_Day3_231500.png',png())
            z.writestr('tray_201/Day3/231500/masks/201_1x2_Day3_231500.png',png(mask=True))
        archive.seek(0)
        response=client.post('/api/import/zip',data={'study_id':'study-main','file':(archive,'dataset.zip')},headers=headers)
        assert response.status_code==202,response.json
        deadline=time.monotonic()+10
        while time.monotonic()<deadline:
            job=client.get('/api/jobs/'+response.json['job_id']).json
            if job['status'] in {'done','error'}:break
            time.sleep(.02)
        assert job['status']=='done',job
        row=client.get('/api/observations?study_id=study-main').json['rows'][0]
        observation=client.get('/api/review/'+str(row['id'])).json['current']
        result=client.post('/api/review/'+str(row['id'])+'/label',json={'state':'in_progress','reviewer':'Researcher','image_sha':observation['selected']['rgb']['sha256'],'revision':0},headers=headers)
        assert result.status_code==200,result.json
        csv=client.get('/api/annotations.csv?study_id=study-main')
        assert csv.status_code==200 and b'201_1x2_Day3_231500.png' in csv.data
        assert client.get('/media/'+str(observation['selected']['rgb']['id'])+'?size=200').status_code==200
        assert client.post('/api/models/train',json={'approved':False},headers=headers).status_code==400
    finally:app.extensions['jobs'].pool.shutdown(wait=True)

def test_seed_specific_csv_has_only_the_requested_seed(store):
    app=create_app(store,True);client=app.test_client()
    try:
        client.get('/')
        for column in [1,2]:
            r=store.ingest('study-main',__import__('reviewer.naming',fromlist=['parse_asset']).parse_asset(f'rgb/201_1x{column}_Day1_071500.png'),png(seed=column))
            store.save_label(r['observation_id'],'not_germinated','Reviewer')
        result=client.get('/api/annotations.csv?study_id=study-main&tray_id=201&row=1&column=2')
        assert result.status_code==200
        assert b'201_1x2_Day1_071500.png' in result.data and b'201_1x1_Day1_071500.png' not in result.data
    finally:app.extensions['jobs'].pool.shutdown(wait=True)
