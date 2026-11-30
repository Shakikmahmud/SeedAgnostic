#!/usr/bin/env python3
"""Store a key locally on your trusted Pi, outside the distributed code."""
from __future__ import annotations

import argparse
import getpass
from pathlib import Path

from barley.cloud import validate_url
from barley.common import ROOT,load_json,safe_id,write_json


def configure(config_path: Path,url: str,bucket: str,key: str,key_path: Path) -> dict:
    url = validate_url(url)
    bucket = safe_id(bucket,"bucket name")
    key = key.strip()
    if not key.startswith("sb_secret_") or len(key)<24 or any(c.isspace() for c in key):
        raise ValueError("Copy a Supabase secret key beginning sb_secret_. A publishable/anon key cannot use this private backend setup.")
    key_path = key_path.expanduser().resolve()
    if key_path.is_relative_to(ROOT):
        raise ValueError("Keep the key outside the code folder; use ~/barley-secrets/supabase.key.")
    template = load_json(ROOT/"config.example.json")
    if config_path.exists():
        old = load_json(config_path)
        for field in ("experiment_id","data_dir","local_storage","camera","layout","rows","columns","ocr","segmentation","server","naming"):
            if field in old:
                template[field] = old[field]
    key_path.parent.mkdir(mode=0o700,parents=True,exist_ok=True)
    key_path.parent.chmod(0o700)
    key_path.write_text(key+"\n",encoding="utf-8")
    key_path.chmod(0o600)
    template["supabase"].update(url=url,bucket=bucket,secret_key_file=str(key_path))
    write_json(config_path,template)
    config_path.chmod(0o600)
    return {"url":url,"bucket":bucket,"configured":True}


def main():
    parser = argparse.ArgumentParser(description="Configure Supabase locally without putting a key in code or shell history.")
    parser.add_argument("--config",type=Path,default=ROOT/"config.json")
    args = parser.parse_args()
    print("Use Settings → API Keys → Secret keys. Keep the key on your own trusted device.")
    url = input("Project URL (https://PROJECT_REF.supabase.co): ").strip()
    bucket = input("Bucket name [barley-seed]: ").strip() or "barley-seed"
    key = getpass.getpass("Secret key (hidden input, sb_secret_...): ")
    destination = Path.home()/"barley-secrets"/"supabase.key"
    result = configure(args.config,url,bucket,key,destination)
    print(f"Saved local configuration for bucket {result['bucket']}. The secret was not put in config.json.")
    print("Next: .venv/bin/python edge.py cloud-check")
    print("Then: .venv/bin/python edge.py cloud-test")


if __name__=="__main__":
    try:
        main()
    except (ValueError,OSError) as exc:
        raise SystemExit(f"Configuration stopped: {exc}")
