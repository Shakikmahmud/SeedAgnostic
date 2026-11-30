from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime,timezone
import csv
import hashlib
import io
import json
import os
from pathlib import Path
import secrets
import sqlite3
import threading
import uuid

from .features import inspect_image,measure,FEATURE_VERSION
from .naming import AssetKey,STATES,STATE_NAMES,clock_label,normalize_clock


def now():return datetime.now(timezone.utc).isoformat(timespec='seconds')
def dump(value):return json.dumps(value,ensure_ascii=False,separators=(',',':'),allow_nan=False)
def uid():return uuid.uuid4().hex[:16]


SCHEMA='''
pragma journal_mode=WAL;
pragma foreign_keys=ON;
create table if not exists settings(key text primary key,value text not null);
create table if not exists studies(id text primary key,name text not null,protocol text not null,created text not null);
create table if not exists trays(study_id text not null,tray_id text not null,name text not null,rows integer not null,columns integer not null,start_clock text,created text not null,primary key(study_id,tray_id),foreign key(study_id) references studies(id));
create table if not exists observations(id integer primary key,study_id text not null,tray_id text not null,row_no integer not null,column_no integer not null,day integer not null,clock text not null,axis_seconds integer not null,capture_date text,metadata text not null default '{}',unique(study_id,tray_id,row_no,column_no,day,clock),foreign key(study_id,tray_id) references trays(study_id,tray_id));
create table if not exists deleted_trays(study_id text not null,tray_id text not null,deleted_at text not null,primary key(study_id,tray_id));
create table if not exists capture_metadata(study_id text not null,tray_id text not null,day integer not null,clock text not null,value text not null,primary key(study_id,tray_id,day,clock));
create table if not exists assets(id integer primary key,observation_id integer not null,kind text not null,sha256 text not null,pixel_sha text not null,ext text not null,bytes integer not null,width integer not null,height integer not null,active integer not null,created text not null,unique(observation_id,kind,pixel_sha),foreign key(observation_id) references observations(id));
create unique index if not exists one_selected_asset on assets(observation_id,kind) where active=1;
create index if not exists asset_sha on assets(sha256);
create index if not exists observation_sequence on observations(study_id,tray_id,row_no,column_no,axis_seconds);
create table if not exists sources(id integer primary key,asset_id integer not null,origin text not null,path text not null,source_sha text,version text,seen text not null,unique(asset_id,origin,path));
create table if not exists labels(observation_id integer primary key,state text not null,reviewer text not null,note text not null,image_sha text not null,updated text not null,revision integer not null,foreign key(observation_id) references observations(id));
create table if not exists label_history(id integer primary key,observation_id integer not null,previous text,current text,action text not null,created text not null);
create table if not exists features(observation_id integer primary key,signature text not null,value text not null);
create table if not exists jobs(id text primary key,kind text not null,status text not null,progress real not null,message text not null,result text,created text not null,updated text not null);
create table if not exists plans(id text primary key,study_id text not null,revision integer not null,manifest text not null,created text not null);
create table if not exists models(id text primary key,name text not null,adapter text not null,manifest text not null,path text not null,active integer not null default 0,created text not null);
create table if not exists predictions(id integer primary key,observation_id integer not null,model_id text not null,input_sha text not null,value text not null,created text not null,unique(observation_id,model_id,input_sha));
'''


DEFAULT_PROTOCOL={'confirmed':False,'definitions':{'not_germinated':'No visible growth meeting the agreed germination criterion.','in_progress':'Visible early development, below the agreed germination criterion.','germinated':'The seed meets the study\'s agreed germination criterion.'},'criterion':'Specify your biological germination criterion before training.','reviewer':'Researcher'}


