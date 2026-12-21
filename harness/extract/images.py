# harness/extract/images.py
# Purpose: Makes a local image ready for a model as the pinned Codex does (codex-rs/utils/image):
#   PNG, JPEG, WebP and GIF alone; one within the model's budget (the longest side, and how many
#   32-pixel patches) kept byte for byte (a GIF made a PNG); a larger one scaled down to it, as an
#   RGBA PNG, a JPEG of quality 85 or a lossless WebP, its color profile and EXIF kept. Also how
#   much of the context window an image takes, by its size and never by its bytes.
#   Pillow does the decoding. Run as a program (main), it is a process of its own on an interpreter
#   that has it: the extracted agent's jail runs on the system's Python, which may not. Where no
#   Pillow can be used (``without_pillow``), the image is sent whole: its kind is read from its
#   first bytes and a PNG's contents checked, and the model's service scales it to the same budget.
# Used by: harness.extract.responses_agent (view_image, and a script's image()), harness.extract
#   .fidelity (same_image), harness.host.extracted (stages it for the jail, with ``program``),
#   harness.entries.broker (lets that run read the program's folders).

from __future__ import annotations

import base64
import binascii
import importlib.util
import io
import json
import math
import struct
import subprocess
import sys
import zlib
from pathlib import Path

PATCH = 32
# What an image counts for in the context window when its size is not read (Codex's
# RESIZED_IMAGE_BYTES_ESTIMATE, 7,373 bytes at 4 to a token).
RESIZED_TOKENS = 1844
MOST_ORIGINAL_TOKENS = 10_000
# The most a file may hold (Codex's MAX_PROMPT_IMAGE_INPUT_BYTES), and the most its pixels may take
# decoded (the image crate's default limit).
MAX_BYTES = 1 << 30
MAX_DECODED = 512 << 20
MIME = {"PNG": "image/png", "JPEG": "image/jpeg", "WEBP": "image/webp", "GIF": "image/gif"}
# How long the program may take on one image, and the exit code that says the image is not one.
PROGRAM_SECONDS = 120
NOT_AN_IMAGE = 3


class InvalidImage(ValueError):
    """The bytes are not an image a model can be given."""


# Returns: The kind of image ``data`` begins as ("PNG", "JPEG", "WEBP", "GIF"), or "".
def kind_of(data: bytes) -> str:
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "PNG"
    if data.startswith(b"\xff\xd8\xff"):
        return "JPEG"
    if data.startswith((b"GIF87a", b"GIF89a")):
        return "GIF"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "WEBP"
    return ""


# Returns: The size an image of ``width`` by ``height`` is given at within ``side`` pixels a side
#   and ``patches`` patches (prompt_image_output_dimensions_for_limits, step for step).
def target_size(width: int, height: int, side: int, patches: int) -> tuple[int, int]:
    def fits(w: int, h: int) -> bool:
        return w <= side and h <= side and math.ceil(w / PATCH) * math.ceil(h / PATCH) <= patches

    width, height = max(width, 1), max(height, 1)
    if fits(width, height):
        return width, height
    scale = min(side / max(width, height), 1.0)
    # (Rounded half away from zero, as Rust rounds.)
    width = max(math.floor(width * scale + 0.5), 1)
    height = max(math.floor(height * scale + 0.5), 1)
    if fits(width, height):
        return width, height
    scale = math.sqrt(PATCH * PATCH * patches / width / height)
    wide, high = width * scale / PATCH, height * scale / PATCH
    scale *= min(math.floor(wide) / wide, math.floor(high) / high)
    return max(math.floor(width * scale), 1), max(math.floor(height * scale), 1)


