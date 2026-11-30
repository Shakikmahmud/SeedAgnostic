"""Private Supabase Storage objects; no application database tables."""
from __future__ import annotations

import hashlib
import io
import json
import mimetypes
import os
import uuid
from concurrent.futures import ThreadPoolExecutor
from functools import lru_cache
from pathlib import Path
from urllib.parse import urlparse

from .common import load_json,safe_id,sha256
from .naming import frame_filename,hourly_frame_assets,parse_seed_filename,validate_hourly_timepoint,validate_timepoint


class CloudError(ValueError):
    pass


def validate_url(value: str) -> str:
    value = value.strip().rstrip("/")
    parsed = urlparse(value)
    if (parsed.scheme!="https" or not parsed.hostname or not parsed.hostname.endswith(".supabase.co")
            or parsed.path or parsed.query or parsed.fragment or parsed.username or parsed.password or parsed.port):
        raise CloudError("Use the project's HTTPS URL copied from Supabase, e.g. https://PROJECT_REF.supabase.co.")
    return value


class SupabaseStore:
    def __init__(self,url: str,key: str,bucket: str,http_client=None):
        import httpx
        from storage3 import SyncStorageClient
        self.bucket_name = bucket
        self._secret = key
        headers = {"apikey":key}
        client = http_client or httpx.Client(timeout=60,follow_redirects=False,headers=headers)
        self.storage = SyncStorageClient(url+"/storage/v1/",headers=headers,http_client=client)
        self.bucket = self.storage.from_(bucket)

    def _error(self,exc):
        message = str(exc).replace(self._secret,"[redacted]")
        return CloudError(f"Supabase request failed: {message}")

    def get(self,key: str) -> bytes | None:
        from storage3.exceptions import StorageApiError
        try:
            return self.bucket.download(key)
        except StorageApiError as exc:
            if str(exc.status)=="404" or exc.code in {"NoSuchKey","NoSuchObject","ObjectNotFound","not_found"}:
                return None
            raise self._error(exc) from None
        except Exception as exc:
            raise self._error(exc) from None

    def put_new(self,key: str,payload: bytes,content_type: str) -> None:
        try:
            self.bucket.upload(path=key,file=payload,file_options={"content-type":content_type,"cache-control":"0","upsert":"false"})
        except Exception as exc:
            raise self._error(exc) from None

    def info(self) -> dict:
        try:
            value = self.storage.get_bucket(self.bucket_name)
            return {"name":value.name,"public":value.public}
        except Exception as exc:
            raise self._error(exc) from None

    def list(self,prefix: str,offset=0,limit=100) -> list[dict]:
        try:
            return self.bucket.list(prefix,{"limit":limit,"offset":offset,"sortBy":{"column":"name","order":"asc"}})
        except Exception as exc:
            raise self._error(exc) from None

    def remove(self,key: str) -> None:
        try:
            self.bucket.remove([key])
        except Exception as exc:
            raise self._error(exc) from None


@lru_cache(maxsize=4)
def _cached_store(url: str,key: str,bucket: str) -> SupabaseStore:
    # A single thread-safe HTTP client serves upload workers and image previews.
    # The private key remains inside this trusted Python process.
    return SupabaseStore(url,key,bucket)


def services(config: dict) -> SupabaseStore:
    options = config["supabase"]
    if not options.get("url"):
        raise CloudError("Supabase is not configured. Run .venv/bin/python configure_supabase.py on the Pi.")
    url = validate_url(options["url"])
    bucket = safe_id(options.get("bucket","barley-seed"),"bucket name")
    key = os.environ.get("SUPABASE_SECRET_KEY","").strip()
    if not key:
        key_path = Path(options.get("secret_key_file","~/barley-secrets/supabase.key")).expanduser()
        if not key_path.is_file():
            raise CloudError("Supabase key file not found. Run configure_supabase.py locally on the Pi.")
        key = key_path.read_text(encoding="utf-8").strip()
    if not key.startswith("sb_secret_"):
        raise CloudError("Use a server-only Supabase secret key beginning sb_secret_, not a publishable key.")
    return _cached_store(url,key,bucket)


