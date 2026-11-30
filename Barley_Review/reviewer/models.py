from __future__ import annotations

import io
import hashlib
import json
from pathlib import Path
import re
import shutil
import zipfile

import numpy as np
from PIL import Image

from .features import FEATURE_NAMES,image_rgb
from .naming import STATES,clock_seconds,clean_relative
from .store import dump,now,uid
from . import svm_adapter
from .training import softmax,forecast_from_survival


def validate_manifest(model):
    if not isinstance(model,dict) or model.get('format')!='barley-review-model/1':raise ValueError('Use a barley-review-model/1 model bundle. See MODEL_CONTRACT.md.')
    if model.get('training_origin')!='own_reviewed_data':raise ValueError('This workspace accepts models declared as trained on your own reviewed data.')
    if model.get('pretrained_weights') is not False:raise ValueError('Declare pretrained_weights: false for this from-scratch workflow.')
    if model.get('adapter') == svm_adapter.ADAPTER:
        return svm_adapter.runtime().validate_manifest(model)
    if sorted(model.get('classes',[]))!=sorted(STATES) or len(model['classes'])!=3:raise ValueError('The model must map exactly the three review states.')
    if model.get('adapter')=='numpy_softmax_v1':
        if model.get('feature_names')!=list(FEATURE_NAMES):raise ValueError('The feature names/order do not match this app.')
        size=len(FEATURE_NAMES)
        for field,shape in [('mean',(size,)),('scale',(size,)),('weights',(size,3)),('bias',(3,))]:
            value=np.asarray(model.get(field),float)
            if value.shape!=shape or not np.isfinite(value).all():raise ValueError('Invalid baseline model array: '+field)
        if (np.asarray(model['scale'])<=0).any():raise ValueError('Model scales must be positive.')
    elif model.get('adapter')=='onnx_image_v1':
        shape=model.get('input',{})
        if not 16<=int(shape.get('width',0))<=1024 or not 16<=int(shape.get('height',0))<=1024:raise ValueError('Declare ONNX input width/height between 16 and 1024.')
        if shape.get('layout') not in {'NCHW','NHWC'}:raise ValueError('ONNX layout must be NCHW or NHWC.')
        for key in ['mean','std']:
            value=np.asarray(shape.get(key,[0,0,0] if key=='mean' else [1,1,1]),float)
            if value.shape!=(3,) or not np.isfinite(value).all() or (key=='std' and (value<=0).any()):raise ValueError('Invalid ONNX channel '+key)
        if model.get('state_output',{}).get('type') not in {'logits','probabilities'}:raise ValueError('Declare state_output.type as logits or probabilities.')
    else:raise ValueError('Unsupported model adapter. Use the supplied baseline or an ONNX image bundle.')
    return model


def list_models(store):
    result=[]
    for row in store.rows('select * from models order by created desc'):
        model=json.loads(row['manifest'])
        result.append({'id':row['id'],'name':row['name'],'adapter':row['adapter'],'active':bool(row['active']),'created':row['created'],
                       'study_id':model.get('study_id'),'metrics':model.get('metrics'),'training':model.get('training'),
                       'timing_model':model.get('timing_model'),'confidence':model.get('confidence',{'calibrated':False}),
                       'uploaded':bool(model.get('uploaded')),'trained':model.get('trained',True),'limitations':model.get('limitations','Uploaded model metadata is supplied by its author.')})
    return result


def activate(store,model_id):
    row=store.one('select * from models where id=?',(model_id,))
    if not row:raise ValueError('Model not found.')
    model=validate_manifest(json.loads(row['manifest']))
    if model['adapter']=='onnx_image_v1':onnx_session(Path(row['path'])/'model.onnx',model)
    if model['adapter'] == svm_adapter.ADAPTER:
        svm_adapter.activate_bundle(row['path'], model)
    with store.connect() as c:
        c.execute('update models set active=0');c.execute('update models set active=1 where id=?',(model_id,))
    return {'active_model':model_id,'name':row['name']}


_onnx_cache={}
def onnx_session(path,model):
    try:import onnxruntime as ort
    except ImportError:raise ValueError('ONNX inference is optional. Install requirements-onnx.txt in this app\'s virtual environment first.') from None
    key=(str(path),path.stat().st_mtime_ns)
    if key not in _onnx_cache:
        options=ort.SessionOptions();options.intra_op_num_threads=2;options.inter_op_num_threads=1
        # Load embedded graph bytes only. External model-data files and Python/pickle
        # loaders are not accepted by this model contract.
        session=ort.InferenceSession(path.read_bytes(),sess_options=options,providers=['CPUExecutionProvider'])
        inputs=session.get_inputs()
        if len(inputs)!=1 or inputs[0].type!='tensor(float)':raise ValueError('ONNX image adapter requires one float32 image input.')
        declared=model['input'];expected=[1,3,declared['height'],declared['width']] if declared['layout']=='NCHW' else [1,declared['height'],declared['width'],3]
        if len(inputs[0].shape)!=4 or any(isinstance(actual,int) and actual!=wanted for actual,wanted in zip(inputs[0].shape,expected)):raise ValueError('ONNX input shape does not match model.json.')
        names={o.name for o in session.get_outputs()}
        if model['state_output'].get('name') not in names:raise ValueError('The declared state output is not in the ONNX graph.')
        if model.get('forecast_output') and model['forecast_output'].get('name') not in names:raise ValueError('The declared forecast output is not in the ONNX graph.')
        _onnx_cache.clear();_onnx_cache[key]=session
    return _onnx_cache[key]


