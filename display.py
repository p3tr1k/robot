try:
    from gpiozero import OutputDevice
except ImportError:  # knižnica nie je k dispozícii (napr. vývoj na ThinkPade)
    OutputDevice = None
from PIL import Image, ImageDraw, ImageFont
import fcntl
import logging
import socket
import struct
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

_SIOCGIFADDR = 0x8915
_IGNORED_IFACE_PREFIXES = (
    "lo", "nordlynx", "tun", "tap", "wg", "tailscale",
    "zt", "ppp", "vpn", "utun", "docker", "br-", "veth", "virbr",
)
_IGNORED_IP_PREFIXES = ("127.", "0.", "169.254.")

_dc = None
_rst = None
_spi = None
_lock = threading.RLock()
_ip_lock = threading.Lock()
_cached_ip = None
_cached_ip_at = None
_light_on = False
_initialized = False


def _list_interface_ipv4s():
    """Vráti zoznam (ifname, ipv4) cez lokálny ioctl bez sieťového spojenia ani subprocessov."""
    results = []
    try:
        interfaces = socket.if_nameindex()
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            fd = sock.fileno()
            for _idx, ifname in interfaces:
                try:
                    req = struct.pack("256s", ifname[:15].encode("utf-8"))
                    resp = fcntl.ioctl(fd, _SIOCGIFADDR, req)
                    ip = socket.inet_ntoa(resp[20:24])
                    results.append((ifname, ip))
                except OSError:
                    continue
    except OSError:
        return []
    return results


def _iface_priority(ifname: str) -> int:
    name = ifname.lower()
    if name == "wlan0":
        return 0
    if name == "eth0":
        return 1
    if name.startswith(("wlan", "wl")):
        return 2
    if name.startswith(("eth", "en")):
        return 3
    return 4


def _detect_lan_ip() -> str:
    candidates = []
    for ifname, ip in _list_interface_ipv4s():
        low_name = ifname.lower()
        if low_name.startswith(_IGNORED_IFACE_PREFIXES):
            continue
        if not ip or ip.startswith(_IGNORED_IP_PREFIXES):
            continue
        candidates.append((_iface_priority(ifname), low_name, ip))
    if not candidates:
        return "offline"
    candidates.sort()
    return candidates[0][2]


def _reset_ip_cache():
    global _cached_ip, _cached_ip_at
    with _ip_lock:
        _cached_ip = None
        _cached_ip_at = None


def _get_ip() -> str:
    global _cached_ip, _cached_ip_at
    with _ip_lock:
        now = time.monotonic()
        if (
            _cached_ip is not None
            and _cached_ip_at is not None
            and (now - _cached_ip_at) < config.DISPLAY_IP_CACHE_TTL
        ):
            return _cached_ip
        ip = _detect_lan_ip()
        _cached_ip = ip
        _cached_ip_at = now
        return ip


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


def _push_raw_locked(raw):
    """Pošle surové RGB bajty na displej. Vyžaduje držanie _lock a aktívne _spi/_dc."""
    _cmd(0x2A)
    _data([0, 0, (319 >> 8) & 0xFF, 319 & 0xFF])
    _cmd(0x2B)
    _data([0, 0, (479 >> 8) & 0xFF, 479 & 0xFF])
    _cmd(0x2C)
    _dc.on()
    writebytes2 = getattr(_spi, "writebytes2", None)
    if callable(writebytes2):
        writebytes2(raw)
    else:
        for i in range(0, len(raw), 4096):
            _spi.writebytes(raw[i:i + 4096])


def _push_image(img):
    """Otočí 480x320 obrázok o 270° (správna orientácia) a pošle na displej."""
    if not _initialized:
        return
    portrait = img.convert("RGB").rotate(270, expand=True)
    raw = portrait.tobytes()
    with _lock:
        if not _initialized or _spi is None or _dc is None:
            return
        _push_raw_locked(raw)


def initialize_display():
    global _dc, _rst, _spi, _initialized
    with _lock:
        if _initialized:
            return
        dc = None
        rst = None
        spi = None
        try:
            if OutputDevice is None or spidev is None:
                raise RuntimeError("knižnica gpiozero alebo spidev nie je nainštalovaná")
            dc = OutputDevice(DC_PIN)
            rst = OutputDevice(RST_PIN)
            spi = spidev.SpiDev()
            spi.open(config.DISPLAY_SPI_BUS, config.DISPLAY_SPI_DEVICE)
            spi.max_speed_hz = config.DISPLAY_SPI_SPEED_HZ
            spi.mode = 0

            _dc = dc
            _rst = rst
            _spi = spi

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
            for dev in (spi, dc, rst):
                if dev is not None:
                    try:
                        dev.close()
                    except Exception:
                        pass
            _spi = None
            _dc = None
            _rst = None
            _initialized = False
            logger.error(f"Chyba pri inicializácii displeja: {e}")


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
    with _lock:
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

    raw = img.convert("RGB").rotate(270, expand=True).tobytes()
    with _lock:
        if not _initialized or _light_on or _spi is None or _dc is None:
            return
        _push_raw_locked(raw)


def set_light(enabled: bool, distance_cm=None):
    """Zapne alebo vypne maximálny biely jas (svietidlo)."""
    global _light_on
    with _lock:
        _light_on = bool(enabled)
        if not _initialized or _spi is None or _dc is None:
            return _light_on

        if _light_on:
            white = Image.new("RGB", (WIDTH, HEIGHT), (255, 255, 255))
            raw = white.convert("RGB").rotate(270, expand=True).tobytes()
            _push_raw_locked(raw)
        else:
            show_face(distance_cm=distance_cm)
        return _light_on


def toggle_light(distance_cm=None):
    with _lock:
        return set_light(not _light_on, distance_cm=distance_cm)


def is_light_on():
    return _light_on


def cleanup():
    global _initialized, _light_on, _spi, _dc, _rst
    with _lock:
        if _initialized and _spi is not None and _dc is not None:
            try:
                black = Image.new("RGB", (WIDTH, HEIGHT), (0, 0, 0))
                raw = black.convert("RGB").rotate(270, expand=True).tobytes()
                _push_raw_locked(raw)
            except Exception:
                pass
        _initialized = False
        _light_on = False
        for dev in (_spi, _dc, _rst):
            if dev is not None:
                try:
                    dev.close()
                except Exception:
                    pass
        _spi = None
        _dc = None
        _rst = None
    _reset_ip_cache()
