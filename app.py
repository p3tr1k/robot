import atexit
from functools import wraps
import hmac
import logging
import random
import signal
import subprocess
import threading
import time

from flask import Blueprint, Flask, Response, jsonify, render_template, request

try:
    from picamera2 import Picamera2
    HAS_PICAMERA = True
except ImportError:
    Picamera2 = None
    HAS_PICAMERA = False

HAS_NUMPY = False
try:
    import cv2
    import numpy as np
    HAS_CV2 = True
    HAS_NUMPY = True
except ImportError:
    HAS_CV2 = False
    HAS_NUMPY = False

import config
import arm
import motors
import ultrasonic
import display
import speech
import face_greet
import voice_qa

logger = logging.getLogger(__name__)

# Blueprint s routami; Flask aplikáciu vytvára create_app() (bez dotyku hardvéru).
bp = Blueprint("robot", __name__)

# Globálny zámok a cache pre snímky
frame_lock = threading.Lock()
hardware_lock = threading.Lock() # Zámok na prevenciu súbežného behu motorov a serv
latest_frame = None
latest_raw_frame = None

# Kamera (inicializuje ju start_hardware)
picam2 = None
cap = None
use_opencv_cam = False

# Životný cyklus hardvéru a vlákien
_stop_event = threading.Event()
_lifecycle_lock = threading.RLock()
_hardware_started = False
_threads = []


# --------------------------------------------------------------------------- #
# Kamera a pomocné funkcie
# --------------------------------------------------------------------------- #

def _init_camera():
    global picam2, cap, use_opencv_cam
    picam2 = None
    cap = None
    use_opencv_cam = False

    if not HAS_PICAMERA:
        logger.warning("Picamera2 nie je k dispozícii.")
    if not HAS_CV2:
        logger.warning("OpenCV (cv2) alebo NumPy nie je k dispozícii.")

    width, height = config.CAMERA_SIZE

    if HAS_PICAMERA:
        try:
            picam2 = Picamera2()
            camera_config = picam2.create_video_configuration(main={"size": (width, height)})
            picam2.configure(camera_config)
            picam2.start()
            logger.info("Kamera úspešne spustená cez Picamera2.")
        except Exception as e:
            logger.warning(f"Zlyhanie Picamera2: {e}. Skúšam OpenCV...")
            picam2 = None

    if picam2 is None and HAS_CV2:
        try:
            cap = cv2.VideoCapture(0)
            # Nastavenie rozlíšenia pre konzistentnosť a rýchlosť
            cap.set(cv2.CAP_PROP_FRAME_WIDTH, width)
            cap.set(cv2.CAP_PROP_FRAME_HEIGHT, height)
            if cap.isOpened():
                use_opencv_cam = True
                logger.info("Kamera úspešne spustená cez OpenCV (VideoCapture).")
            else:
                logger.error("Nepodarilo sa otvoriť kameru cez OpenCV.")
                cap = None
        except Exception as e:
            logger.error(f"Zlyhanie OpenCV kamery: {e}")
            cap = None

    if picam2 is None and not use_opencv_cam:
        logger.warning("Spúšťam bez aktívnej kamery (žiadna kamera nebola detegovaná).")


def _release_camera():
    global picam2, cap, use_opencv_cam, latest_raw_frame
    cam, picam2 = picam2, None
    capture, cap = cap, None
    use_opencv_cam = False
    with frame_lock:
        latest_raw_frame = None
    if cam:
        try:
            cam.stop()
        except Exception as e:
            logger.error(f"Chyba pri zastavení Picamera2: {e}")
        try:
            cam.close()
        except Exception as e:
            logger.error(f"Chyba pri uvoľnení Picamera2: {e}")
    if capture:
        try:
            capture.release()
        except Exception as e:
            logger.error(f"Chyba pri uvoľnení OpenCV kamery: {e}")


