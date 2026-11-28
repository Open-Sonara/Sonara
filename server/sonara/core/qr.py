"""QR codes as SVG (for authenticator-app setup), drawn on the server so every client can show them."""

from __future__ import annotations

import segno


def qr_svg(data: str) -> str:
    """An SVG document of ``data`` as a QR code, black on white with a quiet zone, scalable by CSS."""
    code = segno.make(data, error="m", micro=False)
    svg: str = code.svg_inline(scale=4, border=4, dark="#000000", light="#ffffff", omitsize=True)
    return svg
