import io
from pathlib import Path
import sys
import pytest
from PIL import Image,ImageDraw
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from reviewer.store import Store
from reviewer.naming import parse_asset

def png(seed=0,hour=0,mask=False,compress=6):
    image=Image.new('L' if mask else 'RGB',(70,64),0 if mask else (0,0,0))
    ImageDraw.Draw(image).ellipse((15,24-hour,45+hour*2,42+hour),fill=255 if mask else (150+seed*3,110+hour*14,45+seed))
    result=io.BytesIO();image.save(result,format='PNG',compress_level=compress);return result.getvalue()

@pytest.fixture
def store(tmp_path):
    return Store(tmp_path/'workspace')

@pytest.fixture
def labelled_store(store):
    store.add_tray('study-main','201',rows=4,columns=6,start_clock='00.00')
    protocol=store.study('study-main')['protocol']
    protocol.update(criterion='Regression-test protocol: visible radicle reaches the agreed threshold.',confirmed=True)
    store.save_protocol('study-main',protocol)
    for seed in range(12):
        row,column=seed//6+1,seed%6+1
        for hour in range(6):
            filename=f'201_{row}x{column}_Day1_{hour:02d}0000.png'
            rgb=store.ingest('study-main',parse_asset('rgb/'+filename),png(seed,hour))
            store.ingest('study-main',parse_asset('masks/'+filename),png(seed,hour,True))
            state='not_germinated' if hour<2 else 'in_progress' if hour<4 else 'germinated'
            store.save_label(rgb['observation_id'],state,'Test reviewer','Generated regression fixture; not research data.')
    return store