class Store:
    def __init__(self,root):
        self.root=Path(root).expanduser().resolve();self.root.mkdir(parents=True,exist_ok=True)
        self.db_path=self.root/'review.sqlite3';self.lock=threading.RLock();self._validated_blobs={}
        for folder in ('blobs','thumbnails','imports','exports','models','logs'): (self.root/folder).mkdir(exist_ok=True)
        with self.connect() as c:
            c.executescript(SCHEMA)
            c.execute("insert or ignore into settings values('revision','0')")
            c.execute("insert or ignore into settings values('csrf',?)",(dump(secrets.token_urlsafe(32)),))
            c.execute("insert or ignore into studies values('study-main','Barley study',?,?)",(dump(DEFAULT_PROTOCOL),now()))
            c.execute("update jobs set status='interrupted',message='The app stopped before this job finished. Run it again.',updated=? where status in ('running','queued')",(now(),))
        if self.setting('pending_purge'):
            from .purging import finish_cleanup
            finish_cleanup(self)
        self.export_labels()

    @contextmanager
    def connect(self):
        connection=sqlite3.connect(self.db_path,timeout=30)
        connection.row_factory=sqlite3.Row
        connection.execute('pragma foreign_keys=ON')
        try:
            yield connection
            connection.commit()
        except BaseException:
            connection.rollback();raise
        finally:connection.close()

    def rows(self,sql,params=()):
        with self.connect() as c:return [dict(r) for r in c.execute(sql,params)]

    def one(self,sql,params=()):
        rows=self.rows(sql,params);return rows[0] if rows else None

    def setting(self,key,default=None):
        row=self.one('select value from settings where key=?',(key,));return json.loads(row['value']) if row else default

    def set_setting(self,key,value):
        with self.connect() as c:c.execute('insert into settings values(?,?) on conflict(key) do update set value=excluded.value',(key,dump(value)))

    def revision(self):return int(self.setting('revision',0))

    def bump(self,c):
        c.execute("update settings set value=cast(cast(value as integer)+1 as text) where key='revision'")

    def study(self,study_id):
        result=self.one('select * from studies where id=?',(study_id,))
        if not result:raise ValueError('Choose an existing experiment.')
        result['protocol']=json.loads(result['protocol']);return result

    def add_study(self,name):
        name=str(name).strip()[:100]
        if not name:raise ValueError('Enter an experiment name.')
        identifier=uid()
        with self.connect() as c:c.execute('insert into studies values(?,?,?,?)',(identifier,name,dump(DEFAULT_PROTOCOL),now()))
        return identifier

    def save_protocol(self,study_id,payload):
        self.study(study_id)
        definitions={s:str(payload.get('definitions',{}).get(s,'')).strip()[:1000] for s in STATES}
        if not all(definitions.values()):raise ValueError('Describe all three review states.')
        criterion=str(payload.get('criterion','')).strip()[:2000]
        if payload.get('confirmed') and (len(criterion)<10 or criterion==DEFAULT_PROTOCOL['criterion']):raise ValueError('Enter the actual germination criterion used by reviewers.')
        protocol={'definitions':definitions,'criterion':criterion,'confirmed':bool(payload.get('confirmed')),'reviewer':str(payload.get('reviewer','Researcher')).strip()[:100] or 'Researcher'}
        with self.lock,self.connect() as c:
            c.execute('update studies set protocol=? where id=?',(dump(protocol),study_id));self.bump(c)
        return protocol

    def add_tray(self,study_id,tray_id,name='',rows=4,columns=6,start_clock=None,dry_reference_clock=None):
        import re
        self.study(study_id);tray_id=str(tray_id).strip()
        if not re.fullmatch(r'[0-9]{1,6}',tray_id):raise ValueError('Tray number must contain 1–6 digits.')
        rows,columns=int(rows),int(columns)
        if not 1<=rows<=100 or not 1<=columns<=100:raise ValueError('Tray dimensions must be between 1 and 100.')
        if self.tray_deleted(study_id,tray_id):raise ValueError('This tray was deleted. Allow importing it again in Settings before reusing its number.')
        clock=normalize_clock(start_clock) if start_clock else None
        dry_clock = normalize_clock(dry_reference_clock) if dry_reference_clock else None
        with self.lock,self.connect() as c:
            existing=c.execute('select 1 from trays where study_id=? and tray_id=?',(study_id,tray_id)).fetchone()
            if existing:
                maximum=c.execute('select coalesce(max(row_no),0),coalesce(max(column_no),0) from observations where study_id=? and tray_id=?',(study_id,tray_id)).fetchone()
                if maximum[0]>rows or maximum[1]>columns:raise ValueError('The tray already contains positions outside those dimensions.')
            c.execute('insert into trays values(?,?,?,?,?,?,?) on conflict(study_id,tray_id) do update set name=excluded.name,rows=excluded.rows,columns=excluded.columns,start_clock=excluded.start_clock',
                      (study_id,tray_id,str(name).strip()[:100] or f'Tray {tray_id}',rows,columns,clock,now()))
            if dry_reference_clock is not None:
                key = f'svm_dry_reference:{study_id}:{tray_id}'
                if dry_clock:
                    c.execute('insert into settings values(?,?) on conflict(key) do update set value=excluded.value',
                              (key, dump(dry_clock)))
                else:
                    c.execute('delete from settings where key=?', (key,))
            self.bump(c)
        return tray_id

    def tray_deleted(self,study_id,tray_id):
        return bool(self.one('select 1 from deleted_trays where study_id=? and tray_id=?',(study_id,str(tray_id))))

    def allow_reimport(self,study_id,tray_id):
        with self.lock,self.connect() as c:
            c.execute('delete from deleted_trays where study_id=? and tray_id=?',(study_id,str(tray_id)));self.bump(c)

    def blob_path(self,sha,ext):
        import re
        if not re.fullmatch('[0-9a-f]{64}',sha) or ext not in {'.png','.jpg','.webp'}:raise ValueError('Invalid image reference.')
        return self.root/'blobs'/sha[:2]/(sha+ext)

    def source(self,c,asset_id,origin,path,source_sha=None,version=None):
        c.execute('insert into sources(asset_id,origin,path,source_sha,version,seen) values(?,?,?,?,?,?) on conflict(asset_id,origin,path) do update set source_sha=excluded.source_sha,version=excluded.version,seen=excluded.seen',
                  (asset_id,str(origin)[:40],str(path)[:2000],source_sha,version,now()))

    def blob_ok(self,asset):
        path=self.blob_path(asset['sha256'],asset['ext'])
        try:
            status=path.stat()
            if status.st_size!=asset['bytes']:return False
            key=(str(path),status.st_mtime_ns,status.st_size)
            if key not in self._validated_blobs:self._validated_blobs[key]=hashlib.sha256(path.read_bytes()).hexdigest()==asset['sha256']
            return self._validated_blobs[key]
        except OSError:return False

    def existing_exact(self,study_id,key: AssetKey,sha):
        row=self.one('''select a.* from assets a join observations o on o.id=a.observation_id where o.study_id=? and o.tray_id=? and o.row_no=? and o.column_no=? and o.day=? and o.clock=? and a.kind=? and (a.sha256=? or exists(select 1 from sources s where s.asset_id=a.id and s.source_sha=?))''',
                     (study_id,key.tray,key.row,key.column,key.day,key.clock,key.kind,sha,sha))
        return row if row and self.blob_ok(row) else None

    def register_source(self,asset_id,origin,path,source_sha=None,version=None):
        with self.connect() as c:self.source(c,asset_id,origin,path,source_sha,version)

    def capture_metadata(self,study_id,records):
        self.study(study_id)
        with self.lock,self.connect() as c:
            changed=False
            for (tray,day,clock),metadata in records.items():
                previous=c.execute('select value from capture_metadata where study_id=? and tray_id=? and day=? and clock=?',(study_id,tray,day,clock)).fetchone()
                old=json.loads(previous['value']) if previous else {}
                if old.get('capture_date') and metadata.get('capture_date') and old['capture_date']!=metadata['capture_date']:
                    raise ValueError('The same tray/day/time has a different capture date. Import it into the correct experiment instead of merging biological runs.')
                merged={**old,**metadata}
                if merged==old:continue
                c.execute('insert into capture_metadata values(?,?,?,?,?) on conflict(study_id,tray_id,day,clock) do update set value=excluded.value',(study_id,tray,day,clock,dump(merged)))
                for row in c.execute('select id,metadata from observations where study_id=? and tray_id=? and day=? and clock=?',(study_id,tray,day,clock)).fetchall():
                    value={**json.loads(row['metadata']),**merged}
                    c.execute('update observations set metadata=?,capture_date=? where id=?',(dump(value),value.get('capture_date'),row['id']))
                changed=True
            if changed:self.bump(c)

    def ingest(self,study_id,key: AssetKey,payload: bytes,origin='local',source_path='',metadata=None,expected_sha=None,source_version=None):
        self.study(study_id)
        if self.tray_deleted(study_id,key.tray):raise ValueError('This tray was deleted locally. Allow importing it again in Settings first.')
        if metadata:self.capture_metadata(study_id,{(key.tray,key.day,key.clock):metadata})
        cached=self.one('select value from capture_metadata where study_id=? and tray_id=? and day=? and clock=?',(study_id,key.tray,key.day,key.clock))
        metadata=json.loads(cached['value']) if cached else metadata
        info=inspect_image(payload,key.kind);key=key.with_kind(info['kind'])
        if expected_sha and info['sha256']!=expected_sha:raise ValueError('Downloaded image hash does not match the cloud completion record.')
        with self.lock,self.connect() as c:
            tray=c.execute('select * from trays where study_id=? and tray_id=?',(study_id,key.tray)).fetchone()
            if not tray:
                c.execute('insert into trays values(?,?,?,?,?,?,?)',(study_id,key.tray,f'Tray {key.tray}',max(4,key.row),max(6,key.column),None,now()))
            elif key.row>tray['rows'] or key.column>tray['columns']:raise ValueError(f'Position {key.row}x{key.column} exceeds Tray {key.tray}; edit its dimensions first.')
            c.execute('insert or ignore into observations(study_id,tray_id,row_no,column_no,day,clock,axis_seconds) values(?,?,?,?,?,?,?)',
                      (study_id,key.tray,key.row,key.column,key.day,key.clock,key.seconds))
            observation=c.execute('select * from observations where study_id=? and tray_id=? and row_no=? and column_no=? and day=? and clock=?',
                                  (study_id,key.tray,key.row,key.column,key.day,key.clock)).fetchone();obs_id=observation['id']
            old=c.execute('select * from assets where observation_id=? and kind=? and pixel_sha=?',(obs_id,key.kind,info['pixel_sha'])).fetchone()
            if old and self.blob_ok(old):
                self.source(c,old['id'],origin,source_path,info['sha256'],source_version)
                return {'action':'duplicate','observation_id':obs_id,'asset_id':old['id'],'kind':key.kind}
            blob=self.blob_path(info['sha256'],info['ext']);blob.parent.mkdir(exist_ok=True)
            if not blob.exists() or hashlib.sha256(blob.read_bytes()).hexdigest()!=info['sha256']:
                temporary=blob.with_name(blob.name+'.'+uid()+'.part');temporary.write_bytes(payload);temporary.replace(blob)
            if old:
                c.execute('update assets set sha256=?,ext=?,bytes=? where id=?',(info['sha256'],info['ext'],info['bytes'],old['id']))
                asset_id=old['id'];action='repaired'
            else:
                selected=c.execute('select 1 from assets where observation_id=? and kind=? and active=1',(obs_id,key.kind)).fetchone()
                active=0 if selected else 1
                cursor=c.execute('insert into assets(observation_id,kind,sha256,pixel_sha,ext,bytes,width,height,active,created) values(?,?,?,?,?,?,?,?,?,?)',
                                 (obs_id,key.kind,info['sha256'],info['pixel_sha'],info['ext'],info['bytes'],info['width'],info['height'],active,now()))
                asset_id=cursor.lastrowid;action='conflict' if selected else 'added'
            if metadata:
                previous=json.loads(observation['metadata']);previous.update(metadata)
                capture_date=metadata.get('capture_date') or observation['capture_date']
                c.execute('update observations set metadata=?,capture_date=? where id=?',(dump(previous),capture_date,obs_id))
            if action=='conflict':
                previous=json.loads(c.execute('select metadata from observations where id=?',(obs_id,)).fetchone()['metadata'])
                previous.setdefault('resolved_assets',{}).pop(key.kind,None)
                c.execute('update observations set metadata=? where id=?',(dump(previous),obs_id))
            if key.kind in {'rgb','mask'} and action in {'added','repaired'}:
                c.execute('delete from features where observation_id=?',(obs_id,))
            self.source(c,asset_id,origin,source_path,info['sha256'],source_version);self.bump(c)
            return {'action':action,'observation_id':obs_id,'asset_id':asset_id,'kind':key.kind}

    def asset(self,asset_id):
        asset=self.one('select * from assets where id=?',(int(asset_id),))
        if not asset:raise ValueError('Image not found.')
        return asset

    def choose_variant(self,asset_id):
        asset=self.asset(asset_id)
        with self.lock,self.connect() as c:
            c.execute('update assets set active=0 where observation_id=? and kind=?',(asset['observation_id'],asset['kind']))
            c.execute('update assets set active=1 where id=?',(asset_id,));c.execute('delete from features where observation_id=?',(asset['observation_id'],))
            metadata=json.loads(c.execute('select metadata from observations where id=?',(asset['observation_id'],)).fetchone()['metadata'])
            metadata.setdefault('resolved_assets',{})[asset['kind']]=asset['sha256']
            c.execute('update observations set metadata=? where id=?',(dump(metadata),asset['observation_id']));self.bump(c)
        self.export_labels()

    def observation(self,obs_id,with_features=True):
        row=self.one('select * from observations where id=?',(int(obs_id),))
        if not row:raise ValueError('Observation not found.')
        row['metadata']=json.loads(row['metadata']);row['time']=clock_label(row['clock'])
        row['assets']=self.rows('select * from assets where observation_id=? order by kind,active desc,id',(obs_id,))
        row['selected']={a['kind']:a for a in row['assets'] if a['active']}
        label=self.one('select * from labels where observation_id=?',(obs_id,))
        if label:
            label['needs_review']=label['image_sha']!=row['selected'].get('rgb',{}).get('sha256')
        row['label']=label
        row['conflict']=any(sum(a['kind']==k for a in row['assets'])>1 and row['metadata'].get('resolved_assets',{}).get(k)!=value['sha256'] for k,value in row['selected'].items())
        if with_features and 'rgb' in row['selected']:
            try:row['features']=self.features(obs_id,row)
            except (ValueError,OSError) as exc:row['features']={'valid':False,'flags':[str(exc)]}
        return row

    def features(self,obs_id,observation=None):
        observation=observation or self.observation(obs_id,False)
        selected=observation['selected'];rgb=selected.get('rgb');mask=selected.get('mask')
        if not rgb:raise ValueError('No RGB image is available for this observation.')
        signature=f"{FEATURE_VERSION}:{rgb['sha256']}:{mask['sha256'] if mask else ''}"
        cached=self.one('select * from features where observation_id=?',(obs_id,))
        if cached and cached['signature']==signature:return json.loads(cached['value'])
        value=measure(self.blob_path(rgb['sha256'],rgb['ext']),self.blob_path(mask['sha256'],mask['ext']) if mask else None)
        with self.connect() as c:c.execute('insert into features values(?,?,?) on conflict(observation_id) do update set signature=excluded.signature,value=excluded.value',(obs_id,signature,dump(value)))
        return value

    def save_label(self,obs_id,state,reviewer,note='',expected_sha=None,expected_revision=None,action='manual'):
        if state not in STATES:raise ValueError('Choose Germinated, In progress or Not germinated.')
        observation=self.observation(obs_id,False);rgb=observation['selected'].get('rgb')
        if not rgb:raise ValueError('Import the RGB image before reviewing this observation.')
        if expected_sha and rgb['sha256']!=expected_sha:raise ValueError('The selected image changed; reload it before saving.')
        reviewer=str(reviewer).strip()[:100]
        if not reviewer:raise ValueError('Enter the reviewer name.')
        with self.lock,self.connect() as c:
            previous=c.execute('select * from labels where observation_id=?',(obs_id,)).fetchone()
            if expected_revision is not None and (previous['revision'] if previous else 0)!=int(expected_revision):raise ValueError('Another review changed this label. Reload before saving.')
            revision=(previous['revision'] if previous else 0)+1
            current=dict(observation_id=int(obs_id),state=state,reviewer=reviewer,note=str(note)[:3000],image_sha=rgb['sha256'],updated=now(),revision=revision)
            c.execute('insert into labels values(?,?,?,?,?,?,?) on conflict(observation_id) do update set state=excluded.state,reviewer=excluded.reviewer,note=excluded.note,image_sha=excluded.image_sha,updated=excluded.updated,revision=excluded.revision',tuple(current.values()))
            c.execute('insert into label_history(observation_id,previous,current,action,created) values(?,?,?,?,?)',(obs_id,dump(dict(previous)) if previous else None,dump(current),action,now()));self.bump(c)
        self.export_labels()
        return current

    def undo_label(self,obs_id):
        with self.lock,self.connect() as c:
            history=c.execute('select * from label_history where observation_id=? order by id desc limit 1',(obs_id,)).fetchone()
            if not history:raise ValueError('There is no review to undo.')
            current=c.execute('select * from labels where observation_id=?',(obs_id,)).fetchone()
            previous=json.loads(history['previous']) if history['previous'] else None
            if previous:
                previous['revision']=(current['revision'] if current else 0)+1;previous['updated']=now()
                c.execute('insert into labels values(?,?,?,?,?,?,?) on conflict(observation_id) do update set state=excluded.state,reviewer=excluded.reviewer,note=excluded.note,image_sha=excluded.image_sha,updated=excluded.updated,revision=excluded.revision',
                          tuple(previous[k] for k in ['observation_id','state','reviewer','note','image_sha','updated','revision']))
            else:c.execute('delete from labels where observation_id=?',(obs_id,))
            c.execute('insert into label_history(observation_id,previous,current,action,created) values(?,?,?,?,?)',(obs_id,dump(dict(current)) if current else None,dump(previous) if previous else None,'undo',now()));self.bump(c)
        self.export_labels()

    def annotation_rows(self,study_id=None):
        where='where o.study_id=?' if study_id else ''
        rows=self.rows('''select o.*,l.state,l.reviewer,l.note,l.updated as reviewed_at,l.revision,l.image_sha as annotation_image_sha,a.sha256 as current_image_sha,a.ext,a.id as asset_id,f.value as features_json
            from labels l join observations o on o.id=l.observation_id join assets a on a.observation_id=o.id and a.kind='rgb' and a.active=1 left join features f on f.observation_id=o.id '''+where+' order by o.study_id,cast(o.tray_id as integer),o.row_no,o.column_no,o.axis_seconds',(study_id,) if study_id else ())
        output=[]
        for row in rows:
            feature=json.loads(row['features_json']) if row['features_json'] else {}
            output.append({'experiment_id':row['study_id'],'tray_id':row['tray_id'],'seed_id':f"{row['tray_id']}-R{row['row_no']:02d}-C{row['column_no']:02d}",
                           'row':row['row_no'],'column':row['column_no'],'day':row['day'],'time':clock_label(row['clock']),'capture_date':row['capture_date'] or '',
                           'filename':f"{row['tray_id']}_{row['row_no']}x{row['column_no']}_Day{row['day']}_{row['clock']}{row['ext']}",'state':row['state'],
                           'reviewer':row['reviewer'],'note':row['note'],'reviewed_at_utc':row['reviewed_at'],'label_revision':row['revision'],
                           'annotation_image_sha256':row['annotation_image_sha'],'current_image_sha256':row['current_image_sha'],
                           'needs_review':int(row['annotation_image_sha']!=row['current_image_sha']),'local_rgb_path':str(self.blob_path(row['current_image_sha'],row['ext'])),
                           'area_pixels':feature.get('area_pixels',''),'brightness_percent':feature.get('brightness',''),'saturation_percent':feature.get('saturation','')})
        return output

    def csv_bytes(self,study_id=None,tray_id=None,row=None,column=None):
        rows=self.annotation_rows(study_id)
        if tray_id is not None:rows=[item for item in rows if item['tray_id']==str(tray_id)]
        if row is not None:rows=[item for item in rows if item['row']==int(row)]
        if column is not None:rows=[item for item in rows if item['column']==int(column)]
        headers=list(rows[0]) if rows else ['experiment_id','tray_id','seed_id','row','column','day','time','capture_date','filename','state','reviewer','note','reviewed_at_utc','label_revision','annotation_image_sha256','current_image_sha256','needs_review','local_rgb_path','area_pixels','brightness_percent','saturation_percent']
        text=io.StringIO(newline='');writer=csv.DictWriter(text,fieldnames=headers);writer.writeheader()
        # Protect spreadsheet consumers; CSV still identifies the corresponding image.
        for row in rows:
            row={k:("'"+v if isinstance(v,str) and v[:1] in {'=','+','-','@'} else v) for k,v in row.items()}
            writer.writerow(row)
        return text.getvalue().encode('utf-8-sig')

    def export_labels(self):
        with self.lock:
            path=self.root/'exports/annotations.csv';temporary=path.with_suffix('.csv.part')
            try:
                temporary.write_bytes(self.csv_bytes());temporary.replace(path)
                history=self.rows('select * from label_history order by id')
                temp=self.root/'exports/annotation_history.csv.part'
                with temp.open('w',newline='',encoding='utf-8-sig') as f:
                    writer=csv.DictWriter(f,fieldnames=['id','observation_id','previous','current','action','created']);writer.writeheader();writer.writerows(history)
                temp.replace(self.root/'exports/annotation_history.csv')
                self.set_setting('csv_export_error',None)
            except OSError:
                self.set_setting('csv_export_error','Reviews are saved in the local database, but CSV export could not finish. Close the CSV in Excel and export again.')

    def bootstrap(self):
        studies=self.rows('select * from studies order by created')
        for study in studies:study['protocol']=json.loads(study['protocol'])
        trays = self.rows('select * from trays order by cast(tray_id as integer)')
        dry_times = {row['key']: json.loads(row['value'])
                     for row in self.rows("select key,value from settings where key like 'svm_dry_reference:%'")}
        for tray in trays:
            tray['dry_reference_clock'] = dry_times.get(f"svm_dry_reference:{tray['study_id']}:{tray['tray_id']}")
        return {'studies':studies,'trays':trays,
                'deleted_trays':self.rows('select * from deleted_trays order by deleted_at desc'),'pending_cleanup':bool(self.setting('pending_purge')),
                'workspace':str(self.root),'revision':self.revision(),'csv_export_error':self.setting('csv_export_error')}

    def summary(self,study_id):
        self.study(study_id)
        counts=self.one('''select count(*) as observations,count(distinct tray_id) as trays,count(distinct tray_id||':'||row_no||':'||column_no) as seeds,
            min(day) as first_day,max(day) as last_day from observations o where study_id=? and row_no>0 and exists(select 1 from assets a where a.observation_id=o.id and a.kind='rgb' and a.active=1)''',(study_id,))
        states={s:0 for s in STATES}
        for row in self.rows('''select l.state,count(*) as count from labels l join observations o on o.id=l.observation_id join assets a on a.observation_id=o.id and a.kind='rgb' and a.active=1 where o.study_id=? and l.image_sha=a.sha256 group by l.state''',(study_id,)):states[row['state']]=row['count']
        counts.update(reviewed=sum(states.values()),states=states)
        counts['masks']=self.one("select count(*) as n from assets a join observations o on o.id=a.observation_id where study_id=? and a.kind='mask' and a.active=1",(study_id,))['n']
        counts['conflicts']=self.one('''select count(*) as n from (select a.observation_id,a.kind from assets a join observations o on o.id=a.observation_id where o.study_id=? group by a.observation_id,a.kind having count(*)>1 and coalesce(json_extract(o.metadata,'$.resolved_assets.'||a.kind),'')!=max(case when a.active=1 then a.sha256 else '' end))''',(study_id,))['n']
        counts['logical_bytes']=self.one('select coalesce(sum(a.bytes),0) as n from assets a join observations o on o.id=a.observation_id where o.study_id=?',(study_id,))['n']
        counts['physical_bytes']=self.one('select coalesce(sum(bytes),0) as n from (select sha256,max(bytes) as bytes from assets group by sha256)')['n']
        counts['by_day']=self.rows('''select o.day,count(*) as total,sum(case when l.state is not null and l.image_sha=a.sha256 then 1 else 0 end) as reviewed from observations o join assets a on a.observation_id=o.id and a.kind='rgb' and a.active=1 left join labels l on l.observation_id=o.id where o.study_id=? group by o.day order by o.day''',(study_id,))
        return counts

    def seeds(self,study_id,tray_id):
        return self.rows('''select o.row_no as row,o.column_no as column,count(*) as total,sum(case when l.state is not null and l.image_sha=a.sha256 then 1 else 0 end) as reviewed from observations o join assets a on a.observation_id=o.id and a.kind='rgb' and a.active=1 left join labels l on l.observation_id=o.id where o.study_id=? and o.tray_id=? and o.row_no>0 group by o.row_no,o.column_no order by o.row_no,o.column_no''',(study_id,tray_id))

    def timeline(self,study_id,tray_id,row,column):
        values=self.rows('''select o.id,o.day,o.clock,o.axis_seconds,o.capture_date,a.sha256,a.width,a.height,l.state,l.image_sha,l.revision from observations o join assets a on a.observation_id=o.id and a.kind='rgb' and a.active=1 left join labels l on l.observation_id=o.id where o.study_id=? and o.tray_id=? and o.row_no=? and o.column_no=? order by o.axis_seconds''',(study_id,tray_id,int(row),int(column)))
        for value in values:
            value['time']=clock_label(value['clock']);value['needs_review']=bool(value['state'] and value['image_sha']!=value['sha256'])
        return values

    def comparison(self,obs_id):
        current=self.observation(obs_id);sequence=self.timeline(current['study_id'],current['tray_id'],current['row_no'],current['column_no'])
        earlier=[o for o in sequence if o['axis_seconds']<current['axis_seconds']]
        previous=earlier[-1] if earlier else None
        target=current['axis_seconds']-86400
        day_options=[o for o in earlier if o['day']==current['day']-1]
        previous_day=min(day_options,key=lambda o:abs(o['axis_seconds']-target)) if day_options else None
        def describe(value,target):
            if not value:return None
            result=self.observation(value['id']);result['gap_hours']=round((current['axis_seconds']-value['axis_seconds'])/3600,4)
            result['exact_target']=value['axis_seconds']==target
            return result
        full=self.one('select id from observations where study_id=? and tray_id=? and day=? and clock=? and row_no=0',(current['study_id'],current['tray_id'],current['day'],current['clock']))
        return {'current':current,'previous':describe(previous,current['axis_seconds']-3600),'previous_day':describe(previous_day,target),
                'timeline':sequence,'whole_tray':self.observation(full['id'],False) if full else None}
