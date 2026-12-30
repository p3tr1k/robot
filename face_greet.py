import logging
import os
import random
import threading
import time

try:
    import cv2
    import numpy as np
    HAS_CV2 = True
except ImportError:
    cv2 = None
    np = None
    HAS_CV2 = False

import speech
import config

logger = logging.getLogger(__name__)

BASE_DIR = config.BASE_DIR
MODELS_DIR = config.MODELS_DIR
FACES_DIR = config.FACES_DIR

DETECTOR_MODEL = str(config.FACE_DETECTOR_MODEL)
RECOGNIZER_MODEL = str(config.FACE_RECOGNIZER_MODEL)

KNOWN_NAMES = list(config.KNOWN_NAMES)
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

COSINE_THRESHOLD = config.FACE_COSINE_THRESHOLD
GREET_COOLDOWN = config.FACE_GREET_COOLDOWN  # sekúnd medzi pozdravmi tej istej osoby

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
            logger.warning(f"Modely YuNet/SFace chýbajú v {MODELS_DIR}.")
            return False
        try:
            _detector = cv2.FaceDetectorYN.create(DETECTOR_MODEL, "", config.CAMERA_SIZE, 0.75, 0.3, 5000)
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


def _to_bgr_image(frame_or_jpeg):
    """Prevedie raw BGR numpy pole alebo JPEG bajty na BGR obrázok (bez imdecode pre ndarray)."""
    if frame_or_jpeg is None:
        return None
    if HAS_CV2 and isinstance(frame_or_jpeg, np.ndarray):
        if frame_or_jpeg.ndim == 3 and frame_or_jpeg.shape[2] >= 3 and frame_or_jpeg.size > 0:
            return frame_or_jpeg[:, :, :3]
        return None
    if isinstance(frame_or_jpeg, (bytes, bytearray, memoryview)):
        if len(frame_or_jpeg) == 0 or not HAS_CV2:
            return None
        arr = np.frombuffer(frame_or_jpeg, dtype=np.uint8)
        return cv2.imdecode(arr, cv2.IMREAD_COLOR)
    return None


def _detect_faces_locked(img_bgr, largest_only=False) -> list:
    """Deteguje tváre na BGR obrázku pod _lock, zoradené zostupne podľa plochy."""
    h, w = img_bgr.shape[:2]
    _detector.setInputSize((w, h))
    _, faces = _detector.detect(img_bgr)
    if faces is None or len(faces) == 0:
        return []
    ordered = sorted(faces, key=lambda f: f[2] * f[3], reverse=True)
    return ordered[:1] if largest_only else ordered


def _face_to_feature_locked(img_bgr, face):
    aligned = _recognizer.alignCrop(img_bgr, face)
    return _recognizer.feature(aligned)


def _match_feature_locked(feat) -> tuple[str | None, float]:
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


def _extract_feature(img_bgr):
    """Vráti feature vektor najväčšej tváre na obrázku alebo None."""
    with _lock:
        faces = _detect_faces_locked(img_bgr, largest_only=True)
        if not faces:
            return None
        return _face_to_feature_locked(img_bgr, faces[0])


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


def save_face_photo(name, frame_or_jpeg):
    if name not in KNOWN_NAMES:
        return False, "Neznáme meno.", get_counts()
    if not _initialized and not initialize():
        return False, "Rozoznávanie tvárí nie je pripravené.", get_counts()
    if frame_or_jpeg is None:
        return False, "Kamera ešte neposlala snímku.", get_counts()

    img = _to_bgr_image(frame_or_jpeg)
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


def process_frame(frame_or_jpeg):
    """Analyzuje snímku z kamery (raw BGR ndarray alebo JPEG bytes) a pri rozpoznaní dieťaťa ho pozdraví."""
    if not _initialized or frame_or_jpeg is None:
        return None
    if not any(_known_embeddings.values()):
        return None

    img = _to_bgr_image(frame_or_jpeg)
    if img is None:
        return None

    with _lock:
        faces = _detect_faces_locked(img, largest_only=False)
        if not faces:
            return None

        now = time.monotonic()
        for face in faces:
            feat = _face_to_feature_locked(img, face)
            best_name, best_score = _match_feature_locked(feat)
            if best_name:
                last = _last_greeted.get(best_name, 0.0)
                if now - last >= GREET_COOLDOWN:
                    _last_greeted[best_name] = now
                    phrase = random.choice(GREETINGS.get(best_name, [f"Ahoj {best_name}!"]))
                    logger.info(f"Rozpoznaný {best_name} (score={best_score:.2f}) -> '{phrase}'")
                    speech.speak_async(phrase)
                    return best_name
    return None


process_jpeg = process_frame


def identify_name(frame_or_jpeg):
    """Vráti (meno, score) najväčšej rozpoznanej tváre bez automatického pozdravu, alebo (None, 0.0)."""
    if not _initialized or frame_or_jpeg is None:
        return None, 0.0
    if not any(_known_embeddings.values()):
        return None, 0.0

    img = _to_bgr_image(frame_or_jpeg)
    if img is None:
        return None, 0.0

    with _lock:
        faces = _detect_faces_locked(img, largest_only=True)
        if not faces:
            return None, 0.0
        feat = _face_to_feature_locked(img, faces[0])
        return _match_feature_locked(feat)


def mark_greeted(name):
    """Označí osobu ako práve pozdravenú, aby ju face_loop hneď znova nezdravil."""
    with _lock:
        _last_greeted[name] = time.monotonic()
