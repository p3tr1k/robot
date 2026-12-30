# butter-robot

Flask webové rozhranie a riadiaci softvér pre vlastného robota na Raspberry Pi 4 (Debian 13 / Trixie) s mobilným Gamepad UI, 6-osovým robotickým ramenom, Pan/Tilt kamerou, ultrazvukovým snímačom, 3,5" SPI TFT displejom, slovenskou syntézou reči, rozpoznávaním tvárí a hlasovým Q&A.

## Prehľad hardvéru
- **Mozog:** Raspberry Pi 4 (Debian 13 / Trixie)
- **Podvozok:** 2× DC motory cez duálny H-mostík (`gpiozero.PWMOutputDevice`, 500 Hz PWM)
- **Rameno a Pan/Tilt kamera:** PCA9685 16-kanálový I2C PWM driver (`adafruit-circuitpython-servokit`), MG996R servá na ramene
- **Kamera:** Raspberry Pi Camera Module 3 Wide (CSI cez `picamera2`, fallback cez OpenCV `VideoCapture`)
- **Ultrazvuk:** HY-SRF05 (ECHO cez odporový delič `1 kΩ + 2 kΩ` z 5 V na 3,3 V)
- **Displej:** 3,5" SPI TFT (480×320, animované oči, lokálna IP, vzdialenosť, svietidlo)
- **Audio & AI:**
  - Bluetooth reproduktor (napr. HUAWEI CM510) + lokálna slovenská syntéza reči **Piper TTS**
  - Rozpoznávanie tvárí cez OpenCV **YuNet + SFace**
  - I2S mikrofón **SPH0645** (`arecord`) + hlasové Q&A cez **Gemini API**

## Hardvérová mapa (`config.py`)

