import logging
import math
import os
import struct
import subprocess
import tempfile
import threading
import time
import wave

import config

try:
    import numpy as np
    HAS_NUMPY = True
except ImportError:
    HAS_NUMPY = False

try:
    from piper_tts import PiperVoice
    HAS_PIPER = True
except ImportError:
    try:
        from piper import PiperVoice
        HAS_PIPER = True
    except ImportError:
        HAS_PIPER = False

logger = logging.getLogger(__name__)

BT_SPEAKER_MAC = config.BT_SPEAKER_MAC  # HUAWEI CM510
DEFAULT_VOLUME = config.SPEECH_DEFAULT_VOLUME

PIPER_MODEL = str(config.PIPER_MODEL)
TARGET_RATE = config.SPEECH_TARGET_RATE

_speak_lock = threading.Lock()
_bt_lock = threading.Lock()
_bt_connected = False
_bt_stop = threading.Event()
_bt_thread = None
_voice = None


def _get_voice():
    global _voice
    if _voice is None and HAS_PIPER and os.path.exists(PIPER_MODEL):
        logger.info("Načítavam slovenský hlas Piper (sk_SK-lili-medium)...")
        _voice = PiperVoice.load(PIPER_MODEL)
    return _voice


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


def validate_speak_request(text, volume=DEFAULT_VOLUME) -> tuple[str, float]:
    """Overí text a hlasitosť pre TTS požiadavku."""
    if not isinstance(text, str):
        raise ValueError("Text musí byť reťazec.")
    cleaned = text.strip()
    if not cleaned:
        raise ValueError("Chýba text.")
    if len(cleaned) > config.SPEECH_MAX_TEXT_LENGTH:
        raise ValueError(f"Text je príliš dlhý (max {config.SPEECH_MAX_TEXT_LENGTH} znakov).")

    if volume is None or isinstance(volume, bool):
        raise ValueError("Hlasitosť musí byť číslo.")
    try:
        vol = float(volume)
    except (TypeError, ValueError):
        raise ValueError("Hlasitosť musí byť číslo.") from None
    if not math.isfinite(vol):
        raise ValueError("Hlasitosť musí byť konečné číslo.")
    if vol < config.SPEECH_MIN_VOLUME or vol > config.SPEECH_MAX_VOLUME:
        raise ValueError(
            f"Hlasitosť musí byť v rozsahu {config.SPEECH_MIN_VOLUME} až {config.SPEECH_MAX_VOLUME}."
        )
    return cleaned, vol


def _next_bt_backoff(current_delay, base_interval, succeeded, max_backoff=None, factor=None) -> float:
    """Vypočíta ďalší interval pre Bluetooth reconnect s exponenciálnym backoffom."""
    base = float(base_interval)
    if succeeded:
        return base
    eff_max = config.BT_RECONNECT_MAX_BACKOFF if max_backoff is None else float(max_backoff)
    eff_factor = config.BT_RECONNECT_BACKOFF_FACTOR if factor is None else float(factor)
    eff_max = max(base, eff_max)
    return min(eff_max, max(base, float(current_delay)) * eff_factor)