def capture_paths(manifest: dict) -> tuple[str,str,str]:
    experiment = safe_id(manifest["experiment_id"],"experiment ID")
    tray = safe_id(manifest["tray_id"],"tray ID")
    hourly=manifest.get('naming_mode')=='manual_time'
    if hourly:
        day,clock=validate_hourly_timepoint(manifest['day'],manifest['filename_time'])
        stem=Path(frame_filename(tray,day,clock)).stem
    else:
        day,number = validate_timepoint(manifest["day"],manifest["capture_number"])
        stem = f"{tray}_Day{day}_{number}"
    # Demonstration captures never share the real experiment's object keys.
    if manifest.get("capture_source")=="demo":
        experiment += "-demo"
    return experiment,stem,f"{experiment}/_complete/{stem}.json"


def image_records(manifest: dict) -> list[dict]:
    experiment,stem,_ = capture_paths(manifest)
    special = {"original.png":f"full_trays/{stem}.png","rectified.png":f"rectified/{stem}.png",
               "overlay.jpg":f"previews/{stem}_overlay.jpg","contact_sheet.jpg":f"previews/{stem}_contact_sheet.jpg"}
    prefix=experiment
    hourly=manifest.get('naming_mode')=='manual_time'
    if hourly:
        frames=hourly_frame_assets(manifest['tray_id'],manifest['day'],manifest['filename_time'])
        if manifest.get('frame_assets')!=frames:
            raise CloudError('Whole-tray filenames do not match the tray, day and entered time.')
        special={value:value for value in frames.values()}
        prefix=f"{experiment}/tray_{manifest['tray_id']}/Day{manifest['day']}/{manifest['filename_time']}"
    records,seen = [],set()
    for item in manifest["files"]:
        relative = item["path"]
        path = Path(relative)
        if path.is_absolute() or ".." in path.parts or relative in seen:
            raise CloudError("Invalid or duplicate asset path in capture metadata.")
        seen.add(relative)
        if path.suffix.lower() not in {".png",".jpg"}:
            continue
        target = special.get(relative,relative)
        if relative not in special and path.parts[0] not in {"crops","rgb","masks"}:
            raise CloudError("Unexpected image directory in the capture.")
        records.append({**item,"object_key":f"{prefix}/{target}"})
    for seed in manifest["seeds"]:
        if not set(seed["assets"].values()).issubset(seen):
            raise CloudError("A seed references an image absent from the capture inventory.")
        if hourly:
            expected={'crop':f"crops/{seed['filename']}",'masked_rgb':f"rgb/{seed['filename']}",'binary_mask':f"masks/{seed['filename']}"}
            if seed['assets']!=expected:
                raise CloudError('Seed image types do not match the crop, RGB and mask directories.')
            for path in seed['assets'].values():
                identity=parse_seed_filename(Path(path).name)
                if (identity.get('time_hhmmss')!=manifest['filename_time'] or identity['tray']!=manifest['tray_id']
                        or identity['day']!=manifest['day'] or identity['row']!=seed['row'] or identity['column']!=seed['column']):
                    raise CloudError('A seed filename does not match its tray, position, day and entered time.')
    if hourly:
        expected_paths=set(manifest['frame_assets'].values())
        for seed in manifest['seeds']:expected_paths.update(seed['assets'].values())
        if {r['path'] for r in records}!=expected_paths:
            raise CloudError('The image inventory contains unexpected or missing images.')
        expected_positions={(r,c) for r in range(1,int(manifest['rows'])+1) for c in range(1,int(manifest['columns'])+1)}
        if {(s['row'],s['column']) for s in manifest['seeds']}!=expected_positions or len(manifest['seeds'])!=len(expected_positions):
            raise CloudError('Seed positions are missing or duplicated in this observation.')
    return records


