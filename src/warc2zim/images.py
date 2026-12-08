"""Optional conversion of archived pictures to WebP"""

import io

import PIL.Image
from zimscraperlib.image.optimization import OptimizeWebpOptions, optimize_webp

from warc2zim.constants import logger

CONVERTIBLE_IMAGE_MIMETYPES = frozenset(
    {
        "image/bmp",
        "image/jpeg",
        "image/jpg",
        "image/pjpeg",
        "image/png",
        "image/x-ms-bmp",
        "image/x-png",
    }
)

WEBP_MIMETYPE = "image/webp"

WEBP_METHOD = 6


def webp_for(content: str | bytes, quality: int) -> bytes | None:
    """WebP encoding of `content`, or None when it would not be smaller"""
    if not isinstance(content, bytes) or not content:
        return None
    try:
        with PIL.Image.open(io.BytesIO(content)) as picture:
            if getattr(picture, "n_frames", 1) > 1:
                return None
    except Exception as exc:
        logger.debug(f"Cannot read picture: {exc}")
        return None
    encoded = io.BytesIO()
    try:
        optimize_webp(
            io.BytesIO(content),
            encoded,
            OptimizeWebpOptions(quality=quality, method=WEBP_METHOD),
        )
    except Exception as exc:
        logger.debug(f"Cannot convert picture to WebP: {exc}")
        return None
    webp = encoded.getvalue()
    if not webp or len(webp) >= len(content):
        return None
    return webp
