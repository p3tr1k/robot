# /// script
# dependencies = [
#   "opencv-python",
#   "numpy",
# ]
# ///

import logging
import os
import random
import threading
import time
from pathlib import Path

try:
    import cv2
    import numpy as np
    HAS_CV2 = True
except ImportError:
    HAS_CV2 = False

import speech

logger = logging.getLogger(__name__)

BASE_DIR = Path("/home/robot/robot")
MODELS_DIR = BASE_DIR / "models"
FACES_DIR = BASE_DIR / "faces"

DETECTOR_MODEL = str(MODELS_DIR / "face_detection_yunet_2023mar.onnx")
RECOGNIZER_MODEL = str(MODELS_DIR / "face_recognition_sface_2021dec.onnx")

KNOWN_NAMES = ["Sofinka", "Adamko"]
GREETINGS = {
    "Sofinka": [
        "Ahoj Sofinka!",
        "Čau Sofia! Rád ťa vidím!",
        "Ahoj Sofinka, ako sa máš?",
    ],
    "Adamko": [
        "Ahoj Adamko!",
        "Čau Adam! Rád ťa vidím!",
        "Ahoj Adamko, ako sa máš?",
    ],
}

COSINE_THRESHOLD = 0.363
GREET_COOLDOWN = 90.0  # sekúnd medzi pozdravmi tej istej osoby

_lock = threading.RLock()
_detector = None
_recognizer = None
_known_embeddings = {}  # {name: [feature_vec, ...]}
_last_greeted = {}      # {name: monotonic_ts}
_initialized = False


def initialize():
    global _detector, _recognizer, _initialized
    with _lock:
        if _initialized:
            return True
        if not HAS_CV2:
            logger.warning("OpenCV nie je dostupné pre rozoznávanie tvárí.")
            return False
        if not os.path.exists(DETECTOR_MODEL) or not os.path.exists(RECOGNIZER_MODEL):
            logger.warning("Modely YuNet/SFace chýbajú v /home/robot/robot/models.")
            return False
        try:
            _detector = cv2.FaceDetectorYN.create(DETECTOR_MODEL, "", (640, 480), 0.75, 0.3, 5000)
            _recognizer = cv2.FaceRecognizerSF.create(RECOGNIZER_MODEL, "")
            for name in KNOWN_NAMES:
                (FACES_DIR / name).mkdir(parents=True, exist_ok=True)
            _initialized = True
            reload_faces()
            logger.info("Rozoznávanie tvárí (YuNet + SFace) inicializované.")
            return True
        except Exception as e:
            logger.error(f"Chyba pri inicializácii face_greet: {e}")
            return False


def _extract_feature(img_bgr):
    """Vráti feature vektor najväčšej tváre na obrázku alebo None."""
    h, w = img_bgr.shape[:2]
    _detector.setInputSize((w, h))
    _, faces = _detector.detect(img_bgr)
    if faces is None or len(faces) == 0:
        return None
    # Najväčšia tvár podľa plochy
    best = max(faces, key=lambda f: f[2] * f[3])
    aligned = _recognizer.alignCrop(img_bgr, best)
    feat = _recognizer.feature(aligned)
    return feat


def reload_faces():
    global _known_embeddings
    if not _initialized:
        return
    with _lock:
        db = {}
        for name in KNOWN_NAMES:
            person_dir = FACES_DIR / name
            person_dir.mkdir(parents=True, exist_ok=True)
            feats = []
            for img_path in sorted(person_dir.glob("*.jpg")):
                img = cv2.imread(str(img_path))
                if img is None:
                    continue
                feat = _extract_feature(img)
                if feat is not None:
                    feats.append(feat)
            db[name] = feats
        _known_embeddings = db
        logger.info("Načítané tváre: " + ", ".join(f"{k}={len(v)}" for k, v in db.items()))


def get_counts():
    counts = {}
    for name in KNOWN_NAMES:
        d = FACES_DIR / name
        counts[name] = len(list(d.glob("*.jpg"))) if d.exists() else 0
    return counts


