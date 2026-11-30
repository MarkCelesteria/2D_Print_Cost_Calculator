import base64
import io

from PIL import Image, ImageOps
from PyQt6.QtGui import QPixmap

MAX_SIDE = 256
_logo = None


def encode_logo(path):
    """Any picture becomes a small PNG, stored as text in the settings. Raises if the file isn't an image."""
    img = ImageOps.exif_transpose(Image.open(path)).convert("RGBA")
    img.thumbnail((MAX_SIDE, MAX_SIDE))
    buf = io.BytesIO()
    img.save(buf, "PNG")
    return base64.b64encode(buf.getvalue()).decode("ascii")


def _decode(text):
    try:
        return base64.b64decode(text) if text else b""
    except Exception:
        return b""


def pixmap_from(text):
    data = _decode(text)
    pm = QPixmap()
    return pm if data and pm.loadFromData(data) else None


def apply(settings):
    global _logo
    _logo = _decode(settings.get("logo"))


def current():
    """The store's logo as PNG bytes, or None to use the default dots."""
    if _logo is None:
        from printcost.core import pricing
        apply(pricing.load_settings())
    return _logo or None


def current_pixmap():
    data = current()
    pm = QPixmap()
    return pm if data and pm.loadFromData(data) else None