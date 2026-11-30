from __future__ import annotations

import hmac
import io
import json
import mimetypes
import re
import secrets
import shutil
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime,timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from flask import Flask,Request,abort,jsonify,redirect,render_template,request,send_file,session,url_for
from werkzeug.exceptions import HTTPException

from . import __version__
from .camera import camera_backend,capture_once
from .cloud import read_cloud_asset,upload_and_cleanup
from .buffer import buffer_status,check_capacity,ensure_workspace
from .common import ROOT,load_json,safe_id,utc_now,write_json
from .pipeline import process_image
from .naming import validate_timepoint,validate_hourly_timepoint
from .timepoints import manual_datetime
from .vision import read_image,rectangle,save_image


def local_secret(path: Path) -> str:
    if not path.exists():
        path.write_text(secrets.token_urlsafe(24),encoding="utf-8")
        path.chmod(0o600)
    return path.read_text(encoding="utf-8").strip()


def create_app(config: dict) -> Flask:
    app = Flask(__name__,template_folder=str(ROOT/"templates"),static_folder=str(ROOT/"static"))
    class MemoryUploadRequest(Request):
        def _get_file_stream(self,total_content_length,content_type,filename=None,content_length=None):
            # Requests are bounded to 30 MB. Do not spool imported images to /tmp.
            return io.BytesIO()
    app.request_class = MemoryUploadRequest
    data = ensure_workspace(config)
    captures = data/"captures"
    captures.mkdir(parents=True,exist_ok=True)
    secret = local_secret(data/"session_secret.txt")
    code_path=data/"access_code.txt"
    if not code_path.exists():
        code_path.write_text(secrets.token_hex(12),encoding="ascii")
        code_path.chmod(0o600)
    access_code = local_secret(code_path)
    app.config.update(SECRET_KEY=secret,MAX_CONTENT_LENGTH=30*1024*1024,SESSION_COOKIE_HTTPONLY=True,
                      SESSION_COOKIE_SAMESITE="Strict",PERMANENT_SESSION_LIFETIME=12*3600)
    pool = ThreadPoolExecutor(max_workers=1,thread_name_prefix="barley")
    lock = threading.Lock()
    active: set[str] = set()
    app.extensions["barley_pool"] = pool
    app.extensions["barley_config"] = config
    camera_source = "pi_camera" if camera_backend(config["camera"])=="pi" else "webcam"
    # A previous power interruption should produce a retryable state, never an endless spinner.
    for state_path in captures.glob("*/status.json"):
        state = load_json(state_path)
        if state.get("phase") in {"queued","capturing","processing","uploading"}:
            state.update(phase="interrupted",error="The previous operation was interrupted. Process again or retry upload.")
            write_json(state_path,state)

    def folder_for(capture_id: str) -> Path:
        try:
            safe_id(capture_id,"capture ID")
        except ValueError:
            abort(404)
        folder = captures/capture_id
        if not folder.is_dir():
            abort(404)
        return folder

    def state_update(folder: Path,**fields):
        with lock:
            path = folder/"status.json"
            state = load_json(path) if path.exists() else {"capture_id":folder.name}
            state.update(**fields,updated_at=utc_now())
            write_json(path,state)

    @app.before_request
    def protect():
        if request.endpoint in {"login","static"}:
            return None
        if not session.get("authenticated"):
            if request.path.startswith("/api/"):
                return jsonify(error="Enter the local access code first."),401
            return redirect(url_for("login"))
        if request.method in {"POST","PUT","PATCH","DELETE"}:
            supplied = request.headers.get("X-CSRF-Token") or request.form.get("csrf_token","")
            if not supplied or not hmac.compare_digest(supplied,session.get("csrf_token","")):
                abort(403,description="Refresh the page and try again.")

    @app.context_processor
    def page_context():
        return {"csrf_token":session.get("csrf_token",""),"app_version":__version__}

    @app.route("/login",methods=["GET","POST"])
    def login():
        error = None
        if request.method=="POST":
            supplied_code=request.form.get("code","").strip()
            if supplied_code.isascii() and hmac.compare_digest(supplied_code,access_code):
                session.clear()
                session.update(authenticated=True,csrf_token=secrets.token_urlsafe(24))
                session.permanent = True
                return redirect(url_for("index"))
            error = "The access code did not match. Check the Pi terminal."
        return render_template("login.html",error=error)

    @app.get("/")
    def index():
        return render_template("index.html",config=config,today=datetime.now(ZoneInfo(config["naming"].get("time_zone","Europe/London"))).date().isoformat())

    @app.get("/api/captures")
    def all_captures():
        states = []
        for path in sorted(captures.glob("*/status.json"),reverse=True)[:100]:
            state = load_json(path)
            states.append(state)
        return jsonify(states)

    @app.get("/api/storage")
    def storage_status():
        return jsonify(buffer_status(config))

    @app.get("/api/captures/<capture_id>")
    def detail(capture_id):
        folder = folder_for(capture_id)
        result = {"state":load_json(folder/"status.json")}
        if (folder/"manifest.json").exists():
            result["manifest"] = load_json(folder/"manifest.json")
        return jsonify(result)

    @app.get("/files/<capture_id>/<path:relative>")
    def asset(capture_id,relative):
        folder = folder_for(capture_id).resolve()
        path = (folder/relative).resolve()
        if not path.is_relative_to(folder) or path.suffix.lower() not in {".png",".jpg",".json",".csv"}:
            abort(404)
        if path.name=="status.json":
            abort(404)
        if path.is_file():
            return send_file(path,max_age=0)
        state = load_json(folder/"status.json")
        if not state.get("cloud",{}).get("verified") or path.suffix.lower() not in {".png",".jpg"}:
            abort(404)
        try:
            payload = read_cloud_asset(folder,config,relative)
        except Exception as exc:
            abort(503,description=f"Cloud preview unavailable: {exc}")
        response = send_file(io.BytesIO(payload),mimetype=mimetypes.guess_type(relative)[0],max_age=0)
        response.headers["Cache-Control"] = "no-store"
        return response

    def process_job(folder,mode,tray_override,captured_at,source=None,day=1,capture_number=1,time_args=None,processing_config=None):
        settings=processing_config or config
        arguments=dict(time_args or {})
        try:
            if mode=="camera":
                state_update(folder,phase="capturing")
                source=folder/"source.png"
                capture_once(source,settings["camera"])
                actual_time=utc_now()
                state_update(folder,device_acquired_at_utc=actual_time)
                if settings["naming"].get("mode")=="manual_time":
                    arguments["device_acquired_at_utc"]=actual_time
                else:
                    captured_at=actual_time
            actual=read_image(source)
            rectified=settings["layout"].get("rectified_size",[0,0]) if settings["layout"].get("perspective_points") else [0,0]
            check_capacity(settings,reserve_bytes=max(64*1024*1024,actual.nbytes*8,int(rectified[0])*int(rectified[1])*24))
            del actual
            state_update(folder,phase="processing",captured_at=captured_at)
            source_kind=camera_source if mode=="camera" else mode.removesuffix("_reprocessed")
            manifest=process_image(source,folder,settings,capture_id=folder.name,tray_override=tray_override,
                                   captured_at=captured_at,capture_source=source_kind,day=day,
                                   capture_number=capture_number,**arguments)
            state_update(folder,phase="ready",tray_id=manifest["tray_id"],seed_count=manifest["seed_count"],
                         review_count=manifest["review_count"],day=day,capture_number=capture_number,
                         capture_time=manifest.get("capture_time"),filename_time=manifest.get("filename_time"),
                         capture_date=manifest.get("capture_date"),naming_mode=manifest.get("naming_mode"),error=None)
        except Exception as exc:
            state_update(folder,phase="error",error=str(exc))
        finally:
            with lock: active.discard(folder.name)

    @app.post("/api/acquire")
    def acquire():
        mode=request.form.get("mode","camera")
        if mode not in {"camera","imported_image","demo","reprocess"}:
            abort(400,description="Unknown acquisition mode.")
        with lock:
            if active:return jsonify(error="An operation is already running. Wait for it to finish."),409
        check_capacity(config)
        hourly=config["naming"].get("mode")=="manual_time"
        settings=config
        previous=None
        previous_info={}
        time_args={}
        if mode=="reprocess":
            previous=folder_for(request.form.get("previous_capture",""))
            info_path=previous/"manifest.json"
            previous_info=load_json(info_path if info_path.exists() else previous/"status.json")
            hourly=previous_info.get("naming_mode")=="manual_time"
            settings={**config,"naming":{**config["naming"],"mode":"manual_time" if hourly else "legacy_slot"}}
            if "layout" in previous_info:
                same_profile=previous_info['layout'].get('profile')==config['layout'].get('profile')
                old_layout={**(config['layout'] if same_profile else previous_info["layout"])}
                old_layout['rotation_degrees']=previous_info['layout'].get('rotation_degrees',0)
                old_layout.setdefault("rotation_degrees",0)
                settings={**settings,"layout":old_layout,
                          "rows":previous_info.get("rows",config["rows"]),
                          "columns":previous_info.get("columns",config["columns"]),
                          "segmentation":config['segmentation'] if same_profile else previous_info.get("segmentation_settings",config["segmentation"])}
            day=int(previous_info.get("day",1))
            captured_at=previous_info.get("captured_at_utc") or previous_info.get("captured_at")
            capture_number=None if hourly else int(previous_info.get("capture_number",1))
            if hourly:
                time_args.update(capture_date=previous_info.get("capture_date"),capture_time=previous_info.get("capture_time"),
                                 device_acquired_at_utc=previous_info.get("device_acquired_at_utc"))
                settings["naming"]["time_zone"]=previous_info.get("capture_time_zone",config["naming"].get("time_zone","Europe/London"))
        elif hourly:
            entered=manual_datetime(request.form.get("capture_date",""),request.form.get("capture_time",""),
                                    config["naming"].get("time_zone","Europe/London"))
            day,_=validate_hourly_timepoint(request.form.get("day",config["naming"]["day"]),entered["filename_time"])
            captured_at=entered["captured_at_utc"]
            capture_number=None
            time_args.update(capture_date=entered["capture_date"],capture_time=entered["capture_time"])
        else:
            day,capture_number=validate_timepoint(request.form.get("day",config["naming"]["day"]),
                                                  request.form.get("capture_number",config["naming"].get("capture_number",1)))
            captured_at=request.form.get("captured_at","").strip() or None
        tray_override=request.form.get("tray_id","").strip() or previous_info.get("tray_id") or None
        if hourly and not tray_override:
            return jsonify(error="Enter the tray number manually before acquiring an image."),400
        if tray_override and not re.fullmatch(settings["ocr"].get("tray_id_pattern","[0-9]{3,6}"),str(tray_override)):
            return jsonify(error="Enter a valid numeric tray number."),400
        if not hourly and mode not in {"demo","reprocess"} and not config["layout"].get("tray_id_roi") and not tray_override:
            return jsonify(error="Enter the tray number manually before acquiring an image."),400
        rotation_value=request.form.get('rotation_override') if mode=='reprocess' else request.form.get('rotation_degrees')
        rotation=int(rotation_value if rotation_value is not None else previous_info.get('rotation_degrees',settings["layout"].get("rotation_degrees",0)))
        if rotation not in {0,90,180,270}:return jsonify(error="Choose a valid image rotation."),400
        time_args["rotation_degrees"]=rotation
        capture_id=datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S")+"-"+uuid.uuid4().hex[:8]
        folder=captures/capture_id
        folder.mkdir()
        source=None
        try:
            if mode=="imported_image":
                upload=request.files.get("image")
                if upload is None or not upload.filename:raise ValueError("Choose an image to import.")
                uploaded=folder/"incoming"
                upload.save(uploaded)
                source=folder/"source.png"
                image=read_image(uploaded)
                check_capacity(config,reserve_bytes=max(64*1024*1024,image.nbytes*8))
                save_image(source,image)
                uploaded.unlink()
            elif mode=="demo":
                source=folder/"source.png"
                example=(ROOT/config.get("demo",{}).get("image","examples/full_tray.png")).resolve()
                if not example.is_relative_to(ROOT):raise ValueError("The demo image must be inside the installed application.")
                shutil.copyfile(example,source)
                if not hourly and config.get("demo",{}).get("tray_id") and not tray_override:
                    tray_override=str(config["demo"]["tray_id"])
            elif mode=="reprocess":
                source=folder/"source.png"
                existing=previous/"source.png"
                original_relative=previous_info.get("frame_assets",{}).get("original","original.png")
                if not existing.is_file():existing=previous/original_relative
                if existing.is_file():
                    shutil.copyfile(existing,source)
                else:
                    old_state=load_json(previous/"status.json")
                    if not old_state.get("cloud",{}).get("verified"):raise ValueError("No source image is available for this observation.")
                    source.write_bytes(read_cloud_asset(previous,config,original_relative))
                mode=previous_info.get("capture_source","imported_image")
                if mode in {"webcam","pi_camera"}:mode+="_reprocessed"
        except (ValueError,OSError) as exc:
            shutil.rmtree(folder,ignore_errors=True)
            return jsonify(error=str(exc)),400
        with lock:
            if active:
                shutil.rmtree(folder,ignore_errors=True)
                return jsonify(error="An operation started in another tab. Try again after it finishes."),409
            active.add(capture_id)
        state_update(folder,phase="queued",tray_id=tray_override,
                     capture_source=camera_source if mode=="camera" else mode.removesuffix("_reprocessed"),
                     captured_at=captured_at,day=day,capture_number=capture_number,rotation_degrees=rotation,
                     capture_date=time_args.get("capture_date"),capture_time=time_args.get("capture_time"),
                     capture_time_zone=settings["naming"].get("time_zone","Europe/London"),
                     naming_mode="manual_time" if hourly else "legacy_slot",started_at=utc_now())
        pool.submit(process_job,folder,mode,tray_override,captured_at,source,day,capture_number,time_args,settings)
        return jsonify(capture_id=capture_id),202

    def upload_job(folder):
        try:
            state_update(folder,phase="uploading",error=None,upload_progress="Checking files")
            def progress(done,total):
                state_update(folder,upload_progress=f"{done} / {total} files")
            result = upload_and_cleanup(folder,config,confirmed=True,progress=progress)
            state_update(folder,phase="uploaded",cloud=result,upload_progress="Complete",error=None)
        except Exception as exc:
            state_update(folder,phase="upload_error",error=str(exc))
        finally:
            with lock:
                active.discard(folder.name)

    @app.post("/api/captures/<capture_id>/upload")
    def upload(capture_id):
        folder = folder_for(capture_id)
        payload = request.get_json(silent=True) or {}
        if payload.get("confirmed") is not True:
            return jsonify(error="Check the review confirmation before upload."),400
        if not (folder/"manifest.json").exists():
            return jsonify(error="This capture has not been processed successfully."),400
        with lock:
            if active:
                return jsonify(error="An operation is already running."),409
            active.add(capture_id)
        state_update(folder,phase="uploading",error=None)
        pool.submit(upload_job,folder)
        return jsonify(capture_id=capture_id),202

    @app.get("/alignment-image/<capture_id>")
    def alignment_image(capture_id):
        folder=folder_for(capture_id)
        info={}
        for name in ("manifest.json","working_image.json"):
            if (folder/name).is_file():
                info=load_json(folder/name)
                break
        return asset(capture_id,info.get("frame_assets",{}).get("rectified","rectified.png"))

    @app.get("/layout/<capture_id>")
    def layout(capture_id):
        folder_for(capture_id)
        return render_template("layout.html",capture_id=capture_id,layout=config["layout"],config=config)

    @app.post("/api/layout")
    def save_layout():
        payload = request.get_json(silent=True) or {}
        with lock:
            if active:
                return jsonify(error="Wait for the current operation to finish before changing calibration."),409
        updated = json.loads(json.dumps(config["layout"]))
        for key in ["tray_id_roi","fixed_grid_roi"]:
            if key in payload:
                if not (key=="tray_id_roi" and payload[key] is None):
                    rectangle(payload[key],(1080,1920,3))
                updated[key] = payload[key]
        if "mode" in payload:
            if payload["mode"] not in {"fixed_grid","auto_dark_cells","auto_dark_paper"}:
                abort(400)
            updated["mode"] = payload["mode"]
        if "cell_occupancy" in payload:
            occupancy = [float(x) for x in payload["cell_occupancy"]]
            if len(occupancy)!=2 or not all(0.1<=x<=1 for x in occupancy):
                abort(400,description="Cell occupancy must be 0.1–1.0.")
            updated["cell_occupancy"] = occupancy
        config_path = Path(config["_config_path"])
        if config_path.name=="config.example.json":
            config_path = ROOT/"config.json"
        persisted = load_json(config_path) if config_path.exists() else load_json(ROOT/"config.example.json")
        persisted["layout"] = updated
        write_json(config_path,persisted)
        config["layout"] = updated
        config["_config_path"] = str(config_path)
        return jsonify(saved=True)

    @app.errorhandler(Exception)
    def handle_error(exc):
        if isinstance(exc,HTTPException):
            status,description = exc.code,exc.description
        elif isinstance(exc,(ValueError,OSError)):
            status,description = 400,str(exc)
        else:
            app.logger.exception("Request failed")
            status,description = 500,"The request failed; check the Pi terminal."
        if request.path.startswith("/api/"):
            return jsonify(error=description),status
        return render_template("error.html",error=description),status

    return app
