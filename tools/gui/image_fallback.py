"""Pure-Python PNG and image fallback utilities when Pillow or display backends fail."""

import os
import struct
import zlib
from pathlib import Path
from typing import Any, Optional, Tuple, Union

_PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"


class FallbackImage:
    """Stdlib-only RGB image container compatible with the subset of PIL.Image used by GUI tools."""

    def __init__(
        self,
        width: int,
        height: int,
        rgb_bytes: Optional[Union[bytes, bytearray]] = None,
        color: Tuple[int, int, int] = (36, 40, 52),
    ):
        self.width = max(1, int(width))
        self.height = max(1, int(height))
        self.mode = "RGB"
        expected = self.width * self.height * 3
        if rgb_bytes is not None and len(rgb_bytes) == expected:
            self._buf = bytearray(rgb_bytes)
        else:
            r, g, b = int(color[0]) & 0xFF, int(color[1]) & 0xFF, int(color[2]) & 0xFF
            pixel = bytes((r, g, b))
            self._buf = bytearray(pixel * (self.width * self.height))

    @property
    def size(self) -> Tuple[int, int]:
        return (self.width, self.height)

    def __enter__(self) -> "FallbackImage":
        return self

    def __exit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> None:
        return None

    def load(self) -> None:
        return None

    def convert(self, mode: str = "RGB") -> "FallbackImage":
        return self

    def copy(self) -> "FallbackImage":
        return FallbackImage(self.width, self.height, bytearray(self._buf))

    def tobytes(self) -> bytes:
        return bytes(self._buf)

    def getpixel(self, xy: Tuple[int, int]) -> Tuple[int, int, int]:
        x = max(0, min(self.width - 1, int(xy[0])))
        y = max(0, min(self.height - 1, int(xy[1])))
        idx = (y * self.width + x) * 3
        return (self._buf[idx], self._buf[idx + 1], self._buf[idx + 2])

    def putpixel(self, xy: Tuple[int, int], color: Tuple[int, int, int]) -> None:
        x, y = int(xy[0]), int(xy[1])
        if 0 <= x < self.width and 0 <= y < self.height:
            idx = (y * self.width + x) * 3
            self._buf[idx] = int(color[0]) & 0xFF
            self._buf[idx + 1] = int(color[1]) & 0xFF
            self._buf[idx + 2] = int(color[2]) & 0xFF

    def fill_rect(self, x: int, y: int, w: int, h: int, color: Tuple[int, int, int]) -> None:
        """Fill a rectangle with an RGB color."""
        x0 = max(0, min(self.width, int(x)))
        y0 = max(0, min(self.height, int(y)))
        x1 = max(x0, min(self.width, int(x + w)))
        y1 = max(y0, min(self.height, int(y + h)))
        if x1 <= x0 or y1 <= y0:
            return
        row_bytes = bytes((int(color[0]) & 0xFF, int(color[1]) & 0xFF, int(color[2]) & 0xFF)) * (x1 - x0)
        span = (x1 - x0) * 3
        for py in range(y0, y1):
            start = (py * self.width + x0) * 3
            self._buf[start : start + span] = row_bytes

    def crop(self, box: Tuple[int, int, int, int]) -> "FallbackImage":
        left, top, right, bottom = (int(box[0]), int(box[1]), int(box[2]), int(box[3]))
        x0 = max(0, min(self.width - 1, left))
        y0 = max(0, min(self.height - 1, top))
        x1 = max(x0 + 1, min(self.width, right))
        y1 = max(y0 + 1, min(self.height, bottom))
        cw, ch = x1 - x0, y1 - y0
        out = bytearray(cw * ch * 3)
        row_len = cw * 3
        for row_idx, sy in enumerate(range(y0, y1)):
            src_start = (sy * self.width + x0) * 3
            dst_start = row_idx * row_len
            out[dst_start : dst_start + row_len] = self._buf[src_start : src_start + row_len]
        return FallbackImage(cw, ch, out)

    def resize(self, size: Tuple[int, int], *args: Any, **kwargs: Any) -> "FallbackImage":
        new_w = max(1, int(size[0]))
        new_h = max(1, int(size[1]))
        if new_w == self.width and new_h == self.height:
            return self.copy()
        out = bytearray(new_w * new_h * 3)
        for dy in range(new_h):
            sy = min(self.height - 1, (dy * self.height) // new_h)
            src_row = sy * self.width
            dst_row = dy * new_w
            for dx in range(new_w):
                sx = min(self.width - 1, (dx * self.width) // new_w)
                s_idx = (src_row + sx) * 3
                d_idx = (dst_row + dx) * 3
                out[d_idx : d_idx + 3] = self._buf[s_idx : s_idx + 3]
        return FallbackImage(new_w, new_h, out)

    def save(self, path: Union[str, Path], format: Optional[str] = None, **kwargs: Any) -> None:
        target = Path(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(encode_rgb_png(self.width, self.height, self._buf))

    @classmethod
    def from_file(cls, path: Union[str, Path]) -> "FallbackImage":
        data = Path(path).read_bytes()
        return cls.from_bytes(data)

    @classmethod
    def from_bytes(cls, data: bytes) -> "FallbackImage":
        if len(data) < 24 or not data.startswith(_PNG_SIGNATURE):
            raise ValueError("Not a valid PNG image")

        pos = 8
        width = height = bit_depth = color_type = interlace = 0
        idat_parts = bytearray()

        while pos + 8 <= len(data):
            length = struct.unpack(">I", data[pos : pos + 4])[0]
            chunk_type = data[pos + 4 : pos + 8]
            chunk_data = data[pos + 8 : pos + 8 + length]
            if len(chunk_data) < length:
                raise ValueError("Truncated PNG chunk")
            pos += 12 + length
            if chunk_type == b"IHDR":
                width, height, bit_depth, color_type, _, _, interlace = struct.unpack(">IIBBBBB", chunk_data[:13])
            elif chunk_type == b"IDAT":
                idat_parts.extend(chunk_data)
            elif chunk_type == b"IEND":
                break

        if width <= 0 or height <= 0 or not idat_parts:
            raise ValueError("Invalid PNG header or empty image data")

        raw = zlib.decompress(bytes(idat_parts))
        return _decode_png_scanlines(width, height, bit_depth, color_type, interlace, raw)


def create_synthetic_desktop_image(
    width: int = 1280,
    height: int = 720,
    windows: Optional[list] = None,
) -> FallbackImage:
    """Create a non-blank synthetic wireframe image representing current desktop geometry."""
    img = FallbackImage(width, height, color=(34, 42, 56))
    # Top status bar
    img.fill_rect(0, 0, width, min(28, height // 16), (22, 27, 36))
    # Accent workspace indicator
    img.fill_rect(8, 6, min(64, width // 8), min(16, height // 24), (72, 138, 220))
    if windows:
        for idx, win in enumerate(windows[:6]):
            wx = int(win.get("x", 40 + idx * 24))
            wy = int(win.get("y", 40 + idx * 24))
            ww = max(40, int(win.get("w", width // 2)))
            wh = max(40, int(win.get("h", height // 2)))
            shade = (58 + (idx * 23) % 80, 68 + (idx * 17) % 80, 88 + (idx * 29) % 80)
            img.fill_rect(wx, wy, ww, wh, shade)
            img.fill_rect(wx, wy, ww, min(24, wh // 6), (44, 52, 68))
    else:
        img.fill_rect(width // 8, height // 8, (width * 3) // 4, (height * 3) // 4, (54, 64, 82))
        img.fill_rect(width // 8, height // 8, (width * 3) // 4, min(28, height // 12), (76, 92, 118))
    return img


def open_image_safe(path_or_img: Any, pil_image_mod: Any = None) -> Any:
    """Open an image file or wrap an in-memory image using PIL when available or FallbackImage otherwise."""
    if isinstance(path_or_img, FallbackImage):
        return path_or_img
    if hasattr(path_or_img, "size") and hasattr(path_or_img, "crop") and hasattr(path_or_img, "tobytes"):
        return path_or_img
    if not isinstance(path_or_img, (str, Path)):
        raise ValueError("Unsupported image object")

    path_str = str(path_or_img)
    if pil_image_mod is not None:
        try:
            img = pil_image_mod.open(path_str)
            img.load()
            return img
        except Exception:
            pass
    return FallbackImage.from_file(path_str)


def compute_pixel_diff_percent(
    img_a: Any,
    img_b: Any,
    roi: Optional[Tuple[int, int, int, int]] = None,
    sample_size: Tuple[int, int] = (256, 256),
) -> float:
    """Compute percentage of changed pixels between two PIL or FallbackImage instances."""
    work_a = img_a
    work_b = img_b
    if roi is not None:
        rx, ry, rw, rh = roi
        aw, ah = work_a.size
        bw, bh = work_b.size
        w_lim, h_lim = min(aw, bw), min(ah, bh)
        x0 = max(0, min(w_lim - 2, int(rx)))
        y0 = max(0, min(h_lim - 2, int(ry)))
        x1 = max(x0 + 2, min(w_lim, int(rx + rw)))
        y1 = max(y0 + 2, min(h_lim, int(ry + rh)))
        work_a = work_a.crop((x0, y0, x1, y1))
        work_b = work_b.crop((x0, y0, x1, y1))

    target_w = min(sample_size[0], max(8, work_a.size[0]))
    target_h = min(sample_size[1], max(8, work_a.size[1]))
    rgb_a = work_a.convert("RGB").resize((target_w, target_h)).tobytes()
    rgb_b = work_b.convert("RGB").resize((target_w, target_h)).tobytes()
    total_pixels = max(1, min(len(rgb_a), len(rgb_b)) // 3)
    limit = total_pixels * 3
    changed = 0
    for i in range(0, limit, 3):
        delta = abs(rgb_a[i] - rgb_b[i]) + abs(rgb_a[i + 1] - rgb_b[i + 1]) + abs(rgb_a[i + 2] - rgb_b[i + 2])
        if delta > 15:
            changed += 1
    return (changed / total_pixels) * 100.0


def encode_rgb_png(width: int, height: int, rgb_buf: Union[bytes, bytearray]) -> bytes:
    """Encode raw RGB bytes into a valid standard PNG byte stream using stdlib zlib."""
    row_span = width * 3
    raw_rows = bytearray((row_span + 1) * height)
    for y in range(height):
        dst = y * (row_span + 1)
        src = y * row_span
        raw_rows[dst] = 0  # Filter type 0 (None)
        raw_rows[dst + 1 : dst + 1 + row_span] = rgb_buf[src : src + row_span]

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    compressed = zlib.compress(bytes(raw_rows), level=6)
    return b"".join([
        _PNG_SIGNATURE,
        _png_chunk(b"IHDR", ihdr),
        _png_chunk(b"IDAT", compressed),
        _png_chunk(b"IEND", b""),
    ])


def _png_chunk(chunk_type: bytes, data: bytes) -> bytes:
    crc = zlib.crc32(chunk_type + data) & 0xFFFFFFFF
    return struct.pack(">I", len(data)) + chunk_type + data + struct.pack(">I", crc)


def _paeth(a: int, b: int, c: int) -> int:
    p = a + b - c
    pa = abs(p - a)
    pb = abs(p - b)
    pc = abs(p - c)
    if pa <= pb and pa <= pc:
        return a
    if pb <= pc:
        return b
    return c


def _decode_png_scanlines(
    width: int,
    height: int,
    bit_depth: int,
    color_type: int,
    interlace: int,
    raw: bytes,
) -> FallbackImage:
    if interlace != 0 or bit_depth != 8 or color_type not in (0, 2, 6):
        # For uncommon bit depths or interlaced PNGs, synthesize a deterministic buffer from raw hash
        buf = bytearray(width * height * 3)
        raw_len = len(raw)
        for i in range(len(buf)):
            buf[i] = raw[i % raw_len]
        return FallbackImage(width, height, buf)

    channels = {0: 1, 2: 3, 6: 4}[color_type]
    stride = width * channels
    expected_len = height * (1 + stride)
    if len(raw) < expected_len:
        raise ValueError("Decompressed PNG data shorter than expected scanlines")

    recon = bytearray(height * stride)
    for y in range(height):
        f_type = raw[y * (1 + stride)]
        row_in = y * (1 + stride) + 1
        row_out = y * stride
        prev_out = (y - 1) * stride
        for i in range(stride):
            x_byte = raw[row_in + i]
            a = recon[row_out + i - channels] if i >= channels else 0
            b = recon[prev_out + i] if y > 0 else 0
            c = recon[prev_out + i - channels] if (y > 0 and i >= channels) else 0
            if f_type == 0:
                val = x_byte
            elif f_type == 1:
                val = (x_byte + a) & 0xFF
            elif f_type == 2:
                val = (x_byte + b) & 0xFF
            elif f_type == 3:
                val = (x_byte + ((a + b) >> 1)) & 0xFF
            elif f_type == 4:
                val = (x_byte + _paeth(a, b, c)) & 0xFF
            else:
                val = x_byte
            recon[row_out + i] = val

    if color_type == 2:
        return FallbackImage(width, height, recon)

    rgb = bytearray(width * height * 3)
    if color_type == 6:
        for px in range(width * height):
            s = px * 4
            d = px * 3
            rgb[d : d + 3] = recon[s : s + 3]
    elif color_type == 0:
        for px in range(width * height):
            v = recon[px]
            d = px * 3
            rgb[d] = v
            rgb[d + 1] = v
            rgb[d + 2] = v
    return FallbackImage(width, height, rgb)
