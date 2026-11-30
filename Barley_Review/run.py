#!/usr/bin/env python3
"""Start the local Barley Review workspace; no cloud deployment is required."""
from __future__ import annotations

import argparse
import json
import logging
from logging.handlers import RotatingFileHandler
import os
from pathlib import Path
import signal
import sys
import tempfile
import threading
import urllib.request
import webbrowser


def default_data_dir():
    override=os.environ.get('BARLEY_REVIEW_HOME')
    if override:return Path(override).expanduser()
    if sys.platform=='win32':return Path(os.environ.get('LOCALAPPDATA',str(Path.home()/'AppData/Local')))/'BarleyReview'
    if sys.platform=='darwin':return Path.home()/'Library/Application Support/BarleyReview'
    return Path.home()/'.local/share/barley-review'


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--data-dir',type=Path,default=default_data_dir())
    parser.add_argument('--port',type=int,default=8765)
    parser.add_argument('--no-browser',action='store_true')
    args=parser.parse_args()
    if not 1024<=args.port<=65535:parser.error('Port must be between 1024 and 65535.')
    root=args.data_dir.expanduser().resolve();root.mkdir(parents=True,exist_ok=True)
    url=f'http://127.0.0.1:{args.port}'
    try:
        with urllib.request.urlopen(url+'/api/health',timeout=.7) as response:
            health=json.load(response)
        if health.get('app')=='barley-review':
            print('Barley Review is already running: '+url,flush=True)
            if not args.no_browser:webbrowser.open(url)
            return 0
    except Exception:pass
    try:
        from waitress import serve
        from reviewer.web import create_app
    except ImportError as exc:
        print('A required dependency is missing. Run INSTALL_WINDOWS.bat or install requirements.txt first.',file=sys.stderr)
        print(str(exc),file=sys.stderr);return 1
    (root/'logs').mkdir(exist_ok=True)
    logging.basicConfig(level=logging.INFO,handlers=[RotatingFileHandler(root/'logs/app.log',maxBytes=2*1024*1024,backupCount=3,encoding='utf-8')],format='%(asctime)s %(levelname)s %(name)s: %(message)s')
    app=create_app(root);tempfile.tempdir=str(root/'imports')
    pid_path=root/'server.json';pid_path.write_text(json.dumps({'pid':os.getpid(),'port':args.port,'script':str(Path(__file__).resolve()),'version':__import__('reviewer').__version__}))
    def shutdown(*_):raise KeyboardInterrupt
    signal.signal(signal.SIGINT,shutdown)
    if hasattr(signal,'SIGTERM'):signal.signal(signal.SIGTERM,shutdown)
    print(f'Barley Review {__import__("reviewer").__version__}\nOpen: {url}\nWorkspace: {root}',flush=True)
    if not args.no_browser:threading.Timer(.9,lambda:webbrowser.open(url)).start()
    try:
        serve(app,host='127.0.0.1',port=args.port,threads=4,max_request_body_size=2*1024**3)
    except KeyboardInterrupt:pass
    except OSError as exc:
        print('The local server could not start: '+str(exc),file=sys.stderr);return 1
    finally:
        app.extensions['jobs'].pool.shutdown(wait=True,cancel_futures=True)
        try:
            if json.loads(pid_path.read_text()).get('pid')==os.getpid():pid_path.unlink(missing_ok=True)
        except (OSError,ValueError):pass
    return 0


if __name__=='__main__':raise SystemExit(main())