# Returns: (its MIME type, its bytes) as a model is given image ``data`` within ``side`` and
#   ``patches``, made with Pillow.
# Errors: InvalidImage for bytes that are not a whole image; ImportError without Pillow.
def with_pillow(data: bytes, side: int, patches: int) -> tuple[str, bytes]:
    from PIL import Image

    kind = kind_of(data)
    if not kind:
        raise InvalidImage("not a PNG, JPEG, WebP or GIF image")
    # (The limit is MAX_DECODED below, an error and never a warning.)
    Image.MAX_IMAGE_PIXELS = None
    try:
        im = Image.open(io.BytesIO(data), formats=[kind])
        if im.width * im.height * len(im.getbands()) > MAX_DECODED:
            raise InvalidImage("the image is too large")
        icc, exif = im.info.get("icc_profile"), im.info.get("exif")
        im.load()
    except InvalidImage:
        raise
    except Exception as exc:
        raise InvalidImage(str(exc)) from exc
    size = target_size(im.width, im.height, side, patches)
    if size == im.size and kind != "GIF":
        return MIME[kind], data
    if kind == "JPEG":
        out = im if im.mode in ("L", "RGB") else im.convert("RGB")
    else:
        out = im.convert("RGBA")
        kind = "WEBP" if kind == "WEBP" else "PNG"
    if size != im.size:
        # (Each channel by itself: Pillow weighs an RGBA image's colors by its alpha, the image
        # crate does not. Both are the triangle filter.)
        out = Image.merge(out.mode, [c.resize(size, Image.Resampling.BILINEAR)
                                     for c in out.split()])
    keep: dict = {"exif": exif} if exif else {}
    # (An RGB profile alone is right for the pixels as they are written: bytes 16 to 20 name it.)
    if icc and icc[16:20] == b"RGB ":
        keep["icc_profile"] = icc
    how = {"JPEG": {"quality": 85, "subsampling": 0}, "WEBP": {"lossless": True}, "PNG": {}}[kind]
    made = io.BytesIO()
    out.save(made, kind, **how, **keep)
    return MIME[kind], made.getvalue()


# Returns: (its MIME type, ``data``) for an image that cannot be decoded here, sent whole.
# Errors: InvalidImage for bytes that do not begin as an image, or a PNG that is not whole.
def without_pillow(data: bytes) -> tuple[str, bytes]:
    kind = kind_of(data)
    if not kind or size_of(data) is None:
        raise InvalidImage("not a PNG, JPEG, WebP or GIF image")
    if kind == "PNG":
        _check_png(data)
    return MIME[kind], data


# Checks that PNG ``data`` holds every chunk whole, and pixels that unpack.
# Errors: InvalidImage when it does not.
def _check_png(data: bytes) -> None:
    at, pixels, ended = 8, zlib.decompressobj(), False
    try:
        while not ended:
            length, name = struct.unpack(">I4s", data[at:at + 8])
            body = data[at + 8:at + 8 + length]
            (crc,) = struct.unpack(">I", data[at + 8 + length:at + 12 + length])
            if zlib.crc32(name + body) != crc:
                raise InvalidImage("a damaged PNG")
            if name == b"IDAT":
                pixels.decompress(body, MAX_DECODED)
            ended = name == b"IEND"
            at += 12 + length
    except (struct.error, zlib.error) as exc:
        raise InvalidImage("a PNG that is not whole") from exc
    if not pixels.eof and not pixels.unconsumed_tail:
        raise InvalidImage("a PNG that is not whole")


# Returns: (width, height) of image ``data`` read from its header, or None.
def size_of(data: bytes) -> tuple[int, int] | None:
    kind = kind_of(data)
    try:
        if kind == "PNG":
            return struct.unpack(">II", data[16:24])
        if kind == "GIF":
            return struct.unpack("<HH", data[6:10])
        if kind == "WEBP":
            if data[12:16] == b"VP8X":
                return (int.from_bytes(data[24:27], "little") + 1,
                        int.from_bytes(data[27:30], "little") + 1)
            if data[12:16] == b"VP8L":
                bits = int.from_bytes(data[21:25], "little")
                return (bits & 0x3FFF) + 1, (bits >> 14 & 0x3FFF) + 1
            wide, high = struct.unpack("<HH", data[26:30])
            return wide & 0x3FFF, high & 0x3FFF
        at = 2
        while kind == "JPEG":
            marker = data[at + 1]
            if data[at] != 0xFF:
                return None
            # A frame's header (SOF0 to SOF15, but the three that are tables).
            if 0xC0 <= marker <= 0xCF and marker not in (0xC4, 0xC8, 0xCC):
                high, wide = struct.unpack(">HH", data[at + 5:at + 9])
                return wide, high
            at += 1 if marker == 0xFF else 2 + struct.unpack(">H", data[at + 2:at + 4])[0]
    except (struct.error, IndexError):
        pass
    return None


