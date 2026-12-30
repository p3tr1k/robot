import base64
import json
import logging
import math
import os
import subprocess
import tempfile
import threading
import urllib.error
import urllib.request
import wave
from pathlib import Path

import numpy as np

try:
    import cv2
    HAS_CV2 = True
except ImportError:
    cv2 = None
    HAS_CV2 = False

import face_greet
import speech
import config

logger = logging.getLogger(__name__)

ENV_FILE = config.ENV_FILE
CAPTURE_DEVICE = config.ALSA_CAPTURE_DEVICE
GEMINI_MODEL = config.GEMINI_MODEL

_qa_lock = threading.Lock()
_busy_until = 0.0


def is_busy():
    import time as _t
    return _qa_lock.locked() or _t.monotonic() < _busy_until


def _load_api_key():
    return config.get_setting("GEMINI_API_KEY", "", env_file=ENV_FILE) or ""


def _redact_secret(text, secret):
    if not secret:
        return str(text)
    return str(text).replace(secret, "***")


def validate_duration(raw_duration) -> int:
    """Overí dĺžku nahrávania v sekundách (celé číslo v rozsahu VOICE_MIN_DURATION..VOICE_MAX_DURATION)."""
    if raw_duration is None or isinstance(raw_duration, bool):
        raise ValueError("Dĺžka nahrávania musí byť celé číslo.")

    if isinstance(raw_duration, int):
        dur = raw_duration
    elif isinstance(raw_duration, float):
        if not math.isfinite(raw_duration) or not raw_duration.is_integer():
            raise ValueError("Dĺžka nahrávania musí byť celé číslo.")
        dur = int(raw_duration)
    elif isinstance(raw_duration, str):
        stripped = raw_duration.strip()
        if not stripped:
            raise ValueError("Dĺžka nahrávania musí byť celé číslo.")
        try:
            dur = int(stripped)
        except ValueError:
            try:
                parsed = float(stripped)
            except ValueError:
                raise ValueError("Dĺžka nahrávania musí byť celé číslo.") from None
            if not math.isfinite(parsed) or not parsed.is_integer():
                raise ValueError("Dĺžka nahrávania musí byť celé číslo.")
            dur = int(parsed)
    else:
        raise ValueError("Dĺžka nahrávania musí byť celé číslo.")

    if dur < config.VOICE_MIN_DURATION or dur > config.VOICE_MAX_DURATION:
        raise ValueError(
            f"Dĺžka nahrávania musí byť od {config.VOICE_MIN_DURATION} do {config.VOICE_MAX_DURATION} sekúnd."
        )
    return dur


