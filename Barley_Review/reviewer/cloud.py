from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
import time
from urllib.parse import quote,urlparse

import httpx

from .features import MAX_IMAGE_BYTES
from .importing import metadata_from_document
from .naming import clean_relative,parse_asset
from .store import dump,now,uid


class CloudError(ValueError):pass


def validate_url(value):
    text=str(value).strip().rstrip('/');parts=urlparse(text)
    if parts.scheme!='https' or not parts.hostname or not parts.hostname.endswith('.supabase.co') or parts.path or parts.query or parts.fragment or parts.username or parts.password or parts.port:
        raise ValueError('Use the Supabase HTTPS Project URL, such as https://PROJECT.supabase.co.')
    return text


def public_config(store):
    config=store.setting('cloud',{'url':'','bucket':'barley-seed','prefix':''})
    return {**config,'key_configured':bool(os.environ.get('BARLEY_SUPABASE_KEY') or (store.root/'cloud.key').is_file())}


def save_config(store,payload):
    config={'url':validate_url(payload.get('url','')),'bucket':str(payload.get('bucket','barley-seed')).strip(),
            'prefix':str(payload.get('prefix','')).strip().strip('/')}
    if not re.fullmatch(r'[A-Za-z0-9_-]{1,100}',config['bucket']):raise ValueError('Use the exact Storage bucket name.')
    if config['prefix']:config['prefix']=clean_relative(config['prefix'])
    key=str(payload.get('secret_key','')).strip()
    if key:
        if not (key.startswith('sb_secret_') or key.startswith('eyJ')):raise ValueError('Enter the server-side secret key locally; a publishable key cannot read this private bucket.')
        path=store.root/'cloud.key';temporary=path.with_suffix('.key.part');temporary.write_text(key,encoding='utf-8');temporary.chmod(0o600);temporary.replace(path)
    if payload.get('clear_key'):
        (store.root/'cloud.key').unlink(missing_ok=True)
    store.set_setting('cloud',config)
    return public_config(store)


class StorageReader:
    """GET and object-list POST only; this client has no cloud mutation methods."""
    def __init__(self,url,key,bucket,client=None):
        self.url=validate_url(url);self.key=key;self.bucket=bucket
        self.client=client or httpx.Client(timeout=httpx.Timeout(60,connect=15),follow_redirects=False)
        self.headers={'apikey':key,'Authorization':'Bearer '+key}

    def close(self):self.client.close()

    def request(self,method,path,payload=None,max_bytes=MAX_IMAGE_BYTES):
        for attempt in range(3):
            try:
                with self.client.stream(method,self.url+'/storage/v1/'+path,headers=self.headers,json=payload) as response:
                    if response.status_code in {429,502,503,504} and attempt<2:
                        time.sleep(.4*(2**attempt));continue
                    if response.status_code==404:return None
                    if response.status_code>=400:
                        raise CloudError(f'Supabase returned HTTP {response.status_code}. Check the Project URL, private bucket and server-side key.')
                    data=bytearray()
                    for part in response.iter_bytes(256*1024):
                        data.extend(part)
                        if len(data)>max_bytes:raise CloudError('A cloud object is larger than the allowed limit.')
                    return bytes(data)
            except (httpx.TimeoutException,httpx.TransportError):
                if attempt==2:raise CloudError('Supabase could not be reached. Check the connection and retry; local data is unchanged.') from None
                time.sleep(.4*(2**attempt))
        raise CloudError('Supabase request did not finish.')

    def list(self,prefix,offset=0,limit=100):
        data=self.request('POST','object/list/'+quote(self.bucket,safe=''),{'prefix':prefix,'limit':limit,'offset':offset,'sortBy':{'column':'name','order':'asc'}})
        if data is None:raise CloudError('Storage bucket not found.')
        value=json.loads(data)
        if not isinstance(value,list):raise CloudError('Unexpected Storage listing response.')
        return value

    def pages(self,prefix):
        offset=0
        while True:
            page=self.list(prefix,offset,100)
            yield from page
            if len(page)<100:break
            offset+=100
            if offset>200_000:raise CloudError('The folder contains too many objects; choose a narrower prefix.')

    def get(self,key,max_bytes=MAX_IMAGE_BYTES):return self.request('GET','object/authenticated/'+quote(self.bucket,safe='')+'/'+quote(clean_relative(key),safe='/'),max_bytes=max_bytes)


