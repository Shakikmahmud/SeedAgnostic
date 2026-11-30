"""Manual USB or CSI camera capture, with a bounded subprocess deadline."""
from __future__ import annotations

import argparse
import math
import shutil
import subprocess
import sys
from pathlib import Path

import cv2

from .common import load_json,write_json
from .vision import read_image,save_image


def camera_backend(settings: dict) -> str:
    backend = str(settings.get("backend","usb")).lower()
    if backend not in {"usb","pi"}:
        raise ValueError("camera.backend must be 'usb' or 'pi'.")
    return backend


def configure_camera(config_path: Path,backend: str,camera_index: int | None=None) -> dict:
    """Change camera settings without replacing cloud keys or calibration."""
    config_path = Path(config_path).expanduser().resolve()
    config = load_json(config_path)
    camera_backend({"backend":backend})
    if camera_index is not None and not 0 <= camera_index <= 15:
        raise ValueError("The camera index must be between 0 and 15.")
    settings = config.setdefault("camera",{})
    settings["backend"] = backend
    if camera_index is not None:
        settings["camera_index"] = camera_index
    write_json(config_path,config)
    config_path.chmod(0o600)
    return {"backend":backend,"camera_index":settings.get("camera_index",0)}


def capture_once(destination: Path, settings: dict) -> None:
    destination = Path(destination)
    backend = camera_backend(settings)
    width,height = int(settings.get("width",1920)),int(settings.get("height",1080))
    timeout = float(settings.get("timeout_seconds",25))
    if width <= 0 or height <= 0 or width*height > 32_000_000:
        raise ValueError("Choose positive camera dimensions totalling at most 32 megapixels.")
    if not math.isfinite(timeout) or not 0 < timeout <= 120:
        raise ValueError("Camera timeout must be greater than zero and at most 120 seconds.")
    label = "Pi Camera" if backend=="pi" else "Webcam"
    if backend=="pi":
        executable = shutil.which("rpicam-still")
        if not executable:
            raise RuntimeError("rpicam-still is missing. Run sudo apt install -y rpicam-apps-lite, then rpicam-hello --list-cameras.")
        index = int(settings.get("camera_index",0))
        settle_ms = int(settings.get("settle_ms",2000))
        if not 0 <= index <= 15 or not 100 <= settle_ms <= 10000:
            raise ValueError("Choose a camera index from 0 to 15 and settle_ms from 100 to 10000.")
        if timeout <= settle_ms/1000:
            raise ValueError("Camera timeout must exceed the settling time.")
        # Run rpicam directly, rather than below a Python child process, so a
        # timeout kills and reaps the camera process itself. No preview desktop
        # or extra image file is needed; the caller supplies the RAM location.
        command = [executable,"--nopreview","--camera",str(index),
                   "--timeout",str(settle_ms),"--encoding","png", "--width",str(width),
                   "--height",str(height),"--output",str(destination)]
    elif settings.get("engine","opencv")=="fswebcam":
        executable=shutil.which("fswebcam")
        if not executable:
            raise RuntimeError("fswebcam is missing. Run sudo apt install -y fswebcam.")
        palette=str(settings.get("pixel_format","YUYV"))
        fps=float(settings.get("fps",5))
        delay=float(settings.get("delay_seconds",3))
        skip=int(settings.get("skip_frames",10))
        if not .1<=fps<=120 or not 0<=delay<=10 or not 0<=skip<=100:
            raise ValueError("Choose fps 0.1–120, delay 0–10 seconds, and skip_frames 0–100.")
        command=[executable,"-d",str(settings.get("device","/dev/video0")),"-p",palette,
                 "-r",f"{width}x{height}","--fps",f"{fps:g}","-D",f"{delay:g}","-S",str(skip),
                 "--no-banner","--png","3",str(destination)]
    else:
        command = [sys.executable,"-m","barley.camera","--output",str(destination),
                   "--device",str(settings.get("device","/dev/video0")),"--width",str(width),
                   "--height",str(height),"--warmup",str(settings.get("warmup_frames",12)),
                   "--pixel-format",str(settings.get("pixel_format","MJPG")),"--fps",str(settings.get("fps",30))]
    try:
        result = subprocess.run(command,cwd=Path(__file__).resolve().parent.parent,
                                capture_output=True,text=True,timeout=timeout)
    except subprocess.TimeoutExpired as exc:
        hint = "Run rpicam-hello --list-cameras and check the ribbon connection with power disconnected." if backend=="pi" else "Check the USB connection and supported resolution."
        raise RuntimeError(f"{label} capture timed out. {hint}") from exc
    except OSError as exc:
        raise RuntimeError(f"{label} could not start: {exc}") from exc
    if result.returncode:
        detail = result.stderr.strip().splitlines()[-1] if result.stderr.strip() else "No image received."
        raise RuntimeError(f"{label} capture failed: {detail}")
    # A process returning zero is not sufficient: require a decodable image.
    if not destination.is_file():
        raise RuntimeError(f"{label} did not create an image.")
    try:
        read_image(destination)
    except (OSError,ValueError) as exc:
        raise RuntimeError(f"{label} returned an unreadable image.") from exc


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--output",required=True)
    parser.add_argument("--device",default="/dev/video0")
    parser.add_argument("--width",type=int,default=1920)
    parser.add_argument("--height",type=int,default=1080)
    parser.add_argument("--warmup",type=int,default=12)
    parser.add_argument("--pixel-format",default="MJPG")
    parser.add_argument("--fps",type=float,default=30)
    args = parser.parse_args()
    device = int(args.device) if args.device.isdigit() else args.device
    cap = cv2.VideoCapture(device,cv2.CAP_V4L2)
    try:
        if not cap.isOpened():
            raise RuntimeError(f"Cannot open {args.device}. Run v4l2-ctl --list-devices and check video-group access.")
        if len(args.pixel_format)!=4:
            raise ValueError("OpenCV requires a four-character pixel format, e.g. YUYV or MJPG.")
        cap.set(cv2.CAP_PROP_FOURCC,cv2.VideoWriter_fourcc(*args.pixel_format))
        cap.set(cv2.CAP_PROP_FRAME_WIDTH,args.width)
        cap.set(cv2.CAP_PROP_FRAME_HEIGHT,args.height)
        cap.set(cv2.CAP_PROP_FPS,args.fps)
        cap.set(cv2.CAP_PROP_BUFFERSIZE,1)
        frame = None
        for _ in range(max(1,args.warmup)):
            ok,current = cap.read()
            if ok and current is not None:
                frame = current
        if frame is None:
            raise RuntimeError("The webcam opened but returned no frames. Try another /dev/video device or resolution.")
        save_image(Path(args.output),frame)
    finally:
        cap.release()


if __name__ == "__main__":
    main()
