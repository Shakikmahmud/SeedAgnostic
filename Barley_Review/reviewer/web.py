from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import hmac
import io
import json
import logging
from pathlib import Path
import re
import secrets
import shutil
import threading
from urllib.parse import urlparse
import zipfile

from flask import Flask,abort,jsonify,render_template,request,send_file,session,g
from PIL import Image,ImageOps
from werkzeug.exceptions import HTTPException

from . import __version__
from . import cloud,importing,models,training,measurements,purging
from .naming import clean_relative,clock_label,STATES,STATE_NAMES
from .store import Store,dump,now,uid


ROOT=Path(__file__).resolve().parent.parent


class Jobs:
    def __init__(self,store):
        self.store=store;self.pool=ThreadPoolExecutor(max_workers=1,thread_name_prefix='barley-review')
        self.lock=threading.Lock();self.active=None;self.cancelled=set()

    def submit(self,kind,fn):
        with self.lock:
            if self.active:raise ValueError('Wait for the current import, sync or model job to finish.')
            identifier=uid();self.active=identifier
            with self.store.connect() as c:c.execute('insert into jobs values(?,?,?,?,?,?,?,?)',(identifier,kind,'queued',0,'Queued',None,now(),now()))
        def run():
            def progress(value,message):
                if identifier in self.cancelled:raise InterruptedError('Job cancelled. Completed imports/reviews remain saved locally.')
                with self.store.connect() as c:c.execute('update jobs set status=?,progress=?,message=?,updated=? where id=?',('running',max(0,min(1,float(value))),str(message)[:500],now(),identifier))
            try:
                progress(0,'Starting');result=fn(progress)
                with self.store.connect() as c:c.execute('update jobs set status=?,progress=1,message=?,result=?,updated=? where id=?',('done','Finished',dump(result),now(),identifier))
            except BaseException as exc:
                status='cancelled' if isinstance(exc,InterruptedError) else 'error'
                message=str(exc)[:1200] if isinstance(exc,(ValueError,OSError,InterruptedError)) else 'The operation failed. See the local application log.'
                logging.getLogger('barley-review').error('%s job failed: %s',kind,type(exc).__name__)
                with self.store.connect() as c:c.execute('update jobs set status=?,message=?,updated=? where id=?',(status,message,now(),identifier))
            finally:
                with self.lock:self.active=None;self.cancelled.discard(identifier)
        self.pool.submit(run)
        return identifier


