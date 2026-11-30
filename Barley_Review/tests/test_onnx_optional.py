"""Optional adapter smoke test; graph outputs are test fixtures, not research models."""
import io,json,zipfile
import numpy as np
import pytest
from reviewer.models import import_model,activate,predict
from reviewer.naming import parse_asset
from conftest import png


def test_uploaded_embedded_onnx_inference(store):
    onnx=pytest.importorskip('onnx');pytest.importorskip('onnxruntime')
    helper=onnx.helper;tensor=onnx.TensorProto
    graph=helper.make_graph([
        helper.make_node('Constant',[],['states'],value=helper.make_tensor('s',tensor.FLOAT,[1,3],[.1,.7,.2])),
        helper.make_node('Constant',[],['remaining_hours'],value=helper.make_tensor('h',tensor.FLOAT,[1,3],[2.,4.,7.]))
    ],'Adapter fixture',[helper.make_tensor_value_info('image',tensor.FLOAT,[1,3,32,32])],
       [helper.make_tensor_value_info('states',tensor.FLOAT,[1,3]),helper.make_tensor_value_info('remaining_hours',tensor.FLOAT,[1,3])])
    graph=helper.make_model(graph,opset_imports=[helper.make_opsetid('',18)]);graph.ir_version=9
    manifest={'format':'barley-review-model/1','adapter':'onnx_image_v1','name':'Adapter test only',
              'training_origin':'own_reviewed_data','pretrained_weights':False,
              'classes':['not_germinated','in_progress','germinated'],
              'input':{'width':32,'height':32,'layout':'NCHW','mean':[0,0,0],'std':[1,1,1]},
              'state_output':{'name':'states','type':'probabilities'},'forecast_output':{'name':'remaining_hours'}}
    payload=io.BytesIO()
    with zipfile.ZipFile(payload,'w') as z:z.writestr('model.json',json.dumps(manifest));z.writestr('model.onnx',graph.SerializeToString())
    rgb=store.ingest('study-main',parse_asset('rgb/201_1x2_Day1_071500.png'),png())
    added=import_model(store,payload.getvalue(),own_data_confirmed=True);activate(store,added['model_id'])
    result=predict(store,rgb['observation_id'])
    assert result['state']=='in_progress' and np.isclose(result['confidence'],.7)
    assert result['forecast']['conditional_on_image'] and result['forecast']['median_hours']==4
    assert not result['label_changed'] and store.one('select count(*) as n from labels')['n']==0
