#!/usr/bin/env python3
"""Download and verify completed observations on a receiving computer."""
from __future__ import annotations

import argparse
import hashlib
import json
import threading
from pathlib import Path

from barley.cloud import CloudError,capture_paths,image_records,services,verify_bytes
from barley.common import ROOT,load_config,safe_id
from barley.naming import parse_seed_filename


def completed_keys(store,experiment: str,include_demo=False) -> list[str]:
    prefixes=[safe_id(experiment)]
    if include_demo:
        prefixes.append(experiment+"-demo")
    keys=[]
    for experiment_name in prefixes:
        prefix=experiment_name+"/_complete"
        offset=0
        while True:
            records=store.list(prefix,offset=offset,limit=100)
            for record in records:
                name=record.get("name","")
                if name.endswith(".json") and "/" not in name and ".." not in name:
                    keys.append(prefix+"/"+name)
            if len(records)<100:
                break
            offset+=100
    return keys


def download_observation(store,key: str,destination: Path) -> dict:
    payload=store.get(key)
    if payload is None:
        raise CloudError("The completed observation is no longer available.")
    marker=json.loads(payload)
    if marker.get("state")!="complete" or marker.get("schema_version")!="barley-storage/1":
        raise CloudError("Invalid completion file.")
    manifest=marker["manifest"]
    if marker.get("objects")!=image_records(manifest):
        raise CloudError("The published image inventory does not match the completed observation.")
    experiment,_,expected_key=capture_paths(manifest)
    if key!=expected_key:
        raise CloudError("Completion filename does not match its tray/day/capture metadata.")
    root=Path(destination).resolve()
    root.mkdir(parents=True,exist_ok=True)
    for record in marker["objects"]:
        relative=Path(record["path"])
        if relative.is_absolute() or ".." in relative.parts or not record["object_key"].startswith(experiment+"/"):
            raise CloudError("Invalid received image path.")
        if relative.parts[0] in {"crops","rgb","masks"}:
            identity=parse_seed_filename(relative.name)
            hourly=manifest.get('naming_mode')=='manual_time'
            valid_time=identity.get('time_hhmmss')==manifest.get('filename_time') if hourly else identity['capture']==manifest['capture_number']
            if (identity["tray"]!=manifest["tray_id"] or identity["day"]!=manifest["day"] or not valid_time):
                raise CloudError("An image filename does not match its observation.")
            if hourly:
                local=root/record['object_key']
            else:
                local=(root/experiment/f"tray_{identity['tray']}"/f"seed_{identity['row']}x{identity['column']}"
                       /f"Day{identity['day']}"/relative.parts[0]/relative.name)
        else:
            # Full-tray diagnostics use their published folder/file names.
            local=root/record["object_key"]
        local=local.resolve()
        if not local.is_relative_to(root):
            raise CloudError("Received path escapes the destination.")
        if local.is_file():
            verify_bytes(local.read_bytes(),record)
            continue
        data=store.get(record["object_key"])
        verify_bytes(data,record)
        local.parent.mkdir(parents=True,exist_ok=True)
        temporary=local.with_name(local.name+".part")
        temporary.write_bytes(data)
        temporary.replace(local)
    completion=root/key
    completion.parent.mkdir(parents=True,exist_ok=True)
    temporary=completion.with_name(completion.name+".part")
    temporary.write_bytes(payload)
    temporary.replace(completion)
    return {"tray_id":manifest["tray_id"],"day":manifest["day"],"capture_number":manifest.get("capture_number"),
            'capture_time':manifest.get('capture_time'),
            "seed_count":manifest["seed_count"],"completion_file":str(completion)}


def main():
    parser=argparse.ArgumentParser(description="Receive private Storage images and organise them using their filenames.")
    parser.add_argument("--config",default=str(ROOT/"config.json"))
    parser.add_argument("--download-to",required=True,type=Path,help="Dataset folder on the receiving computer/server")
    parser.add_argument("--watch",action="store_true",help="Poll repeatedly; otherwise check once and exit")
    parser.add_argument("--interval",type=int,default=30)
    parser.add_argument("--include-demo",action="store_true")
    args=parser.parse_args()
    config=load_config(args.config)
    store=services(config)
    seen=set()
    while True:
        for key in completed_keys(store,config["experiment_id"],args.include_demo):
            if key in seen:
                continue
            try:
                result=download_observation(store,key,args.download_to)
                print(json.dumps(result),flush=True)
                seen.add(key)
            except Exception as exc:
                print(f"Receive failed: {exc}. This observation will be retried.",flush=True)
        if not args.watch:
            break
        threading.Event().wait(max(5,min(args.interval,60)))


if __name__=="__main__":
    try:
        main()
    except KeyboardInterrupt:
        pass
