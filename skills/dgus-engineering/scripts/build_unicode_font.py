#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Generate a DWIN DGUS 1-bit Unicode BMP font binary (Encode_Mode=0x05).

DGUS 1-bit Unicode font format:
- Headerless fixed-stride array of 65,536 BMP codepoints (U+0000..U+FFFF).
- Each glyph occupies ceil(width / 8) * height bytes, MSB-first per row.
- File size = 65536 * ceil(width / 8) * height bytes (e.g. 24x24 -> 4,718,592 B = 18 slots of 256KB).
"""

import argparse
import json
import math
import sys
from pathlib import Path
from PIL import Image, ImageDraw, ImageFont

DEFAULT_RANGES = [
    (0x0021, 0x007F),  # Printable ASCII
    (0x00A0, 0x0250),  # Latin-1 Supplement & Extended-A
    (0x2000, 0x2700),  # General punctuation, arrows, symbols
    (0x3000, 0x3100),  # CJK symbols, Hiragana, Katakana
    (0x4E00, 0x9FA6),  # CJK Unified Ideographs
    (0xFF00, 0xFFF0),  # Fullwidth ASCII & punctuation
]


def parse_ranges(spec: str):
    if spec.strip().lower() == "full":
        return [(0x0021, 0x10000)]
    out = []
    for part in spec.split(","):
        part = part.strip()
        if not part:
            continue
        if "-" in part:
            a, b = part.split("-", 1)
            out.append((int(a, 16), int(b, 16) + 1))
        else:
            v = int(part, 16)
            out.append((v, v + 1))
    return out


def build_font(
    out_path: Path,
    width: int,
    height: int,
    font_path: str,
    font_size: int,
    baseline: int,
    threshold: int,
    ranges,
    preview_path: Path = None,
    sample_text: str = "DWIN_WiFi_5G 测试 0123 ABC xyz",
) -> dict:
    bpr = math.ceil(width / 8)
    char_bytes = bpr * height
    font = ImageFont.truetype(font_path, font_size)

    buf = bytearray(65536 * char_bytes)
    canvas = Image.new("L", (width, height), 0)
    draw = ImageDraw.Draw(canvas)

    rendered = 0
    for start, end in ranges:
        for cp in range(max(0, start), min(0x10000, end)):
            ch = chr(cp)
            draw.rectangle((0, 0, width - 1, height - 1), fill=0)
            bbox = draw.textbbox((0, 0), ch, font=font)
            if not bbox:
                continue
            gw = bbox[2] - bbox[0]
            gh = bbox[3] - bbox[1]
            if gw <= 0 or gh <= 0:
                continue
            ox = 1 if gw <= width - 2 else (width - gw) // 2
            draw.text((ox, baseline), ch, font=font, fill=255, anchor="ls")
            px = canvas.tobytes()
            off = cp * char_bytes
            for y in range(height):
                row_off = y * width
                out_row = off + y * bpr
                for bx in range(bpr):
                    byte_val = 0
                    base_x = bx * 8
                    for bit in range(8):
                        xx = base_x + bit
                        if xx < width and px[row_off + xx] >= threshold:
                            byte_val |= (0x80 >> bit)
                    buf[out_row + bx] = byte_val
            rendered += 1

    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_bytes(buf)

    if preview_path is not None:
        strip_w = max(480, len(sample_text) * (width + 4) + 32)
        strip = Image.new("RGB", (strip_w, height + 36), (15, 23, 42))
        cx = 16
        for ch in sample_text:
            cp = ord(ch)
            if cp == 0x20:
                cx += max(6, width // 3)
                continue
            off = cp * char_bytes
            max_x = 0
            for y in range(height):
                for x in range(width):
                    if buf[off + y * bpr + (x >> 3)] & (0x80 >> (x & 7)):
                        if cx + x < strip_w:
                            strip.putpixel((cx + x, 18 + y), (248, 250, 252))
                        if x > max_x:
                            max_x = x
            cx += (max_x + 3) if max_x > 0 else max(8, width // 2)
        preview_path.parent.mkdir(parents=True, exist_ok=True)
        strip.save(preview_path)

    return {
        "output": str(out_path),
        "width": width,
        "height": height,
        "bytes_per_glyph": char_bytes,
        "total_bytes": len(buf),
        "slots_256k": math.ceil(len(buf) / 262144),
        "rendered_glyphs": rendered,
        "font_source": font_path,
        "font_size": font_size,
        "baseline": baseline,
        "threshold": threshold,
        "preview": str(preview_path) if preview_path else None,
    }


def main() -> int:
    ap = argparse.ArgumentParser(description="Build DGUS 1-bit Unicode BMP font binary (Encode_Mode=0x05).")
    ap.add_argument("--out", required=True, help="Output .bin path (e.g. DWIN_SET/48_Unicode_24x24.bin)")
    ap.add_argument("--width", type=int, default=24, help="Glyph canvas width in pixels (default: 24)")
    ap.add_argument("--height", type=int, default=24, help="Glyph canvas height in pixels (default: 24)")
    ap.add_argument("--font", default=r"C:\Windows\Fonts\msyh.ttc", help="Source TTF/OTF/TTC font path")
    ap.add_argument("--font-size", type=int, default=None, help="FreeType point size (default: round(height * 0.83))")
    ap.add_argument("--baseline", type=int, default=None, help="Baseline Y coordinate (default: round(height * 0.79))")
    ap.add_argument("--threshold", type=int, default=110, help="1-bit binarization threshold 0..255 (default: 110)")
    ap.add_argument("--ranges", default="", help="Hex ranges like '0021-007E,4E00-9FA5' or 'full' (default: CJK+Latin)")
    ap.add_argument("--preview", default="", help="Optional PNG path to save rendered sample strip")
    ap.add_argument("--sample", default="DWIN_WiFi_5G 测试 0123 ABC xyz", help="Sample text for preview strip")
    args = ap.parse_args()

    fsize = args.font_size if args.font_size is not None else max(8, round(args.height * 0.83))
    baseline = args.baseline if args.baseline is not None else max(6, round(args.height * 0.79))
    ranges = parse_ranges(args.ranges) if args.ranges else DEFAULT_RANGES
    preview = Path(args.preview) if args.preview else None

    info = build_font(
        out_path=Path(args.out),
        width=args.width,
        height=args.height,
        font_path=args.font,
        font_size=fsize,
        baseline=baseline,
        threshold=args.threshold,
        ranges=ranges,
        preview_path=preview,
        sample_text=args.sample,
    )
    print(json.dumps(info, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
