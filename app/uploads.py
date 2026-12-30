"""What an uploaded file really is. Decided by its content: names and content types can be wrong or forged."""
from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import PurePath

from .domain.values import clean_text
from .errors import InvalidInput

MIME_BY_SUFFIX = {
    ".jpg": "image/jpeg", ".png": "image/png", ".gif": "image/gif", ".webp": "image/webp", ".bmp": "image/bmp",
    ".heic": "image/heic", ".pdf": "application/pdf", ".txt": "text/plain; charset=utf-8", ".csv": "text/plain; charset=utf-8",
}
_HEIC_BRANDS = {b"heic", b"heix", b"hevc", b"hevx", b"heim", b"heis", b"mif1", b"msf1"}
_TEXT_SUFFIXES = {".txt", ".csv", ".tsv", ".log", ""}


@dataclass(frozen=True)
class Upload:
    content: bytes
    name: str  # as the user knows it
    suffix: str  # one of MIME_BY_SUFFIX

    @property
    def mime(self) -> str:
        return MIME_BY_SUFFIX[self.suffix]

    @property
    def kind(self) -> str:
        """"image", "pdf" or "text"."""
        return {"image": "image", "application": "pdf"}.get(self.mime.split("/")[0], "text")

    def text(self) -> str:
        return _decode(self.content)

    def safe_name(self) -> str:
        """Name for storage: plain letters, and always the right extension."""
        stem = re.sub(r"[^A-Za-z0-9._-]+", "_", PurePath(self.name).stem).strip("._-")[:60]
        return f"{stem or 'file'}{self.suffix}"


def identify(content: bytes, name: str) -> Upload:
    """Recognise photos, PDF and text. Raises InvalidInput for anything else."""
    name = clean_text(PurePath((name or "").replace("\\", "/")).name)[:120] or "file"
    head = content[:16]
    if head.startswith(b"\xff\xd8\xff"):
        suffix = ".jpg"
    elif head.startswith(b"\x89PNG\r\n\x1a\n"):
        suffix = ".png"
    elif head.startswith((b"GIF87a", b"GIF89a")):
        suffix = ".gif"
    elif head.startswith(b"RIFF") and head[8:12] == b"WEBP":
        suffix = ".webp"
    elif head.startswith(b"BM"):
        suffix = ".bmp"
    elif head[4:8] == b"ftyp" and head[8:12] in _HEIC_BRANDS:
        suffix = ".heic"
    elif b"%PDF-" in content[:1024]:
        suffix = ".pdf"
    else:
        extension = PurePath(name).suffix.lower()
        if extension not in _TEXT_SUFFIXES or (b"\x00" in content[:4096] and not content.startswith((b"\xff\xfe", b"\xfe\xff"))):
            raise InvalidInput(f"'{name}' cannot be read. Use a photo (JPG, PNG, WebP, HEIC), a PDF, or a text or CSV file.")
        suffix = ".csv" if extension in (".csv", ".tsv") else ".txt"
    return Upload(content, name, suffix)


def _decode(content: bytes) -> str:
    if content.startswith((b"\xff\xfe", b"\xfe\xff")):  # Excel's "Unicode text"
        return content.decode("utf-16", "replace")
    try:
        return content.decode("utf-8-sig")
    except UnicodeDecodeError:
        return content.decode("cp1252", "replace")