def generate_placeholder_frame(message="Kamera offline"):
    if not HAS_CV2 or not HAS_NUMPY:
        return None
    try:
        # Vytvorí čierny obrázok v rozlíšení kamery
        width, height = config.CAMERA_SIZE
        img = np.zeros((height, width, 3), dtype=np.uint8)
        font = cv2.FONT_HERSHEY_SIMPLEX
        text_size = cv2.getTextSize(message, font, 0.8, 2)[0]
        text_x = (img.shape[1] - text_size[0]) // 2
        text_y = (img.shape[0] + text_size[1]) // 2
        cv2.putText(img, message, (text_x, text_y), font, 0.8, (255, 255, 255), 2, cv2.LINE_AA)
        _, buffer = cv2.imencode('.jpg', img, [cv2.IMWRITE_JPEG_QUALITY, 70])
        return buffer.tobytes()
    except Exception as e:
        logger.error(f"Chyba pri generovaní placeholderu: {e}")
        return None


def capture_frames():
    global latest_frame, latest_raw_frame
    if not HAS_CV2:
        return
    if not picam2 and not use_opencv_cam:
        # Ak nie je kamera, vygenerujeme statický placeholder raz na začiatku
        placeholder = generate_placeholder_frame("Kamera offline")
        if placeholder:
            with frame_lock:
                latest_frame = placeholder
                latest_raw_frame = None
        return

    while not _stop_event.is_set():
        try:
            cam = picam2
            capture = cap
            if cam:
                frame = cam.capture_array()
                frame = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
            elif use_opencv_cam and capture:
                ret, frame = capture.read()
                if not ret:
                    logger.warning("Nepodarilo sa načítať snímku z OpenCV kamery.")
                    _stop_event.wait(0.1)
                    continue
            else:
                break

            _, buffer = cv2.imencode('.jpg', frame, [cv2.IMWRITE_JPEG_QUALITY, 70])
            with frame_lock:
                latest_raw_frame = frame.copy()
                latest_frame = buffer.tobytes()
            _stop_event.wait(0.03)
        except Exception as e:
            logger.error(f"Chyba pri snímaní: {e}")
            _stop_event.wait(0.5) # Krátky sleep pred ďalším pokusom


def _display_loop():
    last_dist = None
    look_x, look_y = 0, 0
    next_look = time.monotonic() + 2.5
    next_blink = time.monotonic() + 4.0

    while not _stop_event.is_set():
        try:
            if not display.is_light_on():
                now = time.monotonic()
                dist = ultrasonic.get_distance_cm()
                dist_changed = last_dist is None or (dist is not None and abs(dist - last_dist) >= 1.5)

                if now >= next_blink:
                    display.show_face(distance_cm=dist, look_x=look_x, look_y=look_y, blink=True)
                    _stop_event.wait(0.15)
                    display.show_face(distance_cm=dist, look_x=look_x, look_y=look_y, blink=False)
                    last_dist = dist
                    next_blink = time.monotonic() + random.uniform(3.0, 6.0)
                elif now >= next_look:
                    look_x, look_y = random.choice([(-18, 0), (18, 0), (0, 0), (-14, -6), (14, -6), (0, 0)])
                    display.show_face(distance_cm=dist, look_x=look_x, look_y=look_y, blink=False)
                    last_dist = dist
                    next_look = now + random.uniform(2.0, 4.0)
                elif dist_changed:
                    display.show_face(distance_cm=dist, look_x=look_x, look_y=look_y, blink=False)
                    last_dist = dist
        except Exception as e:
            logger.error(f"Chyba pri aktualizácii displeja: {e}")
        _stop_event.wait(0.35)


def _face_loop():
    while not _stop_event.is_set():
        try:
            with frame_lock:
                raw_frame = latest_raw_frame
                frame_bytes = latest_frame
            frame_input = raw_frame if raw_frame is not None else frame_bytes
            if frame_input is not None and not voice_qa.is_busy():
                face_greet.process_frame(frame_input)
        except Exception as e:
            logger.error(f"Chyba pri rozoznávaní tvárí: {e}")
        _stop_event.wait(1.2)