def import_model(store,payload,name='',own_data_confirmed=False,study_id=None):
    if own_data_confirmed is not True:raise ValueError('Confirm that this model was trained from your own reviewed data without pretrained weights.')
    if len(payload)>120*1024*1024:raise ValueError('The model bundle exceeds 120 MB.')
    graph, weights = None, None
    if zipfile.is_zipfile(io.BytesIO(payload)):
        with zipfile.ZipFile(io.BytesIO(payload)) as archive:
            members={}
            for info in archive.infolist():
                if info.is_dir():continue
                relative=clean_relative(info.filename)
                if relative not in {'model.json', 'model.onnx', svm_adapter.WEIGHTS_FILE, 'README.md', 'README.txt'}:
                    raise ValueError('The model ZIP contains an unsupported file.')
                if info.file_size > 256 * 1024 * 1024 or relative in members:
                    raise ValueError('The model ZIP contains oversized or duplicate entries.')
                if info.flag_bits & 1:
                    raise ValueError('Use an unencrypted model ZIP.')
                members[relative] = info
            if 'model.json' not in members or members['model.json'].file_size > 5 * 1024 * 1024:
                raise ValueError('The model bundle needs one model.json under 5 MB.')
            try:
                model = json.loads(archive.read(members['model.json']))
                if 'model.onnx' in members:
                    graph = archive.read(members['model.onnx'])
                if svm_adapter.WEIGHTS_FILE in members:
                    entry = members[svm_adapter.WEIGHTS_FILE]
                    if entry.file_size > 24 * 1024 * 1024:
                        raise ValueError('The expanded SVM weights exceed 24 MB.')
                    weights = archive.read(entry)
            except (UnicodeError, zipfile.BadZipFile, RuntimeError) as error:
                raise ValueError('The model ZIP could not be read.') from error
    else:
        if len(payload)>5*1024*1024:raise ValueError('Use a ZIP bundle for an image model.')
        try:model=json.loads(payload)
        except (ValueError,UnicodeError):raise ValueError('Use a supported JSON or ZIP model bundle. Python pickle/checkpoint files are not loaded.') from None
    validate_manifest(model)
    if model['adapter'] == svm_adapter.ADAPTER:
        if graph is not None:
            raise ValueError('The RBF SVM bundle uses numerical SVM weights.')
        svm_adapter.runtime().read_weights(weights, model)
    elif weights is not None:
        raise ValueError('Choose the RBF SVM adapter for these SVM weights.')
    identifier=uid();folder=store.root/'models'/identifier;folder.mkdir()
    try:
        if weights is not None:
            (folder / svm_adapter.WEIGHTS_FILE).write_bytes(weights)
        if model['adapter']=='onnx_image_v1':
            if not graph:raise ValueError('Include an embedded model.onnx in the ZIP.')
            (folder/'model.onnx').write_bytes(graph);session=onnx_session(folder/'model.onnx',model)
            shape=model['input'];dims=(1,3,shape['height'],shape['width']) if shape['layout']=='NCHW' else (1,shape['height'],shape['width'],3)
            result=session.run([model['state_output']['name']],{session.get_inputs()[0].name:np.zeros(dims,np.float32)})[0]
            if np.asarray(result).shape not in {(1,3),(3,)} or not np.isfinite(result).all():raise ValueError('ONNX state output must contain three finite scores.')
        model['name']=str(name).strip()[:100] or str(model.get('name','Own trained model'))[:100]
        if study_id:
            store.study(study_id);model['study_id']=study_id
        model['uploaded']=True;model['uploaded_at']=now()
        (folder/'model.json').write_text(dump(model),encoding='utf-8')
        with store.connect() as c:c.execute('insert into models values(?,?,?,?,?,?,?)',(identifier,model['name'],model['adapter'],dump(model),str(folder),0,now()))
        return {'model_id': identifier, 'name': model['name'], 'requires_activation': model.get('trained', True),
                'metrics': model.get('metrics'), 'trained': model.get('trained', True)}
    except BaseException:
        shutil.rmtree(folder,ignore_errors=True);raise


