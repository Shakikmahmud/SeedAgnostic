from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime, timezone
from pathlib import Path


ROOT = Path(__file__).resolve().parent.parent


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def safe_id(value: str, name: str = "identifier") -> str:
    value = str(value).strip()
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,79}", value):
        raise ValueError(f"Invalid {name}: use letters, numbers, hyphens or underscores (1–80 characters).")
    return value


def load_json(path: Path) -> dict:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def write_json(path: Path, value: dict) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(value, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    tmp.replace(path)


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def load_config(path: Path | str | None = None) -> dict:
    config_path = Path(path or ROOT / "config.json").resolve()
    if not config_path.is_file():
        config_path = ROOT / "config.example.json"
    config = load_json(config_path)
    if "supabase" not in config:
        raise ValueError("This configuration uses the previous backend. Run configure_supabase.py to migrate it.")
    config.setdefault("naming",{"day":1,"capture_number":1,"interval_hours":6})
    # Older configuration files retain their explicit disk path; new installs
    # use the RAM workspace in config.example.json.
    config.setdefault("local_storage", {"mode":"temporary_disk","max_cache_mb":256,
                      "minimum_free_mb":64,"delete_images_after_verified_upload":True})
    config["_config_path"] = str(config_path)
    config["data_dir"] = str((ROOT / config.get("data_dir", "data")).resolve())
    safe_id(config["experiment_id"], "experiment ID")
    if not (1 <= int(config["rows"]) <= 20 and 1 <= int(config["columns"]) <= 20):
        raise ValueError("Rows and columns must each be between 1 and 20.")
    if int(config["rows"]) * int(config["columns"]) > 200:
        raise ValueError("This first version supports up to 200 positions per tray.")
    if not 0 <= int(config["segmentation"]["min_signal"]) <= 254:
        raise ValueError("segmentation.min_signal must be between 0 and 254.")
    if config["segmentation"].get("method")=="dark_paper_grabcut_v2" and not 1<=int(config["segmentation"].get("grabcut_iterations",2))<=5:
        raise ValueError("segmentation.grabcut_iterations must be between 1 and 5.")
    return config
