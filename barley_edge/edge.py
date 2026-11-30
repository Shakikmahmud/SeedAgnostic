#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
import sys
import uuid
from datetime import datetime,timezone
from pathlib import Path

from barley.common import ROOT,load_config,utc_now,write_json


def main() -> int:
    parser = argparse.ArgumentParser(description="Barley Edge: manual capture, OCR, masks and private Supabase uploads.")
    parser.add_argument("--config",default=str(ROOT/"config.json"))
    sub = parser.add_subparsers(dest="action",required=True)
    serve = sub.add_parser("serve",help="Open the local capture console")
    serve.add_argument("--host")
    serve.add_argument("--port",type=int)
    process = sub.add_parser("process",help="Process an existing tray image")
    process.add_argument("--image",required=True,type=Path)
    process.add_argument("--tray-id",help="Explicit manual override for an unreadable tray label")
    process.add_argument("--captured-at",help="Known capture time with timezone; omitted for unknown imported times")
    process.add_argument("--output",type=Path)
    process.add_argument("--day",type=int,default=None)
    process.add_argument("--capture-number",type=int,default=None)
    process.add_argument('--capture-time',help='Manually entered 24-hour clock time, HH.MM (07.27 = 07:27), HH:MM or HH:MM:SS')
    process.add_argument('--capture-date',help='Manually entered capture date, YYYY-MM-DD')
    process.add_argument('--rotation',type=int,choices=[0,90,180,270],default=None)
    sub.add_parser("cloud-check",help="Check the private Supabase bucket without uploading anything")
    sub.add_parser("cloud-test",help="Upload, verify and remove a tiny test PNG")
    camera = sub.add_parser("camera-use",help="Select USB or Raspberry Pi CSI camera; restart the console afterwards")
    camera.add_argument("backend",choices=["usb","pi"])
    camera.add_argument("--camera-index",type=int,default=None,help="CSI camera index reported by rpicam-hello --list-cameras")
    upload = sub.add_parser("upload",help="Upload a processed capture after reviewing it")
    upload.add_argument("--capture",required=True,type=Path)
    upload.add_argument("--confirmed",action="store_true")
    args = parser.parse_args()
    if args.action=="camera-use":
        from barley.camera import configure_camera
        selected = configure_camera(Path(args.config),args.backend,args.camera_index)
        print(json.dumps(selected,indent=2))
        print("Camera selection saved. Start or restart the console: bash run_pi.sh")
        return 0
    config = load_config(args.config)
    if args.action=="serve":
        from barley.web import create_app
        from waitress import serve as run_server
        app = create_app(config)
        host = args.host or config["server"]["host"]
        port = args.port or int(config["server"]["port"])
        code = (Path(config["data_dir"])/"access_code.txt").read_text().strip()
        print(f"Barley Edge: http://<PI_IP_ADDRESS>:{port}\nLocal access code: {code}\nPress Ctrl+C to stop.",flush=True)
        # Keep accepted request/response buffers below Waitress's file-spooling
        # thresholds so imported photos and cloud previews do not spill to /tmp.
        run_server(app,host=host,port=port,threads=4,
                   max_request_body_size=30*1024*1024,inbuf_overflow=32*1024*1024,
                   outbuf_overflow=40*1024*1024,outbuf_high_watermark=8*1024*1024)
    elif args.action=="process":
        from barley.buffer import check_capacity
        from barley.pipeline import process_image
        from barley.vision import read_image
        if not args.output:
            image = read_image(args.image.resolve())
            check_capacity(config,reserve_bytes=max(64*1024*1024,image.nbytes*8))
            del image
        capture_id = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S")+"-"+uuid.uuid4().hex[:8]
        folder = (args.output or Path(config["data_dir"])/"captures"/capture_id).resolve()
        if folder.exists() and any(folder.iterdir()):
            raise ValueError("The output folder is not empty. Use a new folder to preserve earlier observations.")
        result = process_image(args.image.resolve(),folder,config,capture_id=capture_id,
                               tray_override=args.tray_id,captured_at=args.captured_at,
                               day=args.day,capture_number=args.capture_number,capture_time=args.capture_time,
                               capture_date=args.capture_date,rotation_degrees=args.rotation)
        write_json(folder/"status.json",{"capture_id":capture_id,"phase":"ready","tray_id":result["tray_id"],
                   "seed_count":result["seed_count"],"review_count":result["review_count"],"day":result['day'],
                   'capture_time':result.get('capture_time'),'filename_time':result.get('filename_time'),
                   'capture_number':result.get('capture_number'),'naming_mode':result.get('naming_mode'),"updated_at":utc_now()})
        print(json.dumps({"capture_folder":str(folder),"tray_id":result["tray_id"],"positions":result["seed_count"],
                          "review_count":result["review_count"],'capture_time':result.get('capture_time'),
                          'whole_tray_file':result['frame_assets']['original']},indent=2))
    elif args.action=="cloud-check":
        from barley.cloud import check_cloud
        print(json.dumps(check_cloud(config),indent=2))
    elif args.action=="cloud-test":
        from barley.cloud import test_cloud
        print(json.dumps(test_cloud(config),indent=2))
    elif args.action=="upload":
        from barley.cloud import upload_and_cleanup
        print(json.dumps(upload_and_cleanup(args.capture,config,confirmed=args.confirmed),indent=2))
    return 0


if __name__=="__main__":
    try:
        raise SystemExit(main())
    except (Exception,KeyboardInterrupt) as exc:
        print(f"Stopped: {exc}",file=sys.stderr)
        raise SystemExit(1)