def predict(store,obs_id):
    row=store.one('select * from models where active=1')
    if not row:raise ValueError('Train or upload a compatible model, then activate it first.')
    model = validate_manifest(json.loads(row['manifest']))
    if model['adapter'] == svm_adapter.ADAPTER:
        with store.lock:
            if not store.one('select id from models where id=? and active=1', (row['id'],)):
                raise ValueError('The active model changed. Retry the prediction.')
            return svm_adapter.predict(store, row, model, obs_id)
    observation = store.observation(obs_id)
    rgb=observation['selected'].get('rgb')
    if not rgb:raise ValueError('No RGB image is available.')
    if observation['conflict']:raise ValueError('Resolve the image conflict before prediction.')
    if not store.blob_ok(rgb):raise ValueError('The local RGB image is missing or corrupt. Re-import or sync it.')
    forecast=None
    if model['adapter']=='numpy_softmax_v1':
        f=observation.get('features',{})
        if not f.get('valid'):raise ValueError('The image features are unreliable; inspect its mask before prediction.')
        x=np.clip((np.array(f['vector'])-model['mean'])/model['scale'],-8,8)
        scores=softmax((x@np.array(model['weights'])+model['bias'])[None,:])[0]
    else:
        session=onnx_session(Path(row['path'])/'model.onnx',model);shape=model['input']
        image=Image.fromarray(image_rgb(store.blob_path(rgb['sha256'],rgb['ext']))).resize((shape['width'],shape['height']),Image.Resampling.BILINEAR)
        x=np.asarray(image,np.float32)/255
        x=(x-np.array(shape.get('mean',[0,0,0]),np.float32))/np.array(shape.get('std',[1,1,1]),np.float32)
        if shape['layout']=='NCHW':x=np.moveaxis(x,-1,0)
        outputs=[model['state_output']['name']]
        if model.get('forecast_output'):outputs.append(model['forecast_output']['name'])
        result=session.run(outputs,{session.get_inputs()[0].name:x[None].astype(np.float32)})
        scores=np.asarray(result[0],float).reshape(-1)
        if scores.shape!=(3,) or not np.isfinite(scores).all():raise ValueError('The model returned invalid class scores.')
        if model['state_output']['type']=='logits':scores=softmax(scores[None])[0]
        elif np.any(scores<0) or np.any(scores>1) or not np.isclose(scores.sum(),1,atol=.02):raise ValueError('The model returned invalid probabilities.')
        else:scores=scores/scores.sum()
        if len(result)>1:
            values=np.asarray(result[1],float).reshape(-1)
            if values.shape!=(3,) or not np.isfinite(values).all() or np.any(values<0) or np.any(np.diff(values)<0):raise ValueError('The forecast must return ordered non-negative 25/50/75% remaining-hour quantiles.')
            forecast={'available':True,'lower_hours':float(values[0]),'median_hours':float(values[1]),'upper_hours':float(values[2]),'method':'Uploaded image model','conditional_on_image':True,
                      'note':'Timing quantiles supplied by the uploaded model; inspect its external validation before use.'}
    if forecast is None:
        tray=store.one('select * from trays where study_id=? and tray_id=?',(observation['study_id'],observation['tray_id']))
        elapsed=(observation['axis_seconds']-clock_seconds(tray['start_clock']))/3600 if tray and tray['start_clock'] else None
        forecast=forecast_from_survival(model.get('timing_model'),elapsed)
    if observation.get('label') and observation['label']['state']=='germinated' and not observation['label'].get('needs_review'):
        forecast={'available':False,'already_confirmed':True,'reason':'The reviewer has already confirmed germination at this observation.'}
    probabilities={state:float(scores[i]) for i,state in enumerate(model['classes'])}
    chosen=max(probabilities,key=probabilities.get)
    sample_role='training' if rgb['pixel_sha'] in model.get('training',{}).get('train_pixel_hashes',[]) else 'holdout' if rgb['pixel_sha'] in model.get('training',{}).get('validation_pixel_hashes',[]) else 'not listed in this model\'s split'
    result={'state':chosen,'scores':probabilities,'confidence':probabilities[chosen],'confidence_calibrated':bool(model.get('confidence',{}).get('calibrated',False)),
            'model_id':row['id'],'model_name':row['name'],'adapter':model['adapter'],'forecast':forecast,'created':now(),
            'label_changed':False,'same_collection_model':model.get('study_id')==observation['study_id'],'sample_role':sample_role,
            'note':'Model suggestion only. Reviewer labels are changed only when you explicitly save a review.'}
    mask_sha=observation['selected'].get('mask',{}).get('sha256') if model['adapter']=='numpy_softmax_v1' else None
    signature=hashlib.sha256((rgb['sha256']+':'+(mask_sha or '')).encode()).hexdigest()
    result['input_sha256']=rgb['sha256'];result['mask_sha256']=mask_sha
    with store.connect() as c:c.execute('insert into predictions(observation_id,model_id,input_sha,value,created) values(?,?,?,?,?) on conflict(observation_id,model_id,input_sha) do update set value=excluded.value,created=excluded.created',
                                       (obs_id,row['id'],signature,dump(result),now()))
    return result


def export_bundle(store,model_id):
    row=store.one('select * from models where id=?',(model_id,))
    if not row:raise ValueError('Model not found.')
    path=store.root/'exports'/('model-'+model_id+'.zip')
    with zipfile.ZipFile(path,'w',zipfile.ZIP_DEFLATED) as archive:
        for name in ('model.json', 'model.onnx', svm_adapter.WEIGHTS_FILE):
            file=Path(row['path'])/name
            if file.is_file():archive.write(file,name)
    return path
