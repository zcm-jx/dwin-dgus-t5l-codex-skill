#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Unified CLI generator for DWIN DGUS II fonts.

Supported modes:
  - unicode-1bit : Headerless 1-bit Unicode BMP (65536 glyphs, Encode_Mode=0x05)
  - gbk-1bit     : Headerless 1-bit GBK (23940 glyphs, Encode_Mode=0x02)
  - gb2312-1bit  : Headerless 1-bit GB2312 (8836 glyphs, Encode_Mode=0x01)
  - gray4-ascii  : DGUS_2 type01 4-bit grayscale single-size ASCII (TextShowII only)
"""

import argparse
import json
import math
import struct
import sys
from pathlib import Path
from PIL import Image, ImageDraw, ImageFont

DEFAULT_UNICODE_RANGES = [
    (0x0021, 0x007F),
    (0x00A0, 0x0250),
    (0x2000, 0x2700),
    (0x3000, 0x3100),
    (0x4E00, 0x9FA6),
    (0xFF00, 0xFFF0),
]


def crc16_ansi(data: bytes) -> int:
    crc = 0xFFFF
    for b in data:
        crc ^= b
        for _ in range(8):
            crc = ((crc >> 1) ^ 0xA001) if (crc & 1) else (crc >> 1)
    return crc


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


def render_1bit_glyph(draw, canvas, ch: str, font, width: int, height: int, baseline: int, threshold: int):
    bpr = math.ceil(width / 8)
    draw.rectangle((0, 0, width - 1, height - 1), fill=0)
    bbox = draw.textbbox((0, 0), ch, font=font)
    if not bbox:
        return None
    gw = bbox[2] - bbox[0]
    gh = bbox[3] - bbox[1]
    if gw <= 0 or gh <= 0:
        return None
    ox = 1 if gw <= width - 2 else (width - gw) // 2
    draw.text((ox, baseline), ch, font=font, fill=255, anchor="ls")
    px = canvas.tobytes()
    out = bytearray(bpr * height)
    for y in range(height):
        row_off = y * width
        out_row = y * bpr
        for bx in range(bpr):
            byte_val = 0
            base_x = bx * 8
            for bit in range(8):
                xx = base_x + bit
                if xx < width and px[row_off + xx] >= threshold:
                    byte_val |= (0x80 >> bit)
            out[out_row + bx] = byte_val
    return out


def save_1bit_preview(buf: bytes, width: int, height: int, mode: str, sample: str, preview_path: Path):
    bpr = math.ceil(width / 8)
    char_bytes = bpr * height
    strip_w = max(480, len(sample) * (width + 4) + 32)
    strip = Image.new("RGB", (strip_w, height + 36), (15, 23, 42))
    cx = 16
    for ch in sample:
        if ch == " ":
            cx += max(6, width // 3)
            continue
        slot = None
        if mode == "unicode-1bit":
            slot = ord(ch)
        elif mode == "gb2312-1bit":
            try:
                raw = ch.encode("gb2312")
                if len(raw) == 2 and 0xA1 <= raw[0] <= 0xFE and 0xA1 <= raw[1] <= 0xFE:
                    slot = (raw[0] - 0xA1) * 94 + (raw[1] - 0xA1)
            except UnicodeEncodeError:
                pass
        elif mode == "gbk-1bit":
            try:
                raw = ch.encode("gbk")
                if len(raw) == 2 and 0x81 <= raw[0] <= 0xFE and 0x40 <= raw[1] <= 0xFE and raw[1] != 0x7F:
                    lo = raw[1] - 0x40 - (1 if raw[1] > 0x7F else 0)
                    slot = (raw[0] - 0x81) * 190 + lo
            except UnicodeEncodeError:
                pass
        if slot is None:
            cx += max(8, width // 2)
            continue
        off = slot * char_bytes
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


def build_1bit(mode: str, out_path: Path, width: int, height: int, font_path: str,
               font_size: int, baseline: int, threshold: int, ranges, preview_path: Path, sample: str) -> dict:
    bpr = math.ceil(width / 8)
    char_bytes = bpr * height
    font = ImageFont.truetype(font_path, font_size)
    canvas = Image.new("L", (width, height), 0)
    draw = ImageDraw.Draw(canvas)

    if mode == "unicode-1bit":
        total_slots = 65536
        buf = bytearray(total_slots * char_bytes)
        rendered = 0
        for start, end in ranges:
            for cp in range(max(0, start), min(0x10000, end)):
                g = render_1bit_glyph(draw, canvas, chr(cp), font, width, height, baseline, threshold)
                if g is not None:
                    off = cp * char_bytes
                    buf[off:off + char_bytes] = g
                    rendered += 1
        enc_hint = "0x05 (UNICODE)"
    elif mode == "gb2312-1bit":
        total_slots = 94 * 94
        buf = bytearray(total_slots * char_bytes)
        rendered = 0
        for hi in range(0xA1, 0xFF):
            for lo in range(0xA1, 0xFF):
                try:
                    ch = bytes([hi, lo]).decode("gb2312")
                except UnicodeDecodeError:
                    continue
                g = render_1bit_glyph(draw, canvas, ch, font, width, height, baseline, threshold)
                if g is not None:
                    slot = (hi - 0xA1) * 94 + (lo - 0xA1)
                    off = slot * char_bytes
                    buf[off:off + char_bytes] = g
                    rendered += 1
        enc_hint = "0x01 (GB2312)"
    elif mode == "gbk-1bit":
        total_slots = 126 * 190
        buf = bytearray(total_slots * char_bytes)
        rendered = 0
        for hi in range(0x81, 0xFF):
            for lo in range(0x40, 0xFF):
                if lo == 0x7F:
                    continue
                try:
                    ch = bytes([hi, lo]).decode("gbk")
                except UnicodeDecodeError:
                    continue
                g = render_1bit_glyph(draw, canvas, ch, font, width, height, baseline, threshold)
                if g is not None:
                    lo_idx = lo - 0x40 - (1 if lo > 0x7F else 0)
                    slot = (hi - 0x81) * 190 + lo_idx
                    off = slot * char_bytes
                    buf[off:off + char_bytes] = g
                    rendered += 1
        enc_hint = "0x02 (GBK)"
    else:
        raise ValueError(f"Unsupported 1-bit mode: {mode}")

    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_bytes(buf)
    if preview_path is not None:
        save_1bit_preview(buf, width, height, mode, sample, preview_path)

    return {
        "mode": mode,
        "output": str(out_path),
        "width": width,
        "height": height,
        "total_slots": total_slots,
        "bytes_per_glyph": char_bytes,
        "total_bytes": len(buf),
        "slots_256k": math.ceil(len(buf) / 262144),
        "rendered_glyphs": rendered,
        "encode_mode": enc_hint,
        "preview": str(preview_path) if preview_path else None,
    }


def build_gray4_ascii(out_path: Path, width: int, height: int, font_path: str,
                      font_size: int, baseline: int, preview_path: Path, sample: str) -> dict:
    if width % 2 != 0:
        raise ValueError("gray4-ascii width must be even (2 pixels per byte)")
    glyph_bytes = (width * height) // 2
    font = ImageFont.truetype(font_path, font_size)
    canvas = Image.new("L", (width, height), 0)
    draw = ImageDraw.Draw(canvas)

    header = bytearray(0x100)
    index_tbl = bytearray(256 * 5)
    glyph_data = bytearray()
    data_start = 0x100 + 256 * 5  # 0x600
    rendered = 0

    for code in range(0x20, 0x7F):
        ch = chr(code)
        draw.rectangle((0, 0, width - 1, height - 1), fill=0)
        if code == 0x20:
            adv = max(4, round(width * 0.35))
            packed = bytes(glyph_bytes)
        else:
            bbox = draw.textbbox((0, 0), ch, font=font)
            if not bbox or bbox[2] <= bbox[0]:
                continue
            gw = bbox[2] - bbox[0]
            ox = 1 - bbox[0] if (gw + 2) <= width else (width - gw) // 2 - bbox[0]
            draw.text((ox, baseline), ch, font=font, fill=255, anchor="ls")
            px = canvas.tobytes()
            packed = bytearray(glyph_bytes)
            for y in range(height):
                row_off = y * width
                out_row = y * (width // 2)
                for x in range(0, width, 2):
                    hi = px[row_off + x] >> 4
                    lo = px[row_off + x + 1] >> 4
                    packed[out_row + (x >> 1)] = (hi << 4) | lo
            adv = min(width, max(2, gw + 2))

        addr = data_start + len(glyph_data)
        glyph_data.extend(packed)
        entry_off = code * 5
        index_tbl[entry_off] = adv
        struct.pack_into(">I", index_tbl, entry_off + 1, 0xF0000000 | addr)
        rendered += 1

    body = header + index_tbl + glyph_data
    body[0:6] = b"DGUS_2"
    struct.pack_into(">I", body, 8, len(body) - 8)
    body[12] = 0x01                      # type01 single-size 4-bit
    struct.pack_into(">H", body, 13, rendered)
    body[15] = 0x00
    body[16] = 0x00
    body[17] = 0x80
    body[18] = 0x00
    body[19] = 0x04                      # 4-bit grayscale
    body[20] = width
    body[21] = height
    body[22] = 0x01                      # ASCII charset
    crc = crc16_ansi(bytes(body[8:]))
    struct.pack_into("<H", body, 6, crc)

    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_bytes(body)

    if preview_path is not None:
        strip_w = max(480, len(sample) * (width + 2) + 32)
        strip = Image.new("RGB", (strip_w, height + 36), (15, 23, 42))
        cx = 16
        for ch in sample:
            code = ord(ch)
            if code >= 256:
                continue
            eo = 0x100 + code * 5
            adv = body[eo]
            val = struct.unpack_from(">I", body, eo + 1)[0]
            flag, addr = val >> 28, val & 0x0FFFFFFF
            if flag == 0xF and addr > 0:
                g = Image.new("L", (width, height), 0)
                gpx = g.load()
                for y in range(height):
                    ro = addr + y * (width // 2)
                    for x in range(0, width, 2):
                        bv = body[ro + (x >> 1)]
                        gpx[x, y] = ((bv >> 4) & 0x0F) * 17
                        gpx[x + 1, y] = (bv & 0x0F) * 17
                strip.paste(Image.new("RGB", (width, height), (248, 250, 252)), (cx, 18), g)
            cx += adv if adv > 0 else max(6, width // 3)
        preview_path.parent.mkdir(parents=True, exist_ok=True)
        strip.save(preview_path)

    return {
        "mode": "gray4-ascii",
        "format": "DGUS_2_4bit_type01",
        "only_for": "TextShowII",
        "output": str(out_path),
        "width": width,
        "height": height,
        "total_bytes": len(body),
        "slots_256k": math.ceil(len(body) / 262144),
        "rendered_glyphs": rendered,
        "crc_le": f"0x{crc:04X}",
        "preview": str(preview_path) if preview_path else None,
    }


def main() -> int:
    ap = argparse.ArgumentParser(description="Unified DWIN DGUS II font generator CLI.")
    ap.add_argument("--mode", required=True, choices=["unicode-1bit", "gbk-1bit", "gb2312-1bit", "gray4-ascii"])
    ap.add_argument("--out", required=True, help="Output .bin path")
    ap.add_argument("--width", type=int, default=24, help="Glyph canvas width in pixels (default: 24)")
    ap.add_argument("--height", type=int, default=24, help="Glyph canvas height in pixels (default: 24)")
    ap.add_argument("--font", default=r"C:\Windows\Fonts\msyh.ttc", help="Source TTF/OTF/TTC font path")
    ap.add_argument("--font-size", type=int, default=None, help="FreeType point size (default: round(height * 0.83))")
    ap.add_argument("--baseline", type=int, default=None, help="Baseline Y (default: round(height * 0.79))")
    ap.add_argument("--threshold", type=int, default=110, help="1-bit threshold 0..255 (default: 110)")
    ap.add_argument("--ranges", default="", help="Hex ranges for unicode-1bit (e.g. '0021-007E,4E00-9FA5' or 'full')")
    ap.add_argument("--preview", default="", help="Optional PNG path to save sample glyph strip")
    ap.add_argument("--sample", default="", help="Optional sample string for preview")
    args = ap.parse_args()

    fsize = args.font_size if args.font_size is not None else max(8, round(args.height * 0.83))
    baseline = args.baseline if args.baseline is not None else max(6, round(args.height * 0.79))
    preview = Path(args.preview) if args.preview else None
    sample = args.sample or ("PRESS START 0123.45V" if args.mode == "gray4-ascii" else "DWIN测试 温度报警 0123")

    if args.mode == "gray4-ascii":
        info = build_gray4_ascii(Path(args.out), args.width, args.height, args.font, fsize, baseline, preview, sample)
    else:
        ranges = parse_ranges(args.ranges) if args.ranges else DEFAULT_UNICODE_RANGES
        info = build_1bit(args.mode, Path(args.out), args.width, args.height, args.font, fsize, baseline, args.threshold, ranges, preview, sample)
    print(json.dumps(info, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