def ensure_bt_connected():
    global _bt_connected
    if is_bt_connected():
        _bt_connected = True
        return True
    if not _bt_lock.acquire(blocking=False):
        return _bt_connected
    try:
        if is_bt_connected():
            _bt_connected = True
            return True
        try:
            subprocess.run(["bluetoothctl", "power", "on"], capture_output=True, timeout=3)
            res = subprocess.run(
                ["bluetoothctl", "connect", BT_SPEAKER_MAC],
                capture_output=True,
                text=True,
                timeout=config.BT_CONNECT_TIMEOUT,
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
    finally:
        _bt_lock.release()


def start_bt_autoconnect(interval=config.BT_AUTOCONNECT_INTERVAL, max_backoff=None):
    global _bt_thread
    if _bt_thread is not None and _bt_thread.is_alive():
        return _bt_thread

    effective_max_backoff = config.BT_RECONNECT_MAX_BACKOFF if max_backoff is None else max_backoff
    _bt_stop.clear()

    def _loop():
        delay = interval
        while not _bt_stop.is_set():
            ok = ensure_bt_connected()
            delay = _next_bt_backoff(delay, interval, ok, max_backoff=effective_max_backoff)
            _bt_stop.wait(delay)

    _bt_thread = threading.Thread(target=_loop, daemon=True, name="bt-autoconnect")
    _bt_thread.start()
    return _bt_thread


def stop_bt_autoconnect(timeout=2.0):
    """Zastaví vlákno automatického pripájania BT reproduktora."""
    global _bt_thread
    _bt_stop.set()
    thread = _bt_thread
    if thread is not None and thread is not threading.current_thread():
        thread.join(timeout=timeout)
    _bt_thread = None


def _prepare_bt_wav(in_path, out_path, volume):
    """Konvertuje WAV na čisté 48 kHz 16-bit Stereo s bezpečnou hlasitosťou."""
    vol = max(0.0, min(1.0, float(volume)))
    with wave.open(in_path, "rb") as wf:
        in_rate = wf.getframerate()
        in_ch = wf.getnchannels()
        data = wf.readframes(wf.getnframes())

    if HAS_NUMPY:
        samples = np.frombuffer(data, dtype=np.int16).astype(np.float32)
        if in_ch > 1:
            samples = samples.reshape(-1, in_ch).mean(axis=1)
        if in_rate != TARGET_RATE and len(samples) > 1:
            n_out = int(round(len(samples) * TARGET_RATE / in_rate))
            x_old = np.linspace(0.0, 1.0, len(samples), endpoint=False)
            x_new = np.linspace(0.0, 1.0, n_out, endpoint=False)
            samples = np.interp(x_new, x_old, samples)
        # Krátke stíšenie na začiatku/konci proti lupnutiu reproduktora
        fade = min(len(samples) // 10, int(TARGET_RATE * 0.02))
        if fade > 0:
            samples[:fade] *= np.linspace(0.0, 1.0, fade)
            samples[-fade:] *= np.linspace(1.0, 0.0, fade)
        samples = np.clip(samples * vol, -32767.0, 32767.0).astype(np.int16)
        stereo = np.column_stack((samples, samples)).ravel().tobytes()
    else:
        raw = struct.unpack("<" + "h" * (len(data) // 2), data)
        if in_ch > 1:
            raw = raw[::in_ch]
        buf = bytearray()
        for s in raw:
            v = max(-32767, min(32767, int(s * vol)))
            buf += struct.pack("<hh", v, v)
        stereo = bytes(buf)

    with wave.open(out_path, "wb") as out:
        out.setnchannels(2)
        out.setsampwidth(2)
        out.setframerate(TARGET_RATE if HAS_NUMPY else in_rate)
        out.writeframes(stereo)


def _synthesize(text, out_wav):
    voice = _get_voice()
    if voice is not None:
        with wave.open(out_wav, "wb") as wf:
            voice.synthesize_wav(text, wf)
        return
    subprocess.run(
        ["espeak-ng", "-v", "sk", "-s", "145", "-w", out_wav, "--", text],
        check=True,
        capture_output=True,
        timeout=15,
    )


def speak(text, volume=DEFAULT_VOLUME):
    """Prečíta slovenský text prirodzeným hlasom Piper cez Bluetooth reproduktor."""
    try:
        cleaned, vol = validate_speak_request(text, volume=volume)
    except ValueError:
        return False

    with _speak_lock:
        if not ensure_bt_connected():
            logger.warning("Nemôžem hovoriť: Bluetooth reproduktor nie je pripojený.")
            return False

        temp_dir = config.get_temp_dir()
        raw_path = None
        bt_path = None
        try:
            with tempfile.NamedTemporaryFile(suffix=".wav", dir=temp_dir, delete=False) as f1:
                raw_path = f1.name
            with tempfile.NamedTemporaryFile(suffix=".wav", dir=temp_dir, delete=False) as f2:
                bt_path = f2.name

            _synthesize(cleaned, raw_path)
            _prepare_bt_wav(raw_path, bt_path, vol)
            res = subprocess.run(
                ["aplay", "-D", f"bluealsa:DEV={BT_SPEAKER_MAC},PROFILE=a2dp", bt_path],
                capture_output=True,
                text=True,
                timeout=30,
            )
            return res.returncode == 0
        except Exception as e:
            logger.error(f"Chyba pri reči: {e}")
            return False
        finally:
            for p in (raw_path, bt_path):
                if p and os.path.exists(p):
                    try:
                        os.remove(p)
                    except Exception:
                        pass


def speak_async(text, volume=DEFAULT_VOLUME):
    threading.Thread(target=speak, args=(text, volume), daemon=True).start()
