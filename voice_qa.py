# /// script
# dependencies = [
#   "numpy",
# ]
# ///

import base64
import json
import logging
import os
import subprocess
import tempfile
import threading
import urllib.error
import urllib.request
import wave
from pathlib import Path

import numpy as np

import face_greet
import speech

logger = logging.getLogger(__name__)

ENV_FILE = Path("/home/robot/robot/.env")
CAPTURE_DEVICE = "plughw:1,0"
GEMINI_MODEL = "gemini-3-flash-preview"

_qa_lock = threading.Lock()
_busy_until = 0.0


def is_busy():
    import time as _t
    return _qa_lock.locked() or _t.monotonic() < _busy_until


def _load_api_key():
    key = os.environ.get("GEMINI_API_KEY", "").strip()
    if key:
        return key
    if ENV_FILE.exists():
        for line in ENV_FILE.read_text().splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            if k.strip() == "GEMINI_API_KEY":
                return v.strip().strip('"').strip("'")
    return ""


def record_audio_16k_wav(duration=5):
    """Nahrá zvuk z I2S mikrofónu SPH0645, odstráni DC posun, zosilní a prevedie na 16kHz Mono WAV."""
    dur = max(2, min(10, int(round(duration))))
    raw_path = None
    out_path = None
    try:
        with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as f1:
            raw_path = f1.name
        with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as f2:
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
        return None, "Chýba GEMINI_API_KEY v /home/robot/robot/.env"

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

    url = f"https://generativelanguage.googleapis.com/v1beta/models/{GEMINI_MODEL}:generateContent?key={api_key}"
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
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
        err_body = e.read().decode("utf-8", errors="replace")[:300]
        logger.error(f"Gemini HTTP {e.code}: {err_body}")
        return None, f"Chyba Gemini API ({e.code})."
    except Exception as e:
        logger.error(f"Chyba Gemini API: {e}")
        return None, f"Chyba pri volaní Gemini: {e}"


def listen_and_answer(duration=5, jpeg_bytes=None):
    """Nahrá otázku, rozpozná tvár, spýta sa Gemini a odpoveď prečíta cez Piper TTS."""
    if not _qa_lock.acquire(blocking=False):
        return False, None, None, "Robot už práve počúva alebo odpovedá."

    try:
        if not _load_api_key():
            return False, None, None, "Najprv nastav GEMINI_API_KEY v /home/robot/robot/.env."

        import time as _t
        global _busy_until
        _busy_until = _t.monotonic() + duration + 20.0

        person_name, score = face_greet.identify_name(jpeg_bytes)
        if person_name:
            # Nech sa hneď nato nezopakuje automatický pozdrav
            face_greet.mark_greeted(person_name)
        logger.info(f"Počúvam otázku ({duration}s)... Rozpoznaná tvár: {person_name} ({score:.2f})")

        wav_bytes = record_audio_16k_wav(duration=duration)
        answer, err = ask_gemini(wav_bytes, jpeg_bytes=jpeg_bytes, person_name=person_name)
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
