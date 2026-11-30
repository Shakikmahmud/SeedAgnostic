"""A bounded temporary workspace. Pending acquisitions are never auto-evicted."""
from __future__ import annotations

import os
import shutil
from pathlib import Path


class BufferFull(ValueError):
    pass


def is_tmpfs(path: Path) -> bool:
    matches = []
    for line in Path("/proc/self/mountinfo").read_text().splitlines():
        before,after = line.split(" - ",1)
        mount = Path(before.split()[4].replace("\\040"," "))
        if path.resolve().is_relative_to(mount):
            matches.append((len(str(mount)),after.split()[0]))
    return bool(matches) and max(matches)[1]=="tmpfs"


def ensure_workspace(config: dict) -> Path:
    root = Path(config["data_dir"]).resolve()
    settings = config["local_storage"]
    if settings["mode"] not in {"ram","temporary_disk"}:
        raise ValueError("local_storage.mode must be ram or temporary_disk.")
    if settings["mode"]=="ram" and not is_tmpfs(root):
        raise ValueError("RAM mode needs a tmpfs workspace. Set data_dir to /dev/shm/barley-edge on the Pi.")
    if float(settings["max_cache_mb"])<=0 or float(settings["minimum_free_mb"])<0:
        raise ValueError("The cache limit must be positive and the minimum free space non-negative.")
    root.mkdir(parents=True,exist_ok=True,mode=0o700)
    root.chmod(0o700)
    (root/"captures").mkdir(exist_ok=True)
    return root


def used_bytes(root: Path) -> int:
    return sum(path.stat().st_size for path in root.rglob("*") if path.is_file() and not path.is_symlink())


def check_capacity(config: dict,reserve_bytes: int = 64*1024*1024) -> dict:
    root = ensure_workspace(config)
    used = used_bytes(root)
    limit = int(float(config["local_storage"]["max_cache_mb"])*1024*1024)
    free = shutil.disk_usage(root).free
    minimum_free = int(float(config["local_storage"]["minimum_free_mb"])*1024*1024)
    if used+reserve_bytes>limit or free-reserve_bytes<minimum_free:
        raise BufferFull("Temporary image buffer is full or this image is too large. "
                         "Upload pending observations or reduce the image resolution before capturing again. "
                         "Unsent images were not deleted.")
    return dict(mode=config["local_storage"]["mode"],used_bytes=used,max_bytes=limit,
                free_bytes=free,delete_after_upload=config["local_storage"]["delete_images_after_verified_upload"])


def buffer_status(config: dict) -> dict:
    root = ensure_workspace(config)
    return dict(mode=config["local_storage"]["mode"],used_mb=round(used_bytes(root)/(1024*1024),2),
                max_mb=config["local_storage"]["max_cache_mb"])
