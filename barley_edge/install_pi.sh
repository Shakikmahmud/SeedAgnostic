#!/usr/bin/env bash
set -euo pipefail
cd -- "$(dirname -- "${BASH_SOURCE[0]}")"
if [[ ${EUID} -eq 0 ]]; then
  echo "Run as your normal Pi user: bash install_pi.sh (the script asks sudo only for apt)."
  exit 1
fi
sudo apt update
sudo apt install -y python3-venv python3-pip python3-opencv python3-numpy python3-pil tesseract-ocr tesseract-ocr-eng v4l-utils fswebcam unzip
python3 -m venv --system-site-packages .venv
.venv/bin/python -m pip install --upgrade pip
.venv/bin/python -m pip install -r requirements.txt
if [[ ! -f config.json ]]; then
  cp config.example.json config.json
fi
.venv/bin/python -c "import cv2,numpy,PIL,flask,storage3; print('Python dependencies: OK')"
tesseract --version | head -n 1
echo ""
echo "Installation finished. Check the USB webcam: v4l2-ctl --list-devices"
echo "Setup and capture instructions: README.md"
echo "Start the console: bash run_pi.sh"
