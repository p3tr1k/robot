# /// script
# dependencies = []
# ///

import logging
import os
import struct
import subprocess
import tempfile
import threading
import time
import wave

logger = logging.getLogger(__name__)

BT_SPEAKER_MAC = "28:37:13:57:E4:2E"  # HUAWEI CM510
DEFAULT_VOLUME = 0.45

_speak_lock = threading.Lock()
_bt_lock = threading.Lock()
_bt_connected = False


def is_bt_connected():
    try:
        res = subprocess.run(
            ["bluetoothctl", "info", BT_SPEAKER_MAC],
            capture_output=True,
            text=True,
            timeout=5,
        )
        return "Connected: yes" in res.stdout
    except Exception:
        return False


def ensure_bt_connected():
    global _bt_connected
    with _bt_lock:
        if is_bt_connected():
            _bt_connected = True
            return True
        try:
            subprocess.run(["bluetoothctl", "power", "on"], capture_output=True, timeout=5)
            res = subprocess.run(
                ["bluetoothctl", "connect", BT_SPEAKER_MAC],
                capture_output=True,
                text=True,
                timeout=12,
            )
            ok = res.returncode == 0 or "Connection successful" in res.stdout or is_bt_connected()
            if ok and not _bt_connected:
                logger.info(f"Bluetooth reproduktor ({BT_SPEAKER_MAC}) pripojený.")
            _bt_connected = ok
            return ok
        except Exception as e:
            logger.debug(f"BT reconnect neuspel: {e}")
            _bt_connected = False
            return False


def start_bt_autoconnect(interval=10.0):
    def _loop():
        while True:
            ensure_bt_connected()
            time.sleep(interval)

    t = threading.Thread(target=_loop, daemon=True)
    t.start()


def _scale_wav(in_path, out_path, volume):
    vol = max(0.05, min(1.0, float(volume)))
    with wave.open(in_path, "rb") as wf:
        params = wf.getparams()
        data = wf.readframes(params.nframes)
    samples = struct.unpack("<" + "h" * (len(data) // 2), data)
    scaled = [max(-32767, min(32767, int(s * vol))) for s in samples]
    with wave.open(out_path, "wb") as out:
        out.setparams(params)
        out.writeframes(struct.pack("<" + "h" * len(scaled), *scaled))


def speak(text, volume=DEFAULT_VOLUME):
    """Prečíta slovenský text cez pripojený Bluetooth reproduktor."""
    text = (text or "").strip()
    if not text:
        return False

    with _speak_lock:
        if not ensure_bt_connected():
            logger.warning("Nemôžem hovoriť: Bluetooth reproduktor nie je pripojený.")
            return False

        raw_path = None
        scaled_path = None
        try:
            with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as f1:
                raw_path = f1.name
            with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as f2:
                scaled_path = f2.name

            subprocess.run(
                ["espeak-ng", "-v", "sk", "-s", "145", "-w", raw_path, text],
                check=True,
                capture_output=True,
                timeout=15,
            )
            _scale_wav(raw_path, scaled_path, volume)
            res = subprocess.run(
                ["aplay", "-D", f"bluealsa:DEV={BT_SPEAKER_MAC},PROFILE=a2dp", scaled_path],
                capture_output=True,
                text=True,
                timeout=30,
            )
            return res.returncode == 0
        except Exception as e:
            logger.error(f"Chyba pri reči: {e}")
            return False
        finally:
            for p in (raw_path, scaled_path):
                if p and os.path.exists(p):
                    try:
                        os.remove(p)
                    except Exception:
                        pass


def speak_async(text, volume=DEFAULT_VOLUME):
    threading.Thread(target=speak, args=(text, volume), daemon=True).start()
