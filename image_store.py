"""Persistent public image storage for Hexagon study-note illustrations."""

import json
import logging
import os
import urllib.error
import urllib.parse
import urllib.request
from uuid import uuid4

logger = logging.getLogger(__name__)

SUPABASE_URL = os.environ.get("SUPABASE_URL", "").rstrip("/")
SUPABASE_SERVICE_ROLE_KEY = os.environ.get("SUPABASE_SERVICE_ROLE_KEY", "")
BUCKET = "hexagon-note-images"
MAX_IMAGE_BYTES = 8 * 1024 * 1024

IMAGE_TYPES = {
    "image/jpeg": (".jpg", lambda data: data.startswith(b"\xff\xd8\xff")),
    "image/png": (".png", lambda data: data.startswith(b"\x89PNG\r\n\x1a\n")),
    "image/webp": (".webp", lambda data: len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP"),
    "image/gif": (".gif", lambda data: data.startswith((b"GIF87a", b"GIF89a"))),
}

_bucket_ready = False


class ImageStoreError(RuntimeError):
    """Raised when an illustration cannot be stored."""


def is_configured():
    return bool(SUPABASE_URL and SUPABASE_SERVICE_ROLE_KEY)


def _request(url, method="GET", payload=None, body=None, content_type=None):
    headers = {
        "apikey": SUPABASE_SERVICE_ROLE_KEY,
        "Authorization": f"Bearer {SUPABASE_SERVICE_ROLE_KEY}",
        "Accept": "application/json",
    }
    data = body
    if payload is not None:
        headers["Content-Type"] = "application/json"
        data = json.dumps(payload).encode("utf-8")
    if content_type:
        headers["Content-Type"] = content_type
    request = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            return response.read()
    except urllib.error.HTTPError as error:
        detail = error.read().decode("utf-8", errors="replace")
        logger.error("Supabase Storage request failed (%s): %s", error.code, detail[:1000])
        raise ImageStoreError("Supabase Storage could not process this image.") from error
    except (urllib.error.URLError, TimeoutError, OSError) as error:
        logger.exception("Supabase Storage connection failed")
        raise ImageStoreError("Supabase Storage could not be reached.") from error


def _ensure_public_bucket():
    global _bucket_ready
    if _bucket_ready:
        return
    if not is_configured():
        raise ImageStoreError("Image storage is not configured. Add the Supabase keys to Render.")

    base = f"{SUPABASE_URL}/storage/v1/bucket"
    try:
        buckets = json.loads(_request(base) or b"[]")
    except (json.JSONDecodeError, TypeError) as error:
        raise ImageStoreError("Could not check the Supabase image bucket.") from error

    existing = next((item for item in buckets if item.get("id") == BUCKET), None)
    if existing is None:
        _request(base, method="POST", payload={
            "id": BUCKET,
            "name": BUCKET,
            "public": True,
            "file_size_limit": MAX_IMAGE_BYTES,
            "allowed_mime_types": list(IMAGE_TYPES),
        })
    elif not existing.get("public", False):
        raise ImageStoreError(
            "The Hexagon image bucket exists but is private. Make the hexagon-note-images bucket public in Supabase Storage."
        )
    _bucket_ready = True


def upload_note_image(data, content_type):
    """Validate and upload one image, returning its stable public URL."""
    if content_type not in IMAGE_TYPES:
        raise ImageStoreError("Use a PNG, JPG, WebP or GIF image.")
    if not data or len(data) > MAX_IMAGE_BYTES:
        raise ImageStoreError("Each image must be smaller than 8 MB.")
    extension, validator = IMAGE_TYPES[content_type]
    if not validator(data):
        raise ImageStoreError("The selected file does not appear to be a valid image.")

    _ensure_public_bucket()

    object_path = f"note-images/{uuid4().hex}{extension}"
    encoded_path = urllib.parse.quote(object_path, safe="/")
    object_url = f"{SUPABASE_URL}/storage/v1/object/{BUCKET}/{encoded_path}"
    _request(
        object_url,
        method="POST",
        body=data,
        content_type=content_type,
    )
    return f"{SUPABASE_URL}/storage/v1/object/public/{BUCKET}/{encoded_path}"
