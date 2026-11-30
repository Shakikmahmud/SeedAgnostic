from __future__ import annotations

import io
import json
from pathlib import Path
import stat
import zipfile

from .naming import clean_relative,parse_asset


IMAGE_SUFFIXES={'.png','.jpg','.jpeg','.webp'}
MAX_FILES=200_000
MAX_TOTAL=12*1024**3


def metadata_from_document(payload: bytes) -> dict:
    if len(payload)>8*1024*1024:return {}
    try:
        value=json.loads(payload)
        manifest=value.get('manifest',value)
        if not isinstance(manifest,dict):return {}
        tray=str(manifest.get('tray_id',''));day=int(manifest.get('day',0));clock=str(manifest.get('filename_time',''))
        if not tray or day<1 or len(clock)!=6:return {}
        fields={k:manifest[k] for k in ['capture_date','capture_time_zone','capture_datetime_local','captured_at_utc','original_size','rectified_size','reported_seed_spacing_cm','layout'] if k in manifest}
        return {(tray,day,clock):fields}
    except (ValueError,TypeError,AttributeError):return {}


def import_entries(store,study_id,entries,origin='local',progress=None):
    """Entries are (relative name, callable returning bounded bytes); never extracted."""
    metadata={};report={'added':0,'duplicate':0,'conflict':0,'repaired':0,'skipped':0,'errors':0,'issues':[],'images':0}
    for name,reader in entries:
        if Path(name).suffix.lower()=='.json' and (Path(name).name=='manifest.json' or '/_complete/' in '/'+name):
            try:metadata.update(metadata_from_document(reader()))
            except Exception:pass
    image_entries=[(n,r) for n,r in entries if Path(n).suffix.lower() in IMAGE_SUFFIXES]
    metadata={key:value for key,value in metadata.items() if not store.tray_deleted(study_id,key[0])}
    if metadata:store.capture_metadata(study_id,metadata)
    if len(image_entries)>MAX_FILES:raise ValueError('This import contains too many images. Split it by tray or day.')
    for index,(name,reader) in enumerate(image_entries):
        try:
            key=parse_asset(name)
            if not key:
                report['skipped']+=1
                if len(report['issues'])<25:report['issues'].append(f'{name}: filename or image-type folder was not recognised. Use Tray_RowxCol_DayN_HHMMSS.png inside rgb/ or masks/.')
                continue
            if store.tray_deleted(study_id,key.tray):
                report['skipped']+=1
                continue
            outcome=store.ingest(study_id,key,reader(),origin,name,metadata.get((key.tray,key.day,key.clock)))
            report[outcome['action']]+=1;report['images']+=1
        except Exception as exc:
            report['errors']+=1
            if len(report['issues'])<25:report['issues'].append(f'{name}: {exc}')
        finally:
            if progress and (index%20==0 or index+1==len(image_entries)):progress((index+1)/max(1,len(image_entries)),f'Importing {index+1:,} / {len(image_entries):,} images')
    store.export_labels()
    return report


def import_zip(store,study_id,path,progress=None):
    with zipfile.ZipFile(path) as archive:
        entries=[];total=0
        for info in archive.infolist():
            if info.is_dir():continue
            name=clean_relative(info.filename)
            mode=info.external_attr>>16
            if stat.S_ISLNK(mode):raise ValueError('Symbolic links are not accepted inside a dataset ZIP.')
            suffix=Path(name).suffix.lower()
            if suffix not in IMAGE_SUFFIXES|{'.json'}:continue
            if info.file_size>64*1024*1024:raise ValueError('A ZIP entry exceeds 64 MB. Split or reduce the source file.')
            if info.file_size>1024*1024 and info.file_size/max(1,info.compress_size)>1000:raise ValueError('The ZIP contains an excessive compression ratio.')
            total+=info.file_size
            if total>MAX_TOTAL:raise ValueError('Expanded import exceeds 12 GB. Import one tray or day at a time.')
            entries.append((name,lambda item=info:archive.read(item)))
        return import_entries(store,study_id,entries,'local ZIP',progress)


def import_folder(store,study_id,path,progress=None):
    import os
    root=Path(path).expanduser().resolve()
    if not root.is_dir():raise ValueError('The selected dataset folder does not exist on this computer.')
    if root==store.root or store.root.is_relative_to(root):raise ValueError('Choose a source dataset folder, not the app workspace or a parent of it.')
    entries=[];total=0
    for parent,folders,files in os.walk(root,followlinks=False):
        folders[:]=[n for n in folders if n not in {'.git','.venv','node_modules','__pycache__'} and not (Path(parent)/n).is_symlink()]
        for name in files:
            file=Path(parent)/name
            if file.is_symlink() or file.suffix.lower() not in IMAGE_SUFFIXES|{'.json'}:continue
            if file.stat().st_size>64*1024*1024:continue
            total+=file.stat().st_size
            if total>MAX_TOTAL or len(entries)>MAX_FILES:raise ValueError('Import one tray or day at a time; this folder is too large.')
            entries.append((file.relative_to(root).as_posix(),file.read_bytes))
    return import_entries(store,study_id,entries,'local folder',progress)