def checked_assets(folder: Path,manifest: dict) -> list[tuple[Path,dict]]:
    folder = Path(folder).resolve()
    result = []
    for record in image_records(manifest):
        path = (folder/record["path"]).resolve()
        if not path.is_relative_to(folder) or not path.is_file():
            raise CloudError(f"Missing or invalid temporary image: {record['path']}")
        if path.stat().st_size!=record["size_bytes"] or sha256(path)!=record["sha256"]:
            raise CloudError(f"Asset integrity check failed: {record['path']}")
        result.append((path,record))
    return result


def verify_bytes(payload: bytes | None,record: dict) -> None:
    if payload is None or len(payload)!=record["size_bytes"] or hashlib.sha256(payload).hexdigest()!=record["sha256"]:
        raise CloudError(f"Cloud verification failed for {record['object_key']}. Temporary images were retained.")


def decode_marker(payload: bytes,folder: Path,manifest: dict) -> dict:
    try:
        marker = json.loads(payload)
    except (ValueError,UnicodeDecodeError):
        raise CloudError("The cloud completion file is invalid. Temporary images were retained.") from None
    if (marker.get("state")!="complete" or marker.get("manifest_sha256")!=sha256(folder/"manifest.json")
            or marker.get("manifest")!=manifest
            or marker.get("objects")!=image_records(manifest)):
        raise CloudError("This tray/day/timepoint already exists with different data. Nothing was overwritten. "
                         "Use the correct unused capture time or a new experiment ID.")
    return marker


def upload_capture(folder: Path,config: dict,*,confirmed: bool,backend=None,progress=None) -> dict:
    if not confirmed:
        raise CloudError("Review the tray number, day, capture time, orientation and masks before confirming upload.")
    folder = Path(folder).resolve()
    manifest = load_json(folder/"manifest.json")
    store = backend or services(config)
    check_cloud(config,backend=store)
    _,_,marker_key = capture_paths(manifest)
    existing = store.get(marker_key)
    if existing is not None:
        decode_marker(existing,folder,manifest)
        verified = verify_remote_capture(folder,config,backend=store)
        return {"state":"complete","capture_id":manifest["capture_id"],"already_uploaded":True,
                "marker_key":marker_key,**verified}
    assets = checked_assets(folder,manifest)
    counts = {"uploaded":0,"reused":0}
    def upload(item):
        path,record = item
        payload = path.read_bytes()
        result = "uploaded"
        try:
            store.put_new(record["object_key"],payload,mimetypes.guess_type(path.name)[0] or "application/octet-stream")
        except Exception as original_error:
            # Includes a duplicate key or a lost response after successful upload.
            # Only an identical existing object may be reused.
            try:
                remote = store.get(record["object_key"])
            except Exception:
                raise original_error
            if remote is None:
                raise original_error
            try:
                verify_bytes(remote,record)
            except CloudError:
                raise CloudError(f"An existing image differs: {record['object_key']}. Nothing was overwritten.") from None
            return "reused"
        verify_bytes(store.get(record["object_key"]),record)
        return result
    workers = max(1,min(6,int(config["supabase"].get("upload_workers",3))))
    with ThreadPoolExecutor(max_workers=workers) as pool:
        for index,result in enumerate(pool.map(upload,assets),start=1):
            counts[result] += 1
            if progress:
                progress(index,len(assets))
    marker = {"schema_version":"barley-storage/1","state":"complete", "manifest":manifest,
              "manifest_sha256":sha256(folder/"manifest.json"),"objects":image_records(manifest)}
    marker_bytes = (json.dumps(marker,sort_keys=True,ensure_ascii=False)+"\n").encode()
    try:
        store.put_new(marker_key,marker_bytes,"application/json")
    except Exception:
        existing = store.get(marker_key)
        if existing is None:
            raise
        decode_marker(existing,folder,manifest)
    published = store.get(marker_key)
    if published is None:
        raise CloudError("The completion file could not be read back. Temporary images were retained.")
    decode_marker(published,folder,manifest)
    return {"state":"complete","capture_id":manifest["capture_id"],"already_uploaded":False,
            "marker_key":marker_key,"verified":True,"verified_objects":len(assets)+1,**counts}