def reader_for(store):
    config=public_config(store);path=store.root/'cloud.key'
    key=os.environ.get('BARLEY_SUPABASE_KEY','').strip() or (path.read_text().strip() if path.is_file() else '')
    if not key:raise CloudError('Save the Supabase secret key in Settings on this computer first.')
    return StorageReader(config['url'],key,config['bucket'])


def root_prefixes(reader):
    return [r['name'] for r in reader.pages('') if r.get('name') and not r.get('id') and not r.get('metadata') and '-demo' not in r['name']]


def inventory(reader,prefix,progress=None,include_context=False):
    prefix=clean_relative(prefix).rstrip('/')
    if '-demo' in prefix:raise CloudError('Choose the research experiment prefix, not a demonstration folder.')
    allowed={'rgb','mask'}|({'crop','full_tray','rectified','overlay','contact_sheet'} if include_context else set())
    markers=[r for r in reader.pages(prefix+'/_complete') if str(r.get('name','')).endswith('.json')]
    records=[];seen=set();issues=[]
    def append(key,sha=None,size=None,metadata=None,version=None):
        key=clean_relative(key)
        if not key.startswith(prefix+'/'):raise CloudError('An inventory object points outside the selected experiment.')
        identity=parse_asset(key)
        if not identity or identity.kind not in allowed or key in seen:return
        if sha is not None and not re.fullmatch('[0-9a-f]{64}',str(sha)):raise CloudError('An image has an invalid checksum in its completion record.')
        if size is not None and (int(size)<1 or int(size)>MAX_IMAGE_BYTES):raise CloudError('An image has an invalid size in its completion record.')
        seen.add(key);records.append({'key':key,'sha256':sha,'bytes':int(size) if size else None,'metadata':metadata or {},'version':version})
    if markers:
        for index,item in enumerate(markers):
            name=clean_relative(item['name'])
            if '/' in name:raise CloudError('Invalid completion filename.')
            data=reader.get(prefix+'/_complete/'+name,max_bytes=8*1024*1024)
            if data is None:continue
            try:
                document=json.loads(data)
                if document.get('state')!='complete':continue
                manifest=document['manifest'];metadata_map=metadata_from_document(data)
                expected=(str(manifest['tray_id']),int(manifest['day']),str(manifest['filename_time']))
                for record in document['objects']:
                    identity=parse_asset(record['object_key'])
                    if identity and (identity.tray,identity.day,identity.clock)!=expected:raise ValueError('Filename and completion time do not match.')
                    append(record['object_key'],record.get('sha256'),record.get('size_bytes'),metadata_map.get(expected))
            except (ValueError,TypeError,KeyError) as exc:
                if len(issues)<20:issues.append(name+': '+str(exc))
            if progress and (index%5==0 or index+1==len(markers)):progress((index+1)/max(1,len(markers)),f'Checking completion records {index+1} / {len(markers)}')
    else:
        queue=[prefix];folders=0
        while queue:
            parent=queue.pop();folders+=1
            if folders>10_000:raise CloudError('Too many cloud folders. Select the experiment root more narrowly.')
            for item in reader.pages(parent):
                name=clean_relative(str(item.get('name','')))
                if '/' in name:raise CloudError('Unexpected nested name in cloud listing.')
                full=parent+'/'+name
                if item.get('id') is None and item.get('metadata') is None:
                    if name not in {'_complete','.emptyFolderPlaceholder'}:queue.append(full)
                elif Path(name).suffix.lower() in {'.png','.jpg','.jpeg','.webp'}:
                    append(full,size=item.get('metadata',{}).get('size'),version=str(item.get('updated_at','')))
            if progress:progress(0,f'Checking image folders: {folders:,}; found {len(records):,} images')
    return records,issues,bool(markers)