Jediným zdrojom pravdy pre všetky BCM GPIO piny, PCA9685 kanály, pulzné rozsahy a kalibrované fyzické dorazy je [config.py](file:///home/petos/Developement/robot/config.py). Tieto hodnoty sa nedajú prepísať cez `.env`.

### BCM GPIO a periférie
| Periféria | Piny / zbernica | Poznámka |
| :--- | :--- | :--- |
| DC motory (`MOTOR_PINS`) | `l_in1=23`, `l_in2=16`, `r_in3=27`, `r_in4=22` | 500 Hz PWM, `0.5 s` dead-man watchdog |
| Ultrazvuk HY-SRF05 | `TRIG=5`, `ECHO=6` | `>= 60 ms` odstup pulzov, cache max `0.5 s`, brzda `OBSTACLE_STOP_CM = 18` |
| 3,5" SPI displej | `DC=24`, `RST=25`, `SPI0.0` (32 MHz) | 480×320, `writebytes2`, 30 s cache LAN IP |

### PCA9685 kanály a `SERVO_LIMITS`
| Kĺb / os | Kanál | Pulz (µs) | Rozsah (`SERVO_LIMITS`) | Predvolený uhol |
| :--- | :---: | :---: | :---: | :---: |
| `PAN_CHANNEL` | `0` | `500–2500` | `45°–155°` | `100°` |
| `TILT_CHANNEL` | `1` | `500–2500` | `50°–140°` | `130°` |
| `ROTATE_CHANNEL` | `8` | `800–2550` | `90°–155°` | `120°` |
| `SHOULDER_A` | `10` | `500–2550` | `10°–130°` | `10°` |
| `SHOULDER_B` | `11` | `500–2550` | `50°–170°` | `170°` |
| `ELBOW_CHANNEL` | `12` | `500–2550` | `30°–180°` | `180°` |
| `WRIST_CHANNEL` | `13` | `500–2550` | `0°–180°` | `40°` |
| `GRIP_CHANNEL` | `15` | `500–2500` | `80°–145°` | `120°` |

## Architektúra modulov
- [config.py](file:///home/petos/Developement/robot/config.py): centrálna konfigurácia pinov, PCA9685 kanálov, limitov, ciest a načítanie `.env` / premenných prostredia.
- [app.py](file:///home/petos/Developement/robot/app.py): Flask blueprint (`create_app()`), životný cyklus hardvéru (`start_hardware()` / `stop_hardware()` na `SIGTERM`), `hardware_lock`, MJPEG stream (`/video_feed`), API endpointy a voliteľná ochrana `X-Robot-Token`.
- [arm.py](file:///home/petos/Developement/robot/arm.py): ovládanie 6-osového ramena a Pan/Tilt kamery, limity `SERVO_LIMITS`, plynulý server-side jog loop, ochrana displeja pred zápästím a prerušiteľný `park_arm()`.
- [motors.py](file:///home/petos/Developement/robot/motors.py): riadenie DC motorov s 500 Hz PWM, prerušiteľným soft-startom, `0.5 s` watchdogom a `stop_if_forward()`.
- [ultrasonic.py](file:///home/petos/Developement/robot/ultrasonic.py): meranie vzdialenosti z HY-SRF05 v pozadí s `>= 60 ms` akustickým odstupom, cache a callbackom na brzdenie prekážky.
- [display.py](file:///home/petos/Developement/robot/display.py): vykresľovanie animovaných očí, LAN IP, vzdialenosti a funkcia svietidla (`/toggle_light`) cez `spidev` (`writebytes2`).
- [speech.py](file:///home/petos/Developement/robot/speech.py): správa Bluetooth reproduktora (autoconnect s backoffom) a lokálny Piper TTS (`POST /speak`).
- [face_greet.py](file:///home/petos/Developement/robot/face_greet.py): detekcia a rozpoznávanie tvárí (YuNet + SFace), pozdravy s cooldownom a ukladanie fotiek (`/faces/status`, `/faces/capture`).
- [voice_qa.py](file:///home/petos/Developement/robot/voice_qa.py): nahrávanie z I2S mikrofónu SPH0645 (`arecord`), prevod na 16 kHz mono WAV a dotaz na Gemini API cez hlavičku `x-goog-api-key` (`/voice/ask`).
- [templates/index.html](file:///home/petos/Developement/robot/templates/index.html): mobilný landscape Gamepad UI s Pointer Events a transparentným video streamom.
- [robot-web.service](file:///home/petos/Developement/robot/robot-web.service): systemd jednotka pre automatické spúšťanie služby na RPi.
- [scripts/deploy.sh](file:///home/petos/Developement/robot/scripts/deploy.sh): nasadzovací skript (`ThinkPad -> GitHub -> RPi`).
- [scripts/setup_models.sh](file:///home/petos/Developement/robot/scripts/setup_models.sh): jednorazové stiahnutie modelov Piper TTS a OpenCV YuNet/SFace.
- `scripts/diagnostics/`: samostatné diagnostické skripty s `if __name__ == "__main__":` ochranou (`check_cv_cam.py`, `check_gripper.py`, `diagnose_camera.py`).
- `tests/`: unit testy, hygienické testy a E2E integračné testy s mockovaným hardvérom.

## Bezpečnostné mechanizmy hardvéru
- **Elektrické vylúčenie kolies a serv (`hardware_lock`):** PCA9685 a DC motory zdieľajú napájanie. Príkazy pre kolesá a rameno sú serializované cez `hardware_lock`, aby nevznikali brownouty a I2C chyby.
- **Blokácia jazdy pri nezaparkovanom ramene (`409 arm_not_parked`):** príkazy jazdy (`forward`, `backward`, `left`, `right`) sa odmietnu s HTTP `409 arm_not_parked`, pokiaľ rameno nie je zaparkované. Pred jazdou sa servá uvoľnia cez `release_servos_if_active()`.
- **Ochrana predného 3,5" displeja pred zápästím:** pri prechode ramena nad displejom (`SHOULDER_A` v zóne `30°–125°`) sa zápästie automaticky obmedzuje/zdvíha na `WRIST <= 40°` (`WRIST_DISPLAY_SAFE_MAX`).
- **Plynulý server-side jog loop:** manuálny pohyb ramena a kamery beží v lokálnej slučke (`1° / 25 ms`, ~40°/s) s `0.25 s` watchdogom a okamžitým zastavením cez `POST /command/arm_stop`.
- **Okamžite prerušiteľný `park_arm()`:** sekvencia parkovania (`POST /command/park_arm`) sa dá okamžite prerušiť cez `POST /command/stop` alebo `POST /release_servos`.
- **Lokálna ultrazvuková brzda vpred (`OBSTACLE_STOP_CM`):** ak je prekážka bližšie ako `OBSTACLE_STOP_CM` (predvolene `18 cm`), callback okamžite zastaví pohyb vpred a `POST /command/forward` vráti `409 obstacle_ahead`. Jazda vzad ostáva povolená.

## Workflow (`ThinkPad -> GitHub -> RPi`) a príkazy

Jediný zdroj pravdy je GitHub (`origin/main`). Všetky úpravy kódu, testy a commity sa robia výhradne na ThinkPade.

```bash
make test     # spustí lokálne unit a integračné testy (uv run pytest -v)
make deploy   # otestuje, pushne main na origin, pullne na RPi, aktualizuje .venv a reštartuje službu
make status   # zobrazí HEAD, git status a stav robot-web.service na RPi
make logs     # zobrazí posledných 40 riadkov z journalctl pre robot-web.service
```

> **Dôležité upozornenie pre Raspberry Pi:** na RPi **nikdy** nespúšťajte holé `uv sync` ani `uv run --with ... app.py` – prepísalo by to `.venv` a odpojilo systémové apt balíky (`picamera2`, `cv2`, `gpiozero`, `lgpio`, `spidev`). Služba `robot-web.service` spúšťa priamo `/home/robot/robot/.venv/bin/python /home/robot/robot/app.py` nad `.venv` vytvoreným s `include-system-site-packages = true`.

## Prvotné nastavenie na RPi (modely a `.env`)

1. Stiahnutie modelov (Piper TTS a YuNet/SFace):
   ```bash
   ./scripts/setup_models.sh
   ```
2. Vytvorenie lokálneho `.env` zo šablóny [.env.example](file:///home/petos/Developement/robot/.env.example) (súbor `.env` sa nikdy necommituje do Gitu):
   ```bash
   cp .env.example .env
   ```
   Premenné podporované v `.env` (premenné prostredia majú prednosť):
   - `GEMINI_API_KEY`: API kľúč pre `/voice/ask` (povinné pre hlasové Q&A).
   - `OBSTACLE_STOP_CM`: prah lokálnej brzdy pre jazdu vpred v cm (predvolene `18`; `0` alebo `off` ju vypne).
   - `ROBOT_API_TOKEN`: voliteľný token pre citlivé endpointy (`/shutdown`, `/speak`, `/faces/capture`, `/voice/ask`) cez hlavičku `X-Robot-Token`.
   - `BT_SPEAKER_MAC`: MAC adresa Bluetooth reproduktora (predvolene `28:37:13:57:E4:2E`).
   - `ALSA_CAPTURE_DEVICE`: ALSA zariadenie pre mikrofón (predvolene `plughw:1,0`).
   - `GEMINI_MODEL`: názov modelu Gemini (predvolene `gemini-3-flash-preview`).
   - `ROBOT_HTTP_HOST` / `ROBOT_HTTP_PORT`: väzba HTTP servera (predvolene `0.0.0.0:5000`).
