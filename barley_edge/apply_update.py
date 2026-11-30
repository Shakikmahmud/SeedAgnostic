#!/usr/bin/env python3
"""Migrate a legacy Barley Edge installation to the current capture release.

Uses the standard library, preserves the existing environment/credentials/data,
and never connects to or deletes anything from Supabase.
"""
from __future__ import annotations

import argparse
from datetime import datetime,timezone
import hashlib
import json
import os
from pathlib import Path,PurePosixPath
import re
import shutil
import sys
import zipfile


class UpdateError(ValueError):
    pass


def checked_relative(value: str) -> Path:
    path=PurePosixPath(value)
    if path.is_absolute() or not path.parts or any(p in {".",".."} for p in path.parts):
        raise UpdateError("Invalid file path in the release manifest.")
    if path.parts[0] in {".venv",".venv-dev","data","captures","barley-secrets"} or str(path)=="config.json":
        raise UpdateError("The release cannot replace credentials, configuration or observation data.")
    return Path(*path.parts)


def blockers(target: Path,device: str) -> list[str]:
    found=[]
    proc=Path('/proc')
    if not proc.exists(): return found
    for pid in proc.iterdir():
        if not pid.name.isdigit() or int(pid.name)==os.getpid(): continue
        try:
            if pid.stat().st_uid!=os.getuid(): continue
            args=[s.decode(errors='replace') for s in (pid/'cmdline').read_bytes().split(b'\0') if s]
            if not args: continue
            cwd=(pid/'cwd').resolve()
            if any(Path(a).name=='edge.py' for a in args) and 'serve' in args and cwd==target:
                found.append(f'Barley capture console (PID {pid.name})')
            if Path(args[0]).name=='ustreamer' and (device in args or any(a.endswith('='+device) for a in args)
                                                  or '8080' in args or len(args)==1):
                found.append(f'ustreamer webcam preview (PID {pid.name})')
        except (OSError,PermissionError):
            continue
    return found


def atomic_write(path: Path,payload: bytes,mode: int=0o644):
    path.parent.mkdir(parents=True,exist_ok=True)
    temp=path.with_name(path.name+'.upgrade-tmp')
    if temp.is_symlink(): raise UpdateError('An update temporary path is a symbolic link.')
    temp.write_bytes(payload)
    temp.chmod(mode)
    temp.replace(path)


def older_project_archive(path: Path) -> bool:
    if not path.is_file() or path.is_symlink(): return False
    try:
        with zipfile.ZipFile(path) as z:
            entry=z.getinfo('barley_edge/barley/__init__.py')
            if entry.file_size>4096: return False
            text=z.read(entry).decode('utf-8')
            return bool(re.search(r'__version__\s*=\s*[\"\']0\.[1234](?:\.|[\"\'])',text))
    except (OSError,KeyError,ValueError,zipfile.BadZipFile,UnicodeError):
        return False


