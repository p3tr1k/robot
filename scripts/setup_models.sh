#!/usr/bin/env bash
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PIPER_DIR="$REPO_ROOT/piper"
MODELS_DIR="$REPO_ROOT/models"

mkdir -p "$PIPER_DIR" "$MODELS_DIR"

download_if_missing() {
    local dest="$1"
    local url="$2"
    if [ -f "$dest" ]; then
        echo "OK (už existuje): $dest"
        return
    fi
    echo "Sťahujem: $dest"
    if command -v wget >/dev/null 2>&1; then
        wget -q --show-progress -O "$dest" "$url"
    elif command -v curl >/dev/null 2>&1; then
        curl -fL -o "$dest" "$url"
    else
        echo "Chyba: chýba wget aj curl." >&2
        exit 1
    fi
}

download_if_missing \
    "$PIPER_DIR/sk_SK-lili-medium.onnx" \
    "https://huggingface.co/rhasspy/piper-voices/resolve/main/sk/sk_SK/lili/medium/sk_SK-lili-medium.onnx"

download_if_missing \
    "$PIPER_DIR/sk_SK-lili-medium.onnx.json" \
    "https://huggingface.co/rhasspy/piper-voices/resolve/main/sk/sk_SK/lili/medium/sk_SK-lili-medium.onnx.json"

download_if_missing \
    "$MODELS_DIR/face_detection_yunet_2023mar.onnx" \
    "https://github.com/opencv/opencv_zoo/raw/main/models/face_detection_yunet/face_detection_yunet_2023mar.onnx"

download_if_missing \
    "$MODELS_DIR/face_recognition_sface_2021dec.onnx" \
    "https://github.com/opencv/opencv_zoo/raw/main/models/face_recognition_sface/face_recognition_sface_2021dec.onnx"

echo "Všetky modely sú pripravené."