def generate_frames():
    while not _stop_event.is_set():
        with frame_lock:
            frame_to_send = latest_frame

        if frame_to_send:
            yield (b'--frame\r\n'
                   b'Content-Type: image/jpeg\r\n\r\n' + frame_to_send + b'\r\n')
            time.sleep(0.04)
        else:
            # Ak snímka ešte nie je k dispozícii, vygenerujeme placeholder
            placeholder = generate_placeholder_frame("Nacitavam kameru...")
            if placeholder:
                yield (b'--frame\r\n'
                       b'Content-Type: image/jpeg\r\n\r\n' + placeholder + b'\r\n')
            time.sleep(0.1)


# --------------------------------------------------------------------------- #
# Životný cyklus hardvéru
# --------------------------------------------------------------------------- #

def _start_thread(target, name):
    thread = threading.Thread(target=target, daemon=True, name=name)
    thread.start()
    _threads.append(thread)
    return thread


def start_hardware():
    """Inicializuje kameru, periférie a spustí vlákna na pozadí (idempotentné)."""
    global _hardware_started
    with _lifecycle_lock:
        if _hardware_started:
            return
        _stop_event.clear()
        _hardware_started = True
        try:
            _init_camera()
            motors.initialize_motors()
            arm.initialize_arm()
            ultrasonic.set_obstacle_callback(motors.stop_if_forward)
            ultrasonic.initialize_sensor()
            display.initialize_display()
            speech.start_bt_autoconnect()
            face_greet.initialize()

            _start_thread(capture_frames, "capture-frames")
            _start_thread(_display_loop, "display-loop")
            _start_thread(_face_loop, "face-loop")
        except Exception:
            logger.exception("Štart hardvéru zlyhal, uvoľňujem už spustené zdroje.")
            stop_hardware()
            raise


def _safe_call(label, func):
    try:
        func()
    except Exception:
        logger.exception(f"Chyba pri ukončení: {label}")


def stop_hardware():
    """Zastaví vlákna a uvoľní motory, servá, senzor, displej a kameru (idempotentné)."""
    global _hardware_started
    with _lifecycle_lock:
        if not _hardware_started:
            return
        logger.info("Spúšťam bezpečné ukončenie hardvéru...")
        _stop_event.set()
        _safe_call("Bluetooth autoconnect", speech.stop_bt_autoconnect)

        current = threading.current_thread()
        for thread in list(_threads):
            if thread is current:
                continue
            thread.join(timeout=config.SHUTDOWN_THREAD_JOIN_TIMEOUT)
            if thread.is_alive():
                logger.warning(f"Vlákno {thread.name} sa do limitu nezastavilo.")
        _threads.clear()

        _safe_call("motory", motors.cleanup)
        _safe_call("rameno", arm.cleanup)
        _safe_call("ultrazvuk", ultrasonic.cleanup)
        _safe_call("displej", display.cleanup)
        _safe_call("kamera", _release_camera)
        _hardware_started = False


def _handle_sigterm(signum, frame):
    """SIGTERM (napr. `systemctl restart`): ukonči hlavné vlákno -> finally -> stop_hardware()."""
    if _stop_event.is_set():
        return  # ukončenie už prebieha
    logger.info(f"Prijatý signál {signum}, ukončujem...")
    raise SystemExit(0)


def install_signal_handlers():
    signal.signal(signal.SIGTERM, _handle_sigterm)


# --------------------------------------------------------------------------- #
# Voliteľná ochrana citlivých endpointov tokenom
# --------------------------------------------------------------------------- #

def require_api_token(view_func):
    """Vyžaduje hlavičku X-Robot-Token, ak je config.ROBOT_API_TOKEN neprázdny."""
    @wraps(view_func)
    def wrapped(*args, **kwargs):
        expected = config.ROBOT_API_TOKEN or ""
        if not expected:
            return view_func(*args, **kwargs)
        provided = request.headers.get("X-Robot-Token", "")
        if not hmac.compare_digest(provided.encode("utf-8"), expected.encode("utf-8")):
            return jsonify({'status': 'error', 'message': 'Neplatný alebo chýbajúci prístupový token.'}), 401
        return view_func(*args, **kwargs)
    return wrapped


