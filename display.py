try:
    from gpiozero import OutputDevice
except ImportError:  # knižnica nie je k dispozícii (napr. vývoj na ThinkPade)
    OutputDevice = None
from PIL import Image, ImageDraw, ImageFont
import logging
import socket
try:
    import spidev
except ImportError:  # knižnica nie je k dispozícii (napr. vývoj na ThinkPade)
    spidev = None
import threading
import time

import config

logger = logging.getLogger(__name__)

DC_PIN = config.DISPLAY_DC_PIN
RST_PIN = config.DISPLAY_RST_PIN
WIDTH = config.DISPLAY_WIDTH
HEIGHT = config.DISPLAY_HEIGHT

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
            if OutputDevice is None or spidev is None:
                raise RuntimeError("knižnica gpiozero alebo spidev nie je nainštalovaná")
            _dc = OutputDevice(DC_PIN)
            _rst = OutputDevice(RST_PIN)
            _spi = spidev.SpiDev()
            _spi.open(config.DISPLAY_SPI_BUS, config.DISPLAY_SPI_DEVICE)
            _spi.max_speed_hz = config.DISPLAY_SPI_SPEED_HZ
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


def _draw_oval_eye(draw, cx, cy, look_x, look_y, eye_color, blink=False):
    """Nakreslí jedno oválne oko s odleskom alebo žmurknutím."""
    rx, ry = 54, 68
    if blink:
        # Roztomilé zatvorené žmurknutie (oblúčik)
        draw.arc([cx - rx, cy - 16, cx + rx, cy + 36], start=10, end=170, fill=eye_color, width=12)
        return

    # Vonkajší svietiaci ovál oka (mierne posunutý podľa pohľadu)
    ox = cx + int(look_x * 0.45)
    oy = cy + int(look_y * 0.45)
    draw.ellipse([ox - rx, oy - ry, ox + rx, oy + ry], fill=eye_color)

    # Tmavá zrenička, ktorá sa pozerá do strán
    px = ox + look_x
    py = oy + look_y
    draw.ellipse([px - 22, py - 28, px + 22, py + 28], fill=(10, 18, 32))

    # Biely lesklý odlesk v oku (pôsobí milo a živo pre deti)
    draw.ellipse([px - 12, py - 22, px + 4, py - 6], fill=(255, 255, 255))
    draw.ellipse([px + 6, py + 6, px + 14, py + 14], fill=(200, 245, 255))


def show_face(distance_cm=None, look_x=0, look_y=0, blink=False):
    """Vykreslí milú animovanú tvár s oválnymi očami, žmurkaním a spodným riadkom."""
    if not _initialized or _light_on:
        return

    alert = distance_cm is not None and distance_cm < 20.0
    bg = (28, 12, 16) if alert else (10, 15, 28)
    eye_color = (255, 95, 95) if alert else (0, 215, 255)
    cheek_color = (255, 110, 140) if not alert else (255, 80, 80)

    img = Image.new("RGB", (WIDTH, HEIGHT), bg)
    draw = ImageDraw.Draw(img)

    # Oválne oči (ľavé a pravé)
    _draw_oval_eye(draw, 145, 112, look_x, look_y, eye_color, blink=blink)
    _draw_oval_eye(draw, 335, 112, look_x, look_y, eye_color, blink=blink)

    # Ružové líčka pre priateľskejší výraz
    if not blink:
        draw.ellipse([66, 168, 102, 186], fill=cheek_color)
        draw.ellipse([378, 168, 414, 186], fill=cheek_color)

    # Ústa: prekvapené 'o' pri prekážke, inak milý úsmev
    if alert:
        draw.ellipse([215, 195, 265, 245], outline=eye_color, width=10)
    else:
        draw.arc([175, 175, 305, 248], start=15, end=165, fill=eye_color, width=12)

    # Nenápadný spodný pásik (IP + vzdialenosť)
    ip = _get_ip()
    dist_str = f"{distance_cm:.1f} cm" if distance_cm is not None else "-- cm"
    status = f"IP: {ip}   |   {dist_str}"
    font = ImageFont.load_default()
    draw.rectangle([0, HEIGHT - 32, WIDTH, HEIGHT], fill=(18, 24, 38))
    draw.text((16, HEIGHT - 22), status, fill=(190, 210, 235), font=font)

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