def verify_remote_capture(folder: Path,config: dict,*,backend=None) -> dict:
    folder = Path(folder).resolve()
    manifest = load_json(folder/"manifest.json")
    store = backend or services(config)
    _,_,key = capture_paths(manifest)
    marker_bytes = store.get(key)
    if marker_bytes is None:
        raise CloudError("No complete cloud observation was found. Temporary images were retained.")
    marker = decode_marker(marker_bytes,folder,manifest)
    def verify(record):
        verify_bytes(store.get(record["object_key"]),record)
    with ThreadPoolExecutor(max_workers=max(1,min(6,int(config["supabase"].get("upload_workers",3))))) as pool:
        list(pool.map(verify,marker["objects"]))
    return {"verified":True,"verified_objects":len(marker["objects"])+1}


def cleanup_uploaded_images(folder: Path,config: dict,cloud_result: dict) -> dict:
    if not cloud_result.get("verified"):
        raise CloudError("Cloud verification is required before removing temporary images.")
    if not config["local_storage"].get("delete_images_after_verified_upload",True):
        return {"enabled":False,"complete":False,"removed_files":0,"freed_bytes":0}
    folder = Path(folder).resolve()
    manifest = load_json(folder/"manifest.json")
    names = [r["path"] for r in image_records(manifest)]+["source.png","incoming"]
    removed,freed,errors = 0,0,[]
    for name in names:
        path = (folder/name).resolve()
        if not path.is_relative_to(folder):
            raise CloudError("Cleanup refused a path outside the capture folder.")
        if not path.is_file():
            continue
        try:
            size = path.stat().st_size
            path.unlink()
            removed += 1
            freed += size
        except OSError as exc:
            errors.append(f"{name}: {exc}")
    for directory in ("crops","rgb","masks","full_trays","rectified","previews"):
        try:
            (folder/directory).rmdir()
        except OSError:
            pass
    return {"enabled":True,"complete":not errors,"removed_files":removed,"freed_bytes":freed,"errors":errors}


def upload_and_cleanup(folder: Path,config: dict,*,confirmed: bool,backend=None,progress=None) -> dict:
    result = upload_capture(folder,config,confirmed=confirmed,backend=backend,progress=progress)
    result["cleanup"] = cleanup_uploaded_images(folder,config,result)
    return result


def read_cloud_asset(folder: Path,config: dict,relative: str,*,backend=None) -> bytes:
    manifest = load_json(Path(folder)/"manifest.json")
    record = next((r for r in image_records(manifest) if r["path"]==relative),None)
    if record is None:
        raise CloudError("This image is absent from the recorded upload inventory.")
    payload = (backend or services(config)).get(record["object_key"])
    verify_bytes(payload,record)
    return payload


def check_cloud(config: dict,*,backend=None) -> dict:
    store = backend or services(config)
    info = store.info()
    if info.get("public"):
        raise CloudError("The bucket is public. Turn Public bucket OFF before using it for this project.")
    store.list("",limit=1)
    return {"bucket":info["name"],"private":True,"read_check":"ok", "note":"Run cloud-test to verify upload, download and cleanup."}


def test_cloud(config: dict,*,backend=None) -> dict:
    """A tiny disposable PNG tests real write/read/delete permissions."""
    from PIL import Image
    store = backend or services(config)
    check_cloud(config,backend=store)
    buffer = io.BytesIO()
    Image.new("RGB",(16,16),(35,110,60)).save(buffer,format="PNG")
    payload = buffer.getvalue()
    key = f"_connection_tests/{uuid.uuid4().hex}.png"
    try:
        store.put_new(key,payload,"image/png")
        received = store.get(key)
        if received!=payload:
            raise CloudError("The connection test failed its byte comparison.")
    finally:
        store.remove(key)
    return {"bucket":store.bucket_name,"upload":"ok","download_and_hash":"ok","test_image_removed":True}