def save_face_photo(name, jpeg_bytes):
    if name not in KNOWN_NAMES:
        return False, "Neznáme meno.", get_counts()
    if not _initialized and not initialize():
        return False, "Rozoznávanie tvárí nie je pripravené.", get_counts()
    if not jpeg_bytes:
        return False, "Kamera ešte neposlala snímku.", get_counts()

    arr = np.frombuffer(jpeg_bytes, dtype=np.uint8)
    img = cv2.imdecode(arr, cv2.IMREAD_COLOR)
    if img is None:
        return False, "Nepodarilo sa načítať fotku.", get_counts()

    with _lock:
        feat = _extract_feature(img)
        if feat is None:
            return False, "Nenašiel som žiadnu tvár. Pozri sa do kamery a skús znova.", get_counts()
        out_dir = FACES_DIR / name
        out_dir.mkdir(parents=True, exist_ok=True)
        out_file = out_dir / f"{int(time.time() * 1000)}.jpg"
        cv2.imwrite(str(out_file), img)
        _known_embeddings.setdefault(name, []).append(feat)
        counts = get_counts()
        return True, f"Fotka uložená pre {name} ({counts[name]} ks).", counts


def process_jpeg(jpeg_bytes):
    """Analyzuje snímku z kamery a pri rozpoznaní dieťaťa ho pozdraví menom."""
    if not _initialized or not jpeg_bytes:
        return None
    if not any(_known_embeddings.values()):
        return None

    arr = np.frombuffer(jpeg_bytes, dtype=np.uint8)
    img = cv2.imdecode(arr, cv2.IMREAD_COLOR)
    if img is None:
        return None

    with _lock:
        h, w = img.shape[:2]
        _detector.setInputSize((w, h))
        _, faces = _detector.detect(img)
        if faces is None or len(faces) == 0:
            return None

        now = time.monotonic()
        for face in faces:
            aligned = _recognizer.alignCrop(img, face)
            feat = _recognizer.feature(aligned)

            best_name = None
            best_score = -1.0
            for name, ref_list in _known_embeddings.items():
                for ref in ref_list:
                    score = float(_recognizer.match(feat, ref, cv2.FaceRecognizerSF_FR_COSINE))
                    if score > best_score:
                        best_score = score
                        best_name = name

            if best_name and best_score >= COSINE_THRESHOLD:
                last = _last_greeted.get(best_name, 0.0)
                if now - last >= GREET_COOLDOWN:
                    _last_greeted[best_name] = now
                    phrase = random.choice(GREETINGS.get(best_name, [f"Ahoj {best_name}!"]))
                    logger.info(f"Rozpoznaný {best_name} (score={best_score:.2f}) -> '{phrase}'")
                    speech.speak_async(phrase)
                    return best_name
    return None


def identify_name(jpeg_bytes):
    """Vráti (meno, score) najväčšej rozpoznanej tváre bez automatického pozdravu, alebo (None, 0.0)."""
    if not _initialized or not jpeg_bytes:
        return None, 0.0
    if not any(_known_embeddings.values()):
        return None, 0.0

    arr = np.frombuffer(jpeg_bytes, dtype=np.uint8)
    img = cv2.imdecode(arr, cv2.IMREAD_COLOR)
    if img is None:
        return None, 0.0

    with _lock:
        h, w = img.shape[:2]
        _detector.setInputSize((w, h))
        _, faces = _detector.detect(img)
        if faces is None or len(faces) == 0:
            return None, 0.0

        best_face = max(faces, key=lambda f: f[2] * f[3])
        aligned = _recognizer.alignCrop(img, best_face)
        feat = _recognizer.feature(aligned)

        best_name = None
        best_score = -1.0
        for name, ref_list in _known_embeddings.items():
            for ref in ref_list:
                score = float(_recognizer.match(feat, ref, cv2.FaceRecognizerSF_FR_COSINE))
                if score > best_score:
                    best_score = score
                    best_name = name

        if best_name and best_score >= COSINE_THRESHOLD:
            return best_name, best_score
    return None, 0.0


def mark_greeted(name):
    """Označí osobu ako práve pozdravenú, aby ju face_loop hneď znova nezdravil."""
    with _lock:
        _last_greeted[name] = time.monotonic()
