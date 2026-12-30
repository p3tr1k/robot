# Gemini AI System Instructions for Robot Project (`butter-robot`)

> **Záväzné pravidlá:** Pred akoukoľvek prácou sa riaď [AGENTS.md](file:///home/petos/Developement/robot/AGENTS.md):
> - Jediný zdroj pravdy je GitHub (`origin/main`) a workflow je striktne `ThinkPad -> GitHub -> RPi`.
> - Architektúra práce: Orchestrátor + špecializovaní subagenti; cyklus `make test` -> review -> commit -> `make deploy`.
> - **Zákaz ostrých pohybových príkazov** (`POST /command/*` vrátane `/command/arm_stop`, `POST /release_servos` a pod.) na RPi bez výslovného súhlasu používateľa.
> - **Nikdy nečítaj ani nevypisuj obsah `/home/robot/robot/.env`.**
> - Jediným zdrojom pravdy pre piny, PCA9685 kanály, pulzy a dorazy je [config.py](file:///home/petos/Developement/robot/config.py).

## Aktuálna hardvérová mapa a dorazy (podľa `config.py`)

### Kolesá, ultrazvuk a displej
- **Kolesá (`motors.py`):** BCM `23` (`l_in1`), `16` (`l_in2`), `27` (`r_in3`), `22` (`r_in4`), `500 Hz` PWM, `0.5 s` dead-man watchdog, prerušiteľný soft-start, `stop_if_forward()`.
- **Ultrazvuk HY-SRF05 (`ultrasonic.py`):** `TRIG = 5`, `ECHO = 6` (odporový delič `1 kΩ + 2 kΩ`), timeout `0.03 s`, minimálny akustický odstup `>= 60 ms`, poll v pozadí `0.08 s`, max vek cache `0.5 s`, lokálna brzda pre `forward`: `OBSTACLE_STOP_CM = 18` (0/off vypne).
- **3,5" SPI TFT displej (`display.py`):** `DC = 24`, `RST = 25`, `SPI0.0` (32 MHz, 480×320), `writebytes2`, 30 s cache LAN IP (`DISPLAY_IP_CACHE_TTL = 30.0`), funkcia svietidla cez `POST /toggle_light`.

### PCA9685 servá (16 kanálov)
| Kĺb / os | Kanál | Rozsah (`SERVO_LIMITS`) | Predvolený uhol | Poznámka |
| :--- | :---: | :---: | :---: | :--- |
| `PAN_CHANNEL` | `0` | `45°–155°` | `100°` | kamera doľava/doprava |
| `TILT_CHANNEL` | `1` | `50°–140°` | `130°` | kamera hore/dole |
| `ROTATE_CHANNEL` | `8` | `90°–155°` | `120°` | pulz `800–2550 µs` |
| `SHOULDER_A` | `10` | `10°–130°` | `10°` | gravitačný odhad pri uvoľnení: `130°` (vpred) alebo `10°` (vzad) |
| `SHOULDER_B` | `11` | `50°–170°` | `170°` | inverzný pár k `SHOULDER_A` (`180 - angle`) |
| `ELBOW_CHANNEL` | `12` | `30°–180°` | `180°` | MG996R je blízko stall torque už s prázdnym zápästím/gripperom – pred dvíhaním záťaže treba mechanické odľahčenie |
| `WRIST_CHANNEL` | `13` | `0°–180°` | `40°` | ochrana displeja: `WRIST_DISPLAY_SAFE_MAX = 40°` v zóne `SHOULDER_A 30°–125°` |
| `GRIP_CHANNEL` | `15` | `80°–145°` | `120°` | pulz `500–2500 µs`, krok `GRIP_STEP = 5` |

### Napájanie a kamera
- **Kamera:** Raspberry Pi Camera Module 3 Wide (CSI, `640×480`), `picamera2` s fallbackom na OpenCV `VideoCapture`.
- **Napájanie (`hardware_lock`):** PCA9685 a DC motory zdieľajú napájanie. Nikdy nespúšťať kolesá a servá súčasne – všetko ide cez `hardware_lock` v `app.py`.

### Audio & AI
- **Reč (`speech.py`):** Bluetooth reproduktor (predvolene `BT_SPEAKER_MAC = 28:37:13:57:E4:2E`, HUAWEI CM510) + autoconnect s backoffom + lokálny Piper TTS (`piper/sk_SK-lili-medium.onnx`).
- **Tváre (`face_greet.py`):** OpenCV YuNet (`face_detection_yunet_2023mar.onnx`) + SFace (`face_recognition_sface_2021dec.onnx`), známe mená `["Sofinka", "Adamko"]`, cosine threshold `0.363`, cooldown pozdravu `90 s`.
- **Hlasové Q&A (`voice_qa.py`):** I2S mikrofón SPH0645 (`ALSA_CAPTURE_DEVICE = plughw:1,0`), dĺžka nahrávania `2–10 s` (predvolene `5 s`), Gemini API (`GEMINI_MODEL = gemini-3-flash-preview`) s hlavičkou `x-goog-api-key` (nikdy `?key=` v URL).

## Aktuálne softvérové pravidlá
- **Životný cyklus (`app.py`):** `create_app()` vytvára Flask aplikáciu bez dotyku hardvéru; `start_hardware()` / `stop_hardware()` riadia vlákna a uvoľnenie zdrojov na `SIGTERM` (`atexit`).
- **Plynulý server-side jog loop (`arm.py`):** `MANUAL_STEP = 1°`, `MANUAL_STEP_DELAY = 0.025 s`, `MANUAL_JOG_WATCHDOG = 0.25 s`, zastavenie cez `POST /command/arm_stop`.
- **Bezpečná jazda:** jazda sa blokuje s HTTP `409 arm_not_parked`, ak rameno nie je zaparkované (`SHOULDER_A <= 20°`, `ELBOW >= 175°`, `ROTATE` v tolerancii `±3°` od `120°`); `forward` sa blokuje s `409 obstacle_ahead`, ak je prekážka `< OBSTACLE_STOP_CM`.
- **Prerušiteľný `park_arm()`:** sekvencia parkovania (`WRIST -> 40°`, `SHOULDER -> 75°`, `ROTATE -> 120°`, `ELBOW -> 180°`, `SHOULDER -> 10°`, uvoľnenie serv) je neblokujúco prerušiteľná cez `/command/stop` alebo `/release_servos`.
- **Web UI (`templates/index.html`):** mobilný landscape Gamepad využívajúci Pointer Events a async fetch bez hromadenia požiadaviek.
- **Autentifikácia:** voliteľný `ROBOT_API_TOKEN` chráni `/shutdown`, `/speak`, `/faces/capture` a `/voice/ask` cez hlavičku `X-Robot-Token`.
- **RPi Python prostredie:** `.venv` má zachované `include-system-site-packages = true` (kvôli systémovým apt balíkom `picamera2`, `cv2`, `gpiozero`, `lgpio`, `spidev`). `robot-web.service` spúšťa priamo `/home/robot/robot/.venv/bin/python /home/robot/robot/app.py`.