# --------------------------------------------------------------------------- #
# Routy
# --------------------------------------------------------------------------- #

@bp.route('/')
def index():
    return render_template('index.html')

@bp.route('/video_feed')
def video_feed():
    return Response(generate_frames(), mimetype='multipart/x-mixed-replace; boundary=frame')

@bp.route('/command/<action>', methods=['POST'])
def handle_command(action):
    try:
        # Mapovanie príkazov na funkcie (ponechané vnútri funkcie kvôli monkeypatchu v testoch)
        drive_commands = {
            'forward': motors.forward, 'backward': motors.backward,
            'left': motors.left, 'right': motors.right,
        }

        arm_step_commands = {
            'rotate_left': arm.rotate_left, 'rotate_right': arm.rotate_right,
            'arm_up': arm.arm_up, 'arm_down': arm.arm_down,
            'elbow_up': arm.elbow_up, 'elbow_down': arm.elbow_down,
            'wrist_up': arm.wrist_up, 'wrist_down': arm.wrist_down,
            'grip_open': arm.grip_open, 'grip_close': arm.grip_close,
            'cam_up': arm.cam_up, 'cam_down': arm.cam_down,
            'cam_left': arm.cam_left, 'cam_right': arm.cam_right,
            'cam_center': arm.cam_center,
        }

        if action == 'arm_stop':
            arm.stop_manual_move()
            return jsonify({"status": "success"}), 200

        if action == 'stop':
            arm.abort_park()
            arm.stop_manual_move()
            motors.stop()
            return jsonify({"status": "success"}), 200

        if action == 'park_arm':
            with hardware_lock:
                if not arm.try_begin_park():
                    return jsonify({"status": "busy", "message": "Parkovanie ramena už prebieha."}), 409
                try:
                    motors.stop()
                except Exception:
                    arm.cancel_prelocked_park()
                    raise
            result = arm.park_arm(_prelocked=True)
            if result == "aborted":
                return jsonify({"status": "aborted", "message": "Parkovanie ramena bolo prerušené."}), 200
            return jsonify({"status": "success"}), 200

        if action in drive_commands:
            data = request.get_json(silent=True) or {}
            raw_speed = data.get('speed', request.args.get('speed'))
            with hardware_lock:
                if arm.is_parking():
                    return jsonify({"status": "busy", "message": "Prebieha parkovanie ramena."}), 409
                if not arm.is_parked():
                    return jsonify({"status": "arm_not_parked", "message": "Rameno nie je zaparkované. Najprv ho zaparkuj."}), 409
                if action == 'forward' and ultrasonic.is_forward_blocked():
                    motors.stop_if_forward()
                    return jsonify({
                        "status": "obstacle_ahead",
                        "message": "Prekážka pred robotom.",
                        "distance_cm": ultrasonic.get_distance_cm(),
                    }), 409
                arm.release_servos_if_active()
                if raw_speed is None:
                    drive_commands[action]()
                else:
                    drive_commands[action](raw_speed)
            return jsonify({"status": "success"}), 200

        if action in arm_step_commands:
            with hardware_lock:
                if arm.is_parking():
                    return jsonify({"status": "busy", "message": "Prebieha parkovanie ramena."}), 409
                motors.stop()
                arm_step_commands[action]()
            return jsonify({"status": "success"}), 200

        return jsonify({"status": "error", "message": "Neznámy príkaz"}), 400
    except Exception as e:
        logger.error(f"Chyba pri príkaze {action}: {e}")
        return jsonify({"status": "error", "message": str(e)}), 500


@bp.route('/distance', methods=['GET'])
def get_distance():
    dist = ultrasonic.get_distance_cm()
    return jsonify({'distance_cm': dist}), 200


@bp.route('/toggle_light', methods=['POST'])
def toggle_light_endpoint():
    dist = ultrasonic.get_distance_cm()
    state = display.toggle_light(distance_cm=dist)
    return jsonify({'status': 'success', 'light_on': state}), 200