def record_audio_16k_wav(duration=config.VOICE_DEFAULT_DURATION):
    """Nahrá zvuk z I2S mikrofónu SPH0645, odstráni DC posun, zosilní a prevedie na 16kHz Mono WAV."""
    dur = validate_duration(duration)
    temp_dir = config.get_temp_dir()
    raw_path = None
    out_path = None
    try:
        with tempfile.NamedTemporaryFile(suffix=".wav", dir=temp_dir, delete=False) as f1:
            raw_path = f1.name
        with tempfile.NamedTemporaryFile(suffix=".wav", dir=temp_dir, delete=False) as f2:
            out_path = f2.name

        res = subprocess.run(
            [
                "arecord", "-D", CAPTURE_DEVICE,
                "-f", "S32_LE", "-r", "48000", "-c", "2",
                "-d", str(dur), raw_path,
            ],
            capture_output=True,
            text=True,
            timeout=dur + 8,
        )
        if res.returncode != 0:
            raise RuntimeError(f"arecord zlyhal: {res.stderr.strip()}")

        with wave.open(raw_path, "rb") as wf:
            raw_frames = wf.readframes(wf.getnframes())

        samples = np.frombuffer(raw_frames, dtype=np.int32)
        left = samples[0::2].astype(np.float64)
        # Preskočíme úvodné ~0.2s kvôli štartovaciemu lupnutiu
        skip = min(len(left) // 5, 9600)
        left = left[skip:]
        if len(left) < 4800:
            raise RuntimeError("Nahrávka je príliš krátka.")

        # Odstránenie DC posunu a priemerovanie 48kHz -> 16kHz
        left = left - np.mean(left)
        n16 = (len(left) // 3) * 3
        mono16 = left[:n16].reshape(-1, 3).mean(axis=1)

        # Robustné zosilnenie podľa 99.5 percentilu (aby krátky prask neznížil hlasitosť)
        ref = float(np.percentile(np.abs(mono16), 99.5)) or 1.0
        gain = min(28000.0 / ref, 28000.0 / (float(np.max(np.abs(mono16))) * 0.25 + 1.0))
        pcm16 = np.clip(mono16 * gain, -32767.0, 32767.0).astype(np.int16)

        with wave.open(out_path, "wb") as out:
            out.setnchannels(1)
            out.setsampwidth(2)
            out.setframerate(16000)
            out.writeframes(pcm16.tobytes())

        return Path(out_path).read_bytes()
    finally:
        for p in (raw_path, out_path):
            if p and os.path.exists(p):
                try:
                    os.remove(p)
                except Exception:
                    pass


def ask_gemini(wav_bytes, jpeg_bytes=None, person_name=None):
    """Pošle audio otázku (a voliteľne fotku + meno dieťaťa) do Gemini API."""
    api_key = _load_api_key()
    if not api_key:
        return None, f"Chýba GEMINI_API_KEY v {ENV_FILE}"

    if person_name:
        intro = (
            f"Práve pred kamerou vidíš dieťa menom {person_name}. "
            f"Oslov ho milo menom ({person_name}) hneď na začiatku odpovede. "
        )
    else:
        intro = ""

    prompt = (
        "Si milý, priateľský detský robot a odpovedáš po slovensky. "
        + intro
        + "Vypočuj si audio nahrávku (a ak je priložená fotka, môžeš ju využiť, keď sa otázka týka toho, čo vidíš). "
        "Odpovedz krátko (1 až 3 jednoduché vety), zrozumiteľne pre deti, bez hviezdičiek, bez markdownu a bez emoji. "
        "Ak v nahrávke nie je žiadna zrozumiteľná reč alebo je len ticho, povedz po slovensky, že si otázku dobre nepočul a nech ju zopakuje."
    )

    parts = [
        {"text": prompt},
        {
            "inline_data": {
                "mime_type": "audio/wav",
                "data": base64.b64encode(wav_bytes).decode("ascii"),
            }
        },
    ]
    if jpeg_bytes:
        parts.append(
            {
                "inline_data": {
                    "mime_type": "image/jpeg",
                    "data": base64.b64encode(jpeg_bytes).decode("ascii"),
                }
            }
        )

    payload = {
        "contents": [{"parts": parts}],
        "generationConfig": {
            "temperature": 0.6,
            "maxOutputTokens": 1024,
            "thinkingConfig": {"thinkingBudget": 0},
        },
    }

    url = f"https://generativelanguage.googleapis.com/v1beta/models/{GEMINI_MODEL}:generateContent"
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            "x-goog-api-key": api_key,
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=25) as resp:
            body = json.loads(resp.read().decode("utf-8"))
        candidates = body.get("candidates") or []
        if not candidates:
            return None, "Gemini nevrátilo žiadnu odpoveď."
        out_parts = candidates[0].get("content", {}).get("parts", [])
        text = " ".join(p.get("text", "") for p in out_parts).strip()
        text = text.replace("*", "").replace("#", "").strip()
        if not text:
            return None, "Odpoveď bola prázdna."
        return text, None
    except urllib.error.HTTPError as e:
        err_body = _redact_secret(e.read().decode("utf-8", errors="replace")[:300], api_key)
        logger.error(f"Gemini HTTP {e.code}: {err_body}")
        return None, f"Chyba Gemini API ({e.code})."
    except Exception as e:
        safe_err = _redact_secret(e, api_key)
        logger.error(f"Chyba Gemini API: {safe_err}")
        return None, f"Chyba pri volaní Gemini: {safe_err}"


def listen_and_answer(duration=config.VOICE_DEFAULT_DURATION, jpeg_bytes=None, frame_bgr=None):
    """Nahrá otázku, rozpozná tvár, spýta sa Gemini a odpoveď prečíta cez Piper TTS."""
    dur = validate_duration(duration)
    if not _qa_lock.acquire(blocking=False):
        return False, None, None, "Robot už práve počúva alebo odpovedá."

    try:
        if not _load_api_key():
            return False, None, None, f"Najprv nastav GEMINI_API_KEY v {ENV_FILE}."

        import time as _t
        global _busy_until
        _busy_until = _t.monotonic() + dur + 20.0

        face_input = frame_bgr if frame_bgr is not None else jpeg_bytes
        person_name, score = face_greet.identify_name(face_input)
        if person_name:
            # Nech sa hneď nato nezopakuje automatický pozdrav
            face_greet.mark_greeted(person_name)
        logger.info(f"Počúvam otázku ({dur}s)... Rozpoznaná tvár: {person_name} ({score:.2f})")

        gemini_jpeg = jpeg_bytes
        if gemini_jpeg is None and frame_bgr is not None and HAS_CV2:
            ok_enc, buf = cv2.imencode(".jpg", frame_bgr, [cv2.IMWRITE_JPEG_QUALITY, 70])
            if ok_enc:
                gemini_jpeg = buf.tobytes()

        wav_bytes = record_audio_16k_wav(duration=dur)
        answer, err = ask_gemini(wav_bytes, jpeg_bytes=gemini_jpeg, person_name=person_name)
        if err:
            _busy_until = _t.monotonic() + 2.0
            return False, person_name, None, err

        logger.info(f"Gemini odpoveď ({person_name}): {answer}")
        # Pauzneme automatické pozdravy, kým robot odpoveď dohovorí
        _busy_until = _t.monotonic() + max(8.0, len(answer) * 0.09)
        speech.speak_async(answer)
        return True, person_name, answer, "OK"
    except Exception as e:
        logger.error(f"Chyba v listen_and_answer: {e}")
        return False, None, None, str(e)
    finally:
        _qa_lock.release()
