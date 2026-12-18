# /// script
# dependencies = [
#   "gpiozero",
#   "pillow",
#   "spidev",
# ]
# ///

from gpiozero import OutputDevice
from PIL import Image, ImageDraw, ImageFont
import logging
import socket
import spidev
import threading
import time

logger = logging.getLogger(__name__)

DC_PIN = 24
RST_PIN = 25
WIDTH = 480
HEIGHT = 320

_dc = None
_rst = None
_spi = None
_lock = threading.RLock()
_light_on = False
_initialized = False


def _get_ip():
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))
        ip = s.getsockname()[0]
        s.close()
        return ip
    except Exception:
        return "offline"


def _cmd(c):
    _dc.off()
    _spi.writebytes([c])


def _data(d):
    _dc.on()
    if isinstance(d, int):
        _spi.writebytes([d])
    else:
        for i in range(0, len(d), 4096):
            _spi.writebytes(d[i:i + 4096])


def _push_image(img):
    """Otočí 480x320 obrázok o 270° (správna orientácia) a pošle na displej."""
    if not _initialized:
        return
    portrait = img.convert("RGB").rotate(270, expand=True)
    raw = portrait.tobytes()
    with _lock:
        _cmd(0x2A)
        _data([0, 0, (319 >> 8) & 0xFF, 319 & 0xFF])
        _cmd(0x2B)
        _data([0, 0, (479 >> 8) & 0xFF, 479 & 0xFF])
        _cmd(0x2C)
        _dc.on()
        for i in range(0, len(raw), 4096):
            _spi.writebytes(raw[i:i + 4096])


def initialize_display():
    global _dc, _rst, _spi, _initialized
    with _lock:
        if _initialized:
            return
        try:
            _dc = OutputDevice(DC_PIN)
            _rst = OutputDevice(RST_PIN)
            _spi = spidev.SpiDev()
            _spi.open(0, 0)
            _spi.max_speed_hz = 32000000
            _spi.mode = 0

            _rst.on()
            time.sleep(0.05)
            _rst.off()
            time.sleep(0.05)
            _rst.on()
            time.sleep(0.12)

            _cmd(0x01)
            time.sleep(0.12)
            _cmd(0x11)
            time.sleep(0.12)
            _cmd(0x3A)
            _data(0x66)  # RGB666
            _cmd(0x36)
            _data(0x48)  # Portrait 320x480, BGR
            _cmd(0x29)
            time.sleep(0.05)

            _initialized = True
            logger.info("3.5\" SPI displej inicializovaný.")
            show_face()
        except Exception as e:
            logger.error(f"Chyba pri inicializácii displeja: {e}")
            _initialized = False


def show_face(distance_cm=None):
    """Vykreslí tvár robota a spodný stavový riadok (IP + vzdialenosť)."""
    if not _initialized or _light_on:
        return

    alert = distance_cm is not None and distance_cm < 20.0
    bg = (25, 10, 12) if alert else (10, 15, 25)
    eye_color = (255, 80, 80) if alert else (0, 220, 255)

    img = Image.new("RGB", (WIDTH, HEIGHT), bg)
    draw = ImageDraw.Draw(img)

    # Oči
    draw.rounded_rectangle([85, 50, 195, 160], radius=28, fill=eye_color)
    draw.rounded_rectangle([285, 50, 395, 160], radius=28, fill=eye_color)

    # Ústa (úsmev alebo prekvapené 'o' pri prekážke)
    if alert:
        draw.ellipse([210, 185, 270, 240], outline=eye_color, width=10)
    else:
        draw.arc([150, 155, 330, 255], start=15, end=165, fill=eye_color, width=14)

    # Spodný informačný pásik (IP adresa a vzdialenosť)
    ip = _get_ip()
    dist_str = f"{distance_cm:.1f} cm" if distance_cm is not None else "-- cm"
    status = f"IP: {ip}   |   {dist_str}"
    font = ImageFont.load_default()
    draw.rectangle([0, HEIGHT - 36, WIDTH, HEIGHT], fill=(20, 26, 38))
    draw.text((16, HEIGHT - 25), status, fill=(210, 225, 245), font=font)

    _push_image(img)


def set_light(enabled: bool, distance_cm=None):
    """Zapne alebo vypne maximálny biely jas (svietidlo)."""
    global _light_on
    _light_on = bool(enabled)
    if not _initialized:
        return _light_on

    if _light_on:
        white = Image.new("RGB", (WIDTH, HEIGHT), (255, 255, 255))
        _push_image(white)
    else:
        show_face(distance_cm=distance_cm)
    return _light_on


def toggle_light(distance_cm=None):
    return set_light(not _light_on, distance_cm=distance_cm)


def is_light_on():
    return _light_on


def cleanup():
    global _initialized
    with _lock:
        if _initialized:
            try:
                black = Image.new("RGB", (WIDTH, HEIGHT), (0, 0, 0))
                _push_image(black)
            except Exception:
                pass
            for dev in (_spi, _dc, _rst):
                if dev is not None:
                    try:
                        dev.close()
                    except Exception:
                        pass
            _initialized = False