# Returns: (its MIME type, its bytes) as a model is given image ``data`` within ``limits`` ([the
#   longest side, the most patches]): made by ``program`` (this file as a program, on an
#   interpreter with Pillow) when one is given, else by Pillow here; sent whole where neither can.
#   ``run``: how the program is started (its environment and confinement), subprocess.run's.
# Errors: InvalidImage for bytes that are not an image a model can be given.
def prepare(data: bytes, limits, program=(), **run) -> tuple[str, bytes]:
    side, patches = limits
    if len(data) > MAX_BYTES:
        raise InvalidImage("the image is too large")
    if not program:
        try:
            return with_pillow(data, side, patches)
        except ImportError:
            return without_pillow(data)
    try:
        r = subprocess.run([*program, str(side), str(patches)], input=data, capture_output=True,
                           timeout=PROGRAM_SECONDS, check=False, **run)
    except (OSError, subprocess.SubprocessError):
        return without_pillow(data)
    if r.returncode == NOT_AN_IMAGE:
        raise InvalidImage(r.stderr.decode("utf-8", "replace").strip()[-300:])
    head, _, body = r.stdout.partition(b"\n")
    if r.returncode != 0 or head.decode("ascii", "replace") not in MIME.values():
        return without_pillow(data)
    # (Unchanged, its bytes are not sent back.)
    return head.decode("ascii"), body or data


# Returns: ``data`` as a data URL of type ``mime``.
def data_url(mime: str, data: bytes) -> str:
    return f"data:{mime};base64,{base64.b64encode(data).decode('ascii')}"


# Returns: The bytes of data URL ``url``. Errors: InvalidImage when it holds none in base64.
def from_data_url(url: str) -> bytes:
    head, comma, body = url.partition(",")
    if not comma or "base64" not in (p.lower() for p in head[5:].split(";")):
        raise InvalidImage("only base64 data URLs are supported")
    try:
        return base64.b64decode(body, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise InvalidImage("invalid base64 payload") from exc


# Returns: The tokens an image counts for in the context window: at original detail its patches,
#   else (or when its size cannot be read) the same for any.
def tokens(url: str, original: bool) -> int:
    if original:
        try:
            size = size_of(from_data_url(url))
        except InvalidImage:
            size = None
        if size:
            return min(math.ceil(size[0] / PATCH) * math.ceil(size[1] / PATCH),
                       MOST_ORIGINAL_TOKENS)
    return RESIZED_TOKENS


# Returns: Whether data URLs ``a`` and ``b`` show the same picture: the same bytes, or the same type
#   and size with pixels alike (two libraries round a scaled pixel, and pack a file, each its own
#   way). Needs Pillow for two that differ.
def same_image(a: str, b: str) -> bool:
    if a == b:
        return True
    if a.partition(",")[0] != b.partition(",")[0]:
        return False
    from PIL import Image, ImageChops, ImageStat

    try:
        x, y = (Image.open(io.BytesIO(from_data_url(u))) for u in (a, b))
        if x.size != y.size or x.mode != y.mode:
            return False
        return max(ImageStat.Stat(ImageChops.difference(x, y)).mean) < 1.0
    except (InvalidImage, OSError):
        return False


# Returns: (the command that runs ``script``, a copy of this file, as a program (main) on Haskap's
#   own interpreter with its Pillow; the folders it reads for that, beyond the script's own).
#   ([], ()) when Haskap has no Pillow.
def program(script: Path) -> tuple[list[str], tuple[Path, ...]]:
    found = importlib.util.find_spec("PIL")
    if found is None or not found.origin:
        return [], ()
    where = Path(found.origin).resolve().parent.parent
    reads = [where / "PIL", *(p for p in (where / "pillow.libs",) if p.is_dir())]
    base = Path(sys.base_prefix).resolve()
    # (The system's own Python is in every jail already.)
    if not base.is_relative_to("/usr"):
        reads.append(base)
    return [str(Path(sys.executable).resolve()), "-I", str(script), str(where)], tuple(reads)


# Runs as a program: reads an image from standard input and writes it as a model is given it, its
# MIME type on the first line, its bytes after it (none when they are unchanged).
#   python -I images.py <the folder Pillow is in, or ""> <longest side> <most patches>
# Returns: 0; NOT_AN_IMAGE when it is not an image; 1 without Pillow.
def main(argv: list[str]) -> int:
    where, side, patches = argv
    if where:
        sys.path.insert(0, where)
    data = sys.stdin.buffer.read(MAX_BYTES + 1)
    try:
        mime, made = with_pillow(data, int(side), int(patches))
    except InvalidImage as exc:
        print(json.dumps(str(exc)), file=sys.stderr)
        return NOT_AN_IMAGE
    except ImportError as exc:
        print(exc, file=sys.stderr)
        return 1
    sys.stdout.buffer.write(mime.encode("ascii") + b"\n" + (b"" if made is data else made))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