def apply_update(source: Path,target: Path,*,home: Path | None=None,check_processes: bool=True) -> dict:
    source=Path(source).resolve()
    requested_target=Path(target).expanduser()
    if requested_target.is_symlink(): raise UpdateError('The application directory must not be a symbolic link.')
    target=requested_target.resolve()
    if target.name!='barley_edge' or target==Path.home().resolve() or target==Path('/'):
        raise UpdateError('Install only into a directory named barley_edge, not a home or root directory.')
    if source==target or source.is_relative_to(target):
        raise UpdateError('Extract the update to a separate staging directory first.')
    manifest=json.loads((source/'release_manifest.json').read_text())
    if manifest.get('version')!='0.5.2' or manifest.get('profile')!='compact-4x6-hourly-v1':
        raise UpdateError('The release manifest does not match this updater.')
    files=manifest['files']
    for relative in manifest.get('legacy_files',[]):
        checked_relative(relative)
    total=0
    for relative,digest in files.items():
        rel=checked_relative(relative)
        original=source/rel
        if original.is_symlink() or not original.resolve().is_relative_to(source):
            raise UpdateError('A release file points outside the staging directory.')
        payload=original.read_bytes()
        if hashlib.sha256(payload).hexdigest()!=digest:
            raise UpdateError(f'Release integrity check failed: {relative}')
        destination=target/rel
        if not destination.resolve().is_relative_to(target):
            raise UpdateError('An installation file points outside the application directory.')
        total+=len(payload)
    example=json.loads((source/'config.example.json').read_text())
    if check_processes:
        active=blockers(target,example['camera']['device'])
        if active:
            raise UpdateError('Stop these with Ctrl+C in their terminal before applying the update: '+', '.join(active))
    config_path=target/'config.json'
    if config_path.is_symlink(): raise UpdateError('config.json must be a regular file for this update.')
    old=json.loads(config_path.read_text()) if config_path.exists() else {}
    same_profile=old.get('layout',{}).get('profile')==example['layout']['profile']
    updated=json.loads(json.dumps(example))
    for key in ('supabase','server'):
        if key in old: updated[key]=old[key]
    # Preserve the active RAM buffer, including its login and pending captures.
    old_data=Path(old.get('data_dir','/dev/shm/barley-edge')).expanduser()
    if old_data.is_absolute() and old_data.is_relative_to('/dev/shm'):
        updated['data_dir']=str(old_data)
    if old.get('local_storage',{}).get('mode')=='ram':
        updated['local_storage'].update(old['local_storage'])
    if old.get('camera',{}).get('backend')=='usb':
        updated['camera'].update(old['camera'])
    if same_profile:
        for key in ('experiment_id','layout','segmentation','ocr','naming'):
            if key in old: updated[key]=old[key]
    else:
        updated['experiment_id']='barley-finaltray-'+datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S')
    target.mkdir(parents=True,exist_ok=True)
    if shutil.disk_usage(target).free<total+32*1024*1024:
        raise UpdateError('The update needs at least the release size plus 32 MB of free space.')
    for relative in sorted(files):
        rel=checked_relative(relative)
        atomic_write(target/rel,(source/rel).read_bytes(),0o755 if rel.suffix=='.sh' else 0o644)
    atomic_write(config_path,(json.dumps(updated,indent=2)+'\n').encode(),0o600)
    atomic_write(target/'release_manifest.json',(source/'release_manifest.json').read_bytes())
    removed=[]
    # Delete only obsolete paths listed by the previous distributed packages.
    for relative in manifest.get('legacy_files',[]):
        rel=checked_relative(relative)
        if relative in files: continue
        obsolete=target/rel
        if not obsolete.parent.resolve().is_relative_to(target):
            raise UpdateError('An obsolete-file path points outside the application directory.')
        if obsolete.is_file() or obsolete.is_symlink():
            obsolete.unlink()
            removed.append(relative)
            parent=obsolete.parent
            while parent!=target:
                try: parent.rmdir()
                except OSError: break
                parent=parent.parent
    for relative in ('__pycache__','barley/__pycache__','tests/__pycache__'):
        cache=target/relative
        if cache.is_dir() and not cache.is_symlink():
            for item in cache.iterdir():
                if item.is_file() and item.suffix=='.pyc': item.unlink()
            try: cache.rmdir()
            except OSError: pass
    archive_home=Path(home or Path.home()).resolve()
    archives=[]
    for pattern in ('Barley_Edge_Phase1*.zip','Barley_PiCamera_Update*.zip','Barley_RealTray_Update*.zip'):
        for archive in archive_home.glob(pattern):
            if older_project_archive(archive):
                archive.unlink()
                archives.append(archive.name)
    report=dict(version='0.5.2',profile='compact-4x6-hourly-v1',application=str(target),
                rows=4,columns=6,positions=24,naming_mode='manual_time',rotation_degrees=updated['layout'].get('rotation_degrees',0),files_installed=len(files),obsolete_files_removed=removed,
                obsolete_archives_removed=archives,cloud_settings_preserved=bool(old.get('supabase')),
                ram_workspace=updated['data_dir'],experiment_id=updated['experiment_id'],
                webcam=updated['camera']['device'],unknown_files_preserved=True)
    atomic_write(target/'update_report.json',(json.dumps(report,indent=2)+'\n').encode())
    return report


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    here=Path(__file__).resolve().parent
    default_source=here/'barley_edge' if (here/'barley_edge').is_dir() else here
    parser.add_argument('--source',type=Path,default=default_source)
    parser.add_argument('--target',type=Path,default=Path.home()/'barley_edge')
    args=parser.parse_args()
    report=apply_update(args.source,args.target)
    print(json.dumps(report,indent=2))
    print('Update complete. Existing cloud settings, virtual environment and pending observations were preserved.')
    print('Next: cd ~/barley_edge')
    print('If fswebcam is missing: sudo apt install -y fswebcam')
    print('Then start the console: bash run_pi.sh')


if __name__=='__main__':
    try: main()
    except (ValueError,OSError,KeyError) as exc:
        raise SystemExit(f'Update stopped: {exc}')
