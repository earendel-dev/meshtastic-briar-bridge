"""Render native Briar contact links as QR codes without saving image files."""
import qrcode
from PySide6.QtGui import QImage, QPixmap
from PySide6.QtCore import Qt


def contact_qr(link: str, size=240):
    """Encode a bounded public contact link into a nearest-neighbor display pixmap."""
    if not link.startswith('briar://') or len(link) > 2048:
        raise ValueError('Invalid Briar contact link')
    return payload_qr(link.encode('ascii'), size)


def payload_qr(payload: bytes, size=360):
    """Preserve native BQP bytes and draw modules at an integer scale with a quiet border."""
    if not isinstance(payload, bytes) or not 1 <= len(payload) <= 4096:
        raise ValueError('Invalid QR payload')
    code = qrcode.QRCode(border=4, error_correction=qrcode.constants.ERROR_CORRECT_M)
    code.add_data(payload, optimize=0)
    code.make(fit=True)
    matrix = code.get_matrix()
    image = QImage(len(matrix), len(matrix), QImage.Format.Format_RGB32)
    for y, row in enumerate(matrix):
        for x, dark in enumerate(row):
            image.setPixel(x, y, 0xff000000 if dark else 0xffffffff)
    side = len(matrix) * max(1, size // len(matrix))
    return QPixmap.fromImage(image).scaled(side, side, Qt.AspectRatioMode.KeepAspectRatio,
                                           Qt.TransformationMode.FastTransformation)