def _perform_shutdown():
    try:
        stop_hardware()
    except Exception as e:
        logger.error(f"Chyba pri cleanup pred vypnutím: {e}")
    subprocess.run(["sudo", "/usr/sbin/shutdown", "-h", "now"], check=False)


@bp.route('/shutdown', methods=['POST'])
@require_api_token
def shutdown_robot():
    logger.info("Požiadavka na vypnutie robota z webového rozhrania.")
    threading.Timer(0.4, _perform_shutdown).start()
    return jsonify({'status': 'success', 'message': 'Vypínam robota...'}), 200


@bp.route('/speak', methods=['POST'])
@require_api_token
def speak_endpoint():
    raw_data = request.get_json(silent=True)
    if raw_data is None:
        data = {}
    elif isinstance(raw_data, dict):
        data = raw_data
    else:
        return jsonify({'status': 'error', 'message': 'Neplatný JSON objekt.'}), 400
    try:
        text, volume = speech.validate_speak_request(
            data.get('text'),
            volume=data.get('volume', speech.DEFAULT_VOLUME),
        )
    except ValueError as e:
        return jsonify({'status': 'error', 'message': str(e)}), 400
    speech.speak_async(text, volume=volume)
    return jsonify({'status': 'success'}), 200


@bp.route('/faces/status', methods=['GET'])
def faces_status():
    return jsonify({'counts': face_greet.get_counts()}), 200


@bp.route('/faces/capture', methods=['POST'])
@require_api_token
def faces_capture():
    raw_data = request.get_json(silent=True)
    data = raw_data if isinstance(raw_data, dict) else {}
    name = data.get('name', '')
    with frame_lock:
        raw_frame = latest_raw_frame
        frame_bytes = latest_frame
    frame_input = raw_frame if raw_frame is not None else frame_bytes
    ok, message, counts = face_greet.save_face_photo(name, frame_input)
    return jsonify({'status': 'success' if ok else 'error', 'message': message, 'counts': counts}), (200 if ok else 400)


@bp.route('/voice/ask', methods=['POST'])
@require_api_token
def voice_ask():
    raw_data = request.get_json(silent=True)
    if raw_data is None:
        data = {}
    elif isinstance(raw_data, dict):
        data = raw_data
    else:
        return jsonify({'status': 'error', 'message': 'Neplatný JSON objekt.'}), 400
    try:
        duration = voice_qa.validate_duration(data.get('duration', config.VOICE_DEFAULT_DURATION))
    except ValueError as e:
        return jsonify({'status': 'error', 'message': str(e)}), 400
    with frame_lock:
        raw_frame = latest_raw_frame
        frame_bytes = latest_frame
    ok, person, answer, message = voice_qa.listen_and_answer(
        duration=duration,
        jpeg_bytes=frame_bytes,
        frame_bgr=raw_frame,
    )
    return jsonify({
        'status': 'success' if ok else 'error',
        'person': person,
        'answer': answer,
        'message': message,
    }), (200 if ok else 400)

@bp.route('/release_servos', methods=['POST'])
def release_servos():
    try:
        arm.abort_park()
        arm.release_servos()
        return jsonify({'status': 'success'}), 200
    except Exception as e:
        logger.error(f"Chyba pri uvoľnení serv: {e}")
        return jsonify({'status': 'error', 'message': str(e)}), 500


# --------------------------------------------------------------------------- #
# Vstupné body
# --------------------------------------------------------------------------- #

def create_app():
    """Vytvorí Flask aplikáciu. Nedotýka sa hardvéru ani nespúšťa vlákna."""
    flask_app = Flask(__name__)
    flask_app.register_blueprint(bp)
    return flask_app


def main():
    logging.basicConfig(level=logging.INFO, format='%(asctime)s - %(levelname)s - %(message)s')
    flask_app = create_app()
    install_signal_handlers()
    atexit.register(stop_hardware)
    try:
        start_hardware()
        # Na Trixie odporúčam vypnúť debug mód, ak nie je nevyhnutný
        flask_app.run(host=config.HTTP_HOST, port=config.HTTP_PORT, debug=False, threaded=True)
    finally:
        stop_hardware()


if __name__ == '__main__':
    main()
