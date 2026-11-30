import hashlib
import json
import httpx
from reviewer.cloud import StorageReader,preview_sync,perform_sync,public_config,save_config
from reviewer.naming import parse_asset
from conftest import png
PREFIX='experiment-real'

class Reader:
    def __init__(self,objects):self.objects=objects;self.downloads=[]
    def pages(self,prefix):
        return iter([{'name':k.rsplit('/',1)[1]} for k in self.objects if k.startswith(prefix+'/')]) if prefix==PREFIX+'/_complete' else iter([])
    def get(self,key,max_bytes=None):self.downloads.append(key);return self.objects.get(key)

def cloud_record(day,clock):
    objects={};records=[]
    for kind,data in [('rgb',png()),('masks',png(mask=True))]:
        key=f'{PREFIX}/tray_201/Day{day}/{clock}/{kind}/201_1x2_Day{day}_{clock}.png'
        objects[key]=data;records.append({'object_key':key,'path':kind+'/'+key.rsplit('/',1)[1],'size_bytes':len(data),'sha256':hashlib.sha256(data).hexdigest()})
    marker={'schema_version':'barley-storage/1','state':'complete','manifest':{'tray_id':'201','day':day,'filename_time':clock,'capture_date':'2026-11-20'},'objects':records}
    objects[f'{PREFIX}/_complete/201_Day{day}_{clock}.json']=json.dumps(marker).encode()
    return objects

def test_supabase_fills_2315_gap_without_duplicate_day3_images(store):
    local=parse_asset('rgb/201_1x2_Day3_221500.png');store.ingest('study-main',local,png())
    store.ingest('study-main',parse_asset('masks/'+local.filename),png(mask=True))
    reader=Reader({**cloud_record(3,'221500'),**cloud_record(3,'231500'),**cloud_record(4,'001500')})
    plan=preview_sync(store,'study-main',reader,PREFIX)
    assert (plan['objects'],plan['already_local'],plan['to_check_or_download'])==(6,2,4)
    reader.downloads=[];result=perform_sync(store,plan['plan_id'],reader)
    assert result['added']==4 and result['duplicate']==2 and result['errors']==0 and len(reader.downloads)==4
    sequence=store.timeline('study-main','201',1,2)
    assert [(o['day'],o['clock']) for o in sequence]==[(3,'221500'),(3,'231500'),(4,'001500')]
    assert store.observation(sequence[0]['id'])['capture_date']=='2026-11-20'
    reader.downloads=[];again=perform_sync(store,plan['plan_id'],reader)
    assert again['added']==0 and again['duplicate']==6 and not reader.downloads

def test_wrong_hash_and_missing_cloud_files_are_reported(store):
    objects=cloud_record(3,'231500');reader=Reader(objects);plan=preview_sync(store,'study-main',reader,PREFIX)
    for key in list(objects):
        if '/rgb/' in key:objects[key]=png(1,1)
        if '/masks/' in key:del objects[key]
    result=perform_sync(store,plan['plan_id'],reader)
    assert result['errors']==2 and result['added']==0
    assert store.summary('study-main')['observations']==0

def test_storage_reader_has_no_mutation_methods_or_key_in_url():
    calls=[]
    def handle(request):
        calls.append(request)
        return httpx.Response(200,json=[{'name':'experiment-real','id':None,'metadata':None}]) if request.method=='POST' else httpx.Response(200,content=png())
    reader=StorageReader('https://example.supabase.co','sb_secret_test','barley-seed',httpx.Client(transport=httpx.MockTransport(handle)))
    assert reader.list('')[0]['name']=='experiment-real'
    assert reader.get('experiment-real/rgb/201_1x2_Day3_231500.png')
    assert [r.method for r in calls]==['POST','GET'] and all('sb_secret' not in str(r.url) for r in calls)
    assert '/object/authenticated/barley-seed/' in str(calls[1].url)
    assert not hasattr(reader,'remove') and not hasattr(reader,'upload')
    reader.close()


def test_cloud_defaults_are_blank_and_saved_connection_is_retained(store, monkeypatch):
    monkeypatch.delenv('BARLEY_SUPABASE_KEY', raising=False)
    defaults = public_config(store)
    assert defaults == {'url': '', 'bucket': 'barley-seed', 'prefix': '', 'key_configured': False}

    connection = {'url': 'https://example.supabase.co', 'bucket': 'test-bucket', 'prefix': 'test-run'}
    save_config(store, connection)
    assert public_config(store) == {**connection, 'key_configured': False}