def create_app(root,testing=False):
    store=root if isinstance(root,Store) else Store(root)
    app=Flask(__name__,template_folder=str(ROOT/'templates'),static_folder=str(ROOT/'static'))
    secret=store.setting('session_secret')
    if not secret:secret=secrets.token_urlsafe(40);store.set_setting('session_secret',secret)
    app.config.update(SECRET_KEY=secret,MAX_CONTENT_LENGTH=2*1024**3,SESSION_COOKIE_HTTPONLY=True,SESSION_COOKIE_SAMESITE='Strict',TESTING=testing)
    jobs=Jobs(store);app.extensions.update(store=store,jobs=jobs)

    @app.before_request
    def protect():
        hostname=request.host.split(':')[0].lower()
        if hostname not in {'127.0.0.1','localhost'}:abort(403,description='This app accepts local-computer connections only.')
        if request.endpoint in {'index','static','health'}:return
        if not session.get('csrf'):abort(403,description='Open the local app page first, then retry.')
        origin=request.headers.get('Origin')
        if origin and urlparse(origin).netloc!=request.host:abort(403,description='Use the local app page for this request.')
        if request.method in {'POST','PUT','PATCH','DELETE'}:
            token=request.headers.get('X-CSRF-Token','')
            if not token or not hmac.compare_digest(token,session['csrf']):abort(403,description='Refresh the local app page and try again.')
        # Serialize foreground operations with permanent cleanup so another tab
        # cannot re-save a prediction or label after its tray is removed.
        store.lock.acquire();g.local_store_locked=True

    @app.teardown_request
    def unlock_store(error=None):
        if getattr(g,'local_store_locked',False):
            g.local_store_locked=False;store.lock.release()

    @app.after_request
    def headers(response):
        response.headers['X-Content-Type-Options']='nosniff'
        response.headers['Referrer-Policy']='same-origin'
        response.headers['X-Frame-Options']='DENY'
        response.headers['Content-Security-Policy']="default-src 'self'; img-src 'self' blob: data:; style-src 'self' 'unsafe-inline'; script-src 'self'; connect-src 'self'; object-src 'none'; frame-ancestors 'none'"
        if request.path=='/' or request.path.startswith(('/api/','/media/')):response.headers['Cache-Control']='no-store'
        return response

    @app.get('/')
    def index():
        session.setdefault('csrf',secrets.token_urlsafe(32))
        return render_template('index.html',csrf=session['csrf'],version=__version__)

    @app.get('/api/health')
    def health():return jsonify(app='barley-review',version=__version__,status='ok',busy=bool(jobs.active))

    @app.get('/api/bootstrap')
    def bootstrap():
        return jsonify(**store.bootstrap(),cloud=cloud.public_config(store),version=__version__,states=STATE_NAMES,models=models.list_models(store),active_job=jobs.active,metrics=measurements.METRICS)

    @app.post('/api/studies')
    def add_study():return jsonify(id=store.add_study((request.get_json() or {}).get('name','')))

    @app.put('/api/studies/<study_id>/protocol')
    def protocol(study_id):return jsonify(store.save_protocol(study_id,request.get_json() or {}))

    @app.post('/api/trays')
    def add_tray():
        p=request.get_json() or {}
        return jsonify(tray_id=store.add_tray(p['study_id'],p.get('tray_id',''),p.get('name',''),p.get('rows',4),p.get('columns',6),p.get('start_clock'),p.get('dry_reference_clock')))

    @app.get('/api/trays/delete-preview')
    def tray_delete_preview():
        return jsonify(purging.preview(store,request.args.get('study_id','study-main'),request.args.get('tray_id','')))

    @app.post('/api/trays/delete')
    def tray_delete():
        p=request.get_json() or {}
        with jobs.lock:
            if jobs.active:raise ValueError('Finish or cancel the running job before deleting a tray.')
            return jsonify(purging.delete_tray(store,p.get('study_id','study-main'),p.get('tray_id',''),p.get('confirmation',''),p.get('revision')))

    @app.post('/api/trays/allow-import')
    def tray_allow_import():
        p=request.get_json() or {};store.study(p.get('study_id','study-main'))
        store.allow_reimport(p.get('study_id','study-main'),p.get('tray_id',''));return jsonify(allowed=True)

    @app.post('/api/cleanup/finish')
    def finish_local_cleanup():
        with jobs.lock:
            if jobs.active:raise ValueError('Wait for the running job before finishing local cleanup.')
            return jsonify(purging.finish_cleanup(store))

    @app.get('/api/trays/report')
    def tray_completion_report():
        return jsonify(measurements.tray_report(store,request.args.get('study_id','study-main'),request.args.get('tray_id','')))

    @app.get('/api/summary')
    def summary():return jsonify(store.summary(request.args.get('study_id','study-main')))

    @app.get('/api/seeds')
    def seeds():return jsonify(store.seeds(request.args.get('study_id','study-main'),request.args.get('tray_id','')))

    @app.get('/api/timeline')
    def timeline():return jsonify(store.timeline(request.args.get('study_id','study-main'),request.args.get('tray_id',''),int(request.args.get('row',1)),int(request.args.get('column',1))))

    @app.get('/api/review/<int:obs_id>')
    def review(obs_id):
        result=store.comparison(obs_id)
        result['comparison_metrics']=measurements.compare(result['current'],result['previous'],result['previous_day'])
        return jsonify(result)

    @app.get('/api/trends')
    def trends():
        sequence=store.timeline(request.args.get('study_id','study-main'),request.args.get('tray_id',''),int(request.args.get('row',1)),int(request.args.get('column',1)))
        points=[]
        for observation in sequence:
            try:
                feature=store.features(observation['id'])
                if feature.get('valid'):points.append({**observation,**measurements.values(feature)})
            except (OSError,ValueError):pass
        return jsonify(points=points,note='Area is measured in native mask pixels. Camera scale and segmentation changes can alter apparent size and colour.')

    @app.get('/api/observations')
    def observations():
        study_id=request.args.get('study_id','study-main');clauses=['o.study_id=?','o.row_no>0'];params=[study_id]
        if request.args.get('tray_id'):clauses.append('o.tray_id=?');params.append(request.args['tray_id'])
        if request.args.get('day'):clauses.append('o.day=?');params.append(int(request.args['day']))
        state=request.args.get('state','')
        if state=='unreviewed':clauses.append('(l.state is null or l.image_sha!=a.sha256)')
        elif state in STATES:clauses.append('l.state=? and l.image_sha=a.sha256');params.append(state)
        limit=min(200,max(1,int(request.args.get('limit',60))));offset=max(0,int(request.args.get('offset',0)))
        select=''' from observations o join assets a on a.observation_id=o.id and a.kind='rgb' and a.active=1 left join labels l on l.observation_id=o.id where '''+' and '.join(clauses)
        total=store.one('select count(*) as n'+select,params)['n']
        rows=store.rows('select o.*,a.id as asset_id,l.state,l.reviewer,l.updated as reviewed_at,case when l.image_sha!=a.sha256 then 1 else 0 end as needs_review'+select+' order by cast(o.tray_id as integer),o.row_no,o.column_no,o.axis_seconds limit ? offset ?',params+[limit,offset])
        for row in rows:row['time']=clock_label(row['clock']);row.pop('metadata',None)
        return jsonify(rows=rows,total=total,offset=offset,limit=limit)

    @app.get('/api/conflicts')
    def conflicts():
        study_id=request.args.get('study_id','study-main')
        ids=store.rows('''select distinct a.observation_id from assets a join observations o on o.id=a.observation_id where o.study_id=? group by a.observation_id,a.kind having count(*)>1''',(study_id,))
        result=[]
        for item in ids:
            observation=store.observation(item['observation_id'],False)
            if observation['conflict']:result.append(observation)
            if len(result)>=100:break
        return jsonify(result)

    @app.post('/api/assets/<int:asset_id>/select')
    def choose(asset_id):store.choose_variant(asset_id);return jsonify(saved=True)

    @app.post('/api/review/<int:obs_id>/label')
    def label(obs_id):
        p=request.get_json() or {}
        result=store.save_label(obs_id,p.get('state'),p.get('reviewer',''),p.get('note',''),p.get('image_sha'),p.get('revision'),p.get('source','manual'))
        return jsonify(label=result,csv_export_error=store.setting('csv_export_error'))

    @app.post('/api/review/<int:obs_id>/undo')
    def undo(obs_id):store.undo_label(obs_id);return jsonify(saved=True)

    @app.get('/api/annotations.csv')
    def annotations():
        store.export_labels()
        return send_file(io.BytesIO(store.csv_bytes(request.args.get('study_id'),request.args.get('tray_id'),request.args.get('row'),request.args.get('column'))),mimetype='text/csv',as_attachment=True,download_name='barley_annotations.csv')

    @app.get('/api/history.csv')
    def history():
        store.export_labels();return send_file(store.root/'exports/annotation_history.csv',as_attachment=True,download_name='barley_annotation_history.csv')

    @app.get('/media/<int:asset_id>')
    def media(asset_id):
        asset=store.asset(asset_id);path=store.blob_path(asset['sha256'],asset['ext'])
        if not path.is_file():abort(404,description='The local image is missing. Re-import or sync it.')
        size=request.args.get('size','')
        if size:
            size=min(1000,max(80,int(size)));cache=store.root/'thumbnails'/f"{asset['sha256']}-{size}.png"
            if not cache.is_file():
                with Image.open(path) as source:
                    image=ImageOps.exif_transpose(source)
                    image.thumbnail((size,size),Image.Resampling.NEAREST if asset['kind']=='mask' else Image.Resampling.LANCZOS)
                    data=io.BytesIO();image.save(data,format='PNG')
                    temporary=cache.with_suffix('.'+uid()+'.part');temporary.write_bytes(data.getvalue());temporary.replace(cache)
            return send_file(cache,mimetype='image/png',max_age=3600)
        observation=store.one('select * from observations where id=?',(asset['observation_id'],))
        seed=f"_{observation['row_no']}x{observation['column_no']}" if observation['row_no'] else ''
        extra='_'+asset['kind'] if asset['kind'] in {'overlay','contact_sheet'} else ''
        filename=f"{observation['tray_id']}{seed}_Day{observation['day']}_{observation['clock']}{extra}{asset['ext']}"
        return send_file(path,max_age=3600,download_name=filename)

    @app.post('/api/import/zip')
    def upload_zip():
        study_id=request.form.get('study_id','study-main');store.study(study_id)
        file=request.files.get('file')
        if not file:raise ValueError('Choose a dataset ZIP first.')
        path=store.root/'imports'/('upload-'+uid()+'.zip');file.save(path)
        def task(progress):
            try:return importing.import_zip(store,study_id,path,progress)
            finally:path.unlink(missing_ok=True)
        try:identifier=jobs.submit('import',task)
        except BaseException:path.unlink(missing_ok=True);raise
        return jsonify(job_id=identifier),202

    @app.post('/api/import/folder')
    def folder_import():
        p=request.get_json() or {};store.study(p.get('study_id','study-main'))
        return jsonify(job_id=jobs.submit('import',lambda progress:importing.import_folder(store,p.get('study_id','study-main'),p.get('path',''),progress))),202

    @app.post('/api/import/files')
    def browser_folder():
        study_id=request.form.get('study_id','study-main');store.study(study_id)
        files=request.files.getlist('files');names=json.loads(request.form.get('paths','[]'))
        if len(files)!=len(names) or len(files)>100:raise ValueError('Import up to 100 browser-selected files per batch.')
        entries=[]
        for file,name in zip(files,names):
            relative=clean_relative(name);payload=file.read(64*1024*1024+1)
            if len(payload)>64*1024*1024:raise ValueError('An image exceeds 64 MB.')
            entries.append((relative,lambda data=payload:data))
        return jsonify(importing.import_entries(store,study_id,entries,'browser folder'))

    @app.post('/api/import/example')
    def example():
        with store.connect() as c:c.execute("insert or ignore into studies values('study-example','Example tray — demonstration labels',?,?)",(dump(store.study('study-main')['protocol']|{'confirmed':False}),now()))
        return jsonify(job_id=jobs.submit('example',lambda progress:importing.import_folder(store,'study-example',ROOT/'examples',progress))),202

    @app.put('/api/cloud')
    def cloud_settings():
        if jobs.active:raise ValueError('Wait for the current job before changing the cloud connection.')
        return jsonify(cloud.save_config(store,request.get_json() or {}))

    @app.post('/api/cloud/check')
    def cloud_check():
        reader=cloud.reader_for(store)
        try:return jsonify(prefixes=cloud.root_prefixes(reader),connected=True)
        finally:reader.close()

    @app.post('/api/cloud/preview')
    def cloud_preview():
        p=request.get_json() or {};study_id=p.get('study_id','study-main');prefix=p.get('prefix') or cloud.public_config(store).get('prefix')
        if not prefix:raise ValueError('Choose the cloud experiment prefix first.')
        def task(progress):
            reader=cloud.reader_for(store)
            try:return cloud.preview_sync(store,study_id,reader,prefix,bool(p.get('include_context')),progress)
            finally:reader.close()
        return jsonify(job_id=jobs.submit('cloud_preview',task)),202

    @app.post('/api/cloud/sync')
    def cloud_sync():
        p=request.get_json() or {}
        def task(progress):
            reader=cloud.reader_for(store)
            try:return cloud.perform_sync(store,p.get('plan_id',''),reader,progress)
            finally:reader.close()
        return jsonify(job_id=jobs.submit('sync',task)),202

    @app.get('/api/jobs')
    def job_list():return jsonify(store.rows('select id,kind,status,progress,message,created,updated from jobs order by created desc limit 20'))

    @app.get('/api/jobs/<job_id>')
    def job(job_id):
        row=store.one('select * from jobs where id=?',(job_id,))
        if not row:abort(404)
        row['result']=json.loads(row['result']) if row['result'] else None
        return jsonify(row)

    @app.post('/api/jobs/<job_id>/cancel')
    def cancel(job_id):
        if job_id!=jobs.active:raise ValueError('That job is no longer active.')
        jobs.cancelled.add(job_id);return jsonify(requested=True)

    @app.post('/api/dataset/prepare')
    def prepare():
        p=request.get_json() or {}
        return jsonify(job_id=jobs.submit('prepare_dataset',lambda progress:training.prepare_plan(store,p.get('study_id','study-main'),progress))),202

    @app.get('/api/dataset/plans/<plan_id>')
    def plan_detail(plan_id):return jsonify(training.plan_public(training.load_plan(store,plan_id)))

    @app.get('/api/dataset/plans/<plan_id>/download')
    def dataset_download(plan_id):
        plan=training.load_plan(store,plan_id)
        if store.revision()!=plan['revision']:raise ValueError('The dataset changed. Prepare a fresh export.')
        folder=training.materialize_dataset(store,plan);path=store.root/'exports'/('training-'+plan_id+'.zip')
        with zipfile.ZipFile(path,'w',zipfile.ZIP_DEFLATED) as archive:
            for file in folder.rglob('*'):
                if file.is_file():archive.write(file,file.relative_to(folder).as_posix())
        return send_file(path,as_attachment=True,download_name='barley_training_'+plan_id+'.zip')

    @app.post('/api/models/train')
    def train():
        p=request.get_json() or {}
        if p.get('approved') is not True:raise ValueError('Approve the prepared dataset before training.')
        # Fail immediately if the approval references an outdated snapshot.
        plan=training.load_plan(store,p.get('plan_id',''))
        if store.revision()!=plan['revision']:raise ValueError('The dataset changed. Prepare and approve a fresh request.')
        return jsonify(job_id=jobs.submit('train',lambda progress:training.train_baseline(store,p['plan_id'],True,progress))),202

    @app.get('/api/models')
    def model_list():return jsonify(models.list_models(store))

    @app.post('/api/models/upload')
    def model_upload():
        file=request.files.get('file')
        if not file:raise ValueError('Choose your model JSON or ZIP bundle.')
        payload=file.read(120*1024*1024+1)
        return jsonify(models.import_model(store,payload,request.form.get('name',''),request.form.get('own_data_confirmed')=='true',request.form.get('study_id')))

    @app.post('/api/models/<model_id>/activate')
    def model_activate(model_id):return jsonify(models.activate(store,model_id))

    @app.get('/api/models/<model_id>/download')
    def model_download(model_id):return send_file(models.export_bundle(store,model_id),as_attachment=True,download_name='barley_model_'+model_id+'.zip')

    @app.post('/api/review/<int:obs_id>/predict')
    def prediction(obs_id):return jsonify(models.predict(store,obs_id))

    @app.errorhandler(Exception)
    def error(exc):
        status=exc.code if isinstance(exc,HTTPException) else 400 if isinstance(exc,(ValueError,OSError,KeyError)) else 500
        message=exc.description if isinstance(exc,HTTPException) else str(exc) if status==400 else 'The request failed. Check the local application log.'
        if status==500:app.logger.error('Request failure: %s',type(exc).__name__)
        return jsonify(error=message),status

    return app