def preview_sync(store,study_id,reader,prefix,include_context=False,progress=None):
    store.study(study_id)
    records,issues,verified=inventory(reader,prefix,progress,include_context)
    blocked={r['tray_id'] for r in store.rows('select tray_id from deleted_trays where study_id=?',(study_id,))}
    ignored=sum(parse_asset(r['key']).tray in blocked for r in records)
    records=[r for r in records if parse_asset(r['key']).tray not in blocked]
    if ignored:issues.append(f'{ignored} cloud images skipped because their tray was deleted locally. Use Settings to allow importing again.')
    present=0
    for record in records:
        key=parse_asset(record['key'])
        if record['sha256'] and store.existing_exact(study_id,key,record['sha256']):present+=1
    identifier=uid();config=public_config(store)
    manifest={'id':identifier,'study_id':study_id,'prefix':prefix,'config':{'url':config['url'],'bucket':config['bucket']},'created':now(),'records':records}
    (store.root/'imports'/('cloud-plan-'+identifier+'.json')).write_text(dump(manifest))
    trays=sorted({parse_asset(r['key']).tray for r in records},key=int)
    return {'plan_id':identifier,'objects':len(records),'already_local':present,'to_check_or_download':len(records)-present,
            'verified_inventory':verified,'trays':trays,'issues':issues,'prefix':prefix,
            'message':'Matches are checked by complete identity and checksum. Unknown hashes are downloaded once for comparison.'}


def perform_sync(store,plan_id,reader,progress=None):
    if not re.fullmatch('[0-9a-f]{16}',str(plan_id)):raise ValueError('Invalid sync preview. Check the cloud again.')
    path=store.root/'imports'/('cloud-plan-'+plan_id+'.json')
    if not path.is_file():raise ValueError('The sync preview is unavailable. Check the cloud again.')
    plan=json.loads(path.read_text());config=public_config(store)
    if plan['config']!={'url':config['url'],'bucket':config['bucket']}:raise ValueError('The cloud connection changed. Check it again before syncing.')
    report={'added':0,'duplicate':0,'conflict':0,'repaired':0,'skipped':0,'errors':0,'issues':[],'downloaded_bytes':0}
    for index,record in enumerate(plan['records']):
        try:
            key=parse_asset(record['key'])
            if store.tray_deleted(plan['study_id'],key.tray):
                report['skipped']+=1
                continue
            if record['metadata']:store.capture_metadata(plan['study_id'],{(key.tray,key.day,key.clock):record['metadata']})
            existing=store.existing_exact(plan['study_id'],key,record['sha256']) if record['sha256'] else None
            if existing:
                store.register_source(existing['id'],'supabase',record['key'],record['sha256'],record['version']);report['duplicate']+=1
            else:
                data=reader.get(record['key'])
                if data is None:raise CloudError('Image is absent from cloud storage; the completion record may be older than a cleanup.')
                if record['bytes'] and len(data)!=record['bytes']:raise CloudError('Downloaded size does not match the cloud completion record.')
                outcome=store.ingest(plan['study_id'],key,data,'supabase',record['key'],record['metadata'],record['sha256'],record['version'])
                report[outcome['action']]+=1;report['downloaded_bytes']+=len(data)
        except Exception as exc:
            report['errors']+=1
            if len(report['issues'])<25:report['issues'].append(record['key']+': '+str(exc))
        if progress and (index%10==0 or index+1==len(plan['records'])):progress((index+1)/max(1,len(plan['records'])),f'Syncing {index+1:,} / {len(plan["records"]):,} images')
    store.export_labels()
    return report
