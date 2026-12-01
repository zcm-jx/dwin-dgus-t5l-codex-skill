#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Audit a DWIN DGUS II project or DWIN_SET directory in one command.

Inspects:
1. T5LCFG*.CFG (background ICL ID 0x08, direction, buzzer, baud, auto_upload)
2. 256KB SPI Flash slot occupancy for all numeric-prefixed fonts/ICLs/LIBs + collisions
3. Binary header sniffing for ICLs (DGUS_3) and fonts (DGUS_2 4bit type01/type02, HZK, 1bit Unicode BMP)
4. 22_Config.bin non-zero VP ranges (to avoid VP initialization conflicts)
5. Free slots in 16..63 and recommended icon ICL / Unicode font slots
"""

import argparse
import json
import math
import re
import struct
import sys
from pathlib import Path

SLOT_BYTES = 262144  # 256 KiB per T5L SPI Flash ID slot
NUM_PREFIX_RE = re.compile(r"^(\d+)(?:[^0-9].*|\.[^.]+)$")


def parse_t5lcfg(path: Path) -> dict:
    data = path.read_bytes()
    info = {
        "file": path.name,
        "size": len(data),
        "magic_ok": data[:5] == b"T5LC1",
    }
    if len(data) < 32:
        info["error"] = "CFG shorter than 32 bytes"
        return info
    sys_cfg = data[0x05]
    baud_div = int.from_bytes(data[0x0A:0x0C], "big")
    info.update({
        "sys_cfg_hex": f"0x{sys_cfg:02X}",
        "direction": sys_cfg & 0x03,
        "direction_deg": (sys_cfg & 0x03) * 90,
        "standby_backlight": bool(sys_cfg & 0x04),
        "touch_beep_enabled": bool(sys_cfg & 0x08),
        "auto_upload": bool(sys_cfg & 0x10),
        "load_22_bin": bool(sys_cfg & 0x20),
        "uart2_crc": bool(sys_cfg & 0x80),
        "wae_lib_id": data[0x07],
        "bg_icl_id": data[0x08],
        "uart2_baud_approx": round(3225600 / baud_div) if baud_div else None,
        "power_off_save_0x37": (len(data) > 0x37 and data[0x37] == 0x5A),
    })
    return info


def peek_icl(path: Path) -> dict:
    try:
        head = path.read_bytes()[:16]
    except OSError as exc:
        return {"error": str(exc)}
    if len(head) < 16 or head[:6] != b"DGUS_3":
        return {"valid_dgus3": False}
    data_len = int.from_bytes(head[8:12], "big")
    file_type = head[12]
    max_id = int.from_bytes(head[13:15], "big")
    return {
        "valid_dgus3": True,
        "file_type": f"0x{file_type:02X}",
        "max_id": max_id,
        "data_length": data_len,
    }


def sniff_font(path: Path, size: int) -> dict:
    try:
        with path.open("rb") as f:
            head = f.read(2048)
    except OSError as exc:
        return {"error": str(exc)}

    if head[:6] == b"DGUS_2" and len(head) >= 24:
        ftype = head[12]
        if ftype == 1:
            return {
                "format": "DGUS_2_4bit_type01",
                "cell_w": head[20],
                "cell_h": head[21],
                "only_for": "TextShowII",
            }
        if ftype == 2:
            sizes = []
            # type02 directory starts at 0x10 (up to 2048B), scan non-zero 4-byte offsets / size records
            for s in range(4, 128):
                off = 0x10 + s * 4
                if off + 4 <= len(head):
                    val = struct.unpack(">I", head[off:off + 4])[0]
                    if val != 0 and val < size:
                        sizes.append(s)
            return {
                "format": "DGUS_2_4bit_type02_multisize",
                "entries_hint": len(sizes),
                "note": "DGUS_2 4bit multisize grayscale (TextShowII; verify DataTextShow kernel compatibility)",
            }
        return {"format": f"DGUS_2_type{ftype:02X}"}

    if path.suffix.lower() == ".hzk" or size == 3082752:
        return {"format": "1bit_ASCII_HZK_61sizes"}

    bpg_sizes = {
        18: "12x12", 24: "12x12/16x12", 28: "14x14", 32: "16x16",
        54: "18x18", 60: "20x20", 72: "24x24", 104: "26x26",
        112: "28x28", 128: "32x32", 200: "40x40", 288: "48x48",
    }

    # Check common 1-bit Unicode BMP sizes (65536 * ceil(W/8) * H)
    if size % 65536 == 0 and size > 0:
        bpg = size // 65536
        return {
            "format": "1bit_Unicode_BMP_headerless",
            "bytes_per_glyph": bpg,
            "size_guess": bpg_sizes.get(bpg),
            "required_encode_mode": "0x05 (UNICODE)",
        }

    # Check common DWIN partial Unicode CJK subset (0x4E00..0x80FF = 13,056 glyphs)
    if size % 13056 == 0 and size > 0:
        bpg = size // 13056
        return {
            "format": "1bit_Unicode_Subset_4E00_80FF",
            "bytes_per_glyph": bpg,
            "size_guess": bpg_sizes.get(bpg),
            "required_encode_mode": "0x05 (UNICODE, partial CJK 4E00-80FF)",
        }

    # Check GBK 1-bit (23940 slots, 190/zone)
    if size % 23940 == 0 and size > 0:
        bpg = size // 23940
        return {
            "format": "1bit_GBK_headerless",
            "bytes_per_glyph": bpg,
            "size_guess": bpg_sizes.get(bpg),
            "required_encode_mode": "0x02 (GBK)",
        }

    # Check GB2312 1-bit (94x94 = 8836 slots, 94/zone)
    if size % 8836 == 0 and size > 0:
        bpg = size // 8836
        return {
            "format": "1bit_GB2312_headerless",
            "bytes_per_glyph": bpg,
            "size_guess": bpg_sizes.get(bpg),
            "required_encode_mode": "0x01 (GB2312 - DO NOT use 0x02 GBK or Chinese garbles!)",
        }

    return {"format": "unknown_bin"}


def parse_22_config(path: Path) -> dict:
    data = path.read_bytes()
    words = len(data) // 2
    ranges = []
    start = None
    for w in range(words):
        val = (data[w * 2] << 8) | data[w * 2 + 1]
        if val != 0:
            if start is None:
                start = w
        else:
            if start is not None:
                ranges.append((start, w - 1))
                start = None
    if start is not None:
        ranges.append((start, words - 1))
    formatted = [
        f"0x{a:04X}" if a == b else f"0x{a:04X}..0x{b:04X}"
        for a, b in ranges[:30]
    ]
    return {
        "file": path.name,
        "size": len(data),
        "nonzero_vp_ranges_count": len(ranges),
        "nonzero_vp_ranges": formatted,
    }


def resolve_dwin_set(target: Path) -> Path:
    if (target / "DWIN_SET").is_dir():
        return target / "DWIN_SET"
    return target


def audit_dwin_set(target: Path) -> dict:
    dwin_set = resolve_dwin_set(target)
    if not dwin_set.is_dir():
        raise FileNotFoundError(f"Directory not found: {dwin_set}")

    cfgs = []
    resources = []
    onchip_nor_libs = []
    slot_owners = {}
    special_files = []
    cfg22 = None
    jpg_ids = []

    for entry in sorted(dwin_set.iterdir(), key=lambda p: p.name.lower()):
        if not entry.is_file():
            continue
        name = entry.name
        lower = name.lower()
        size = entry.stat().st_size

        if lower.startswith("t5lcfg") and lower.endswith(".cfg"):
            cfgs.append(parse_t5lcfg(entry))
            continue

        if lower.endswith((".jpg", ".jpeg")):
            stem = entry.stem
            if stem.isdigit():
                jpg_ids.append(int(stem))
            continue

        if lower.endswith((".png", ".bmp", ".cfg", ".crc", ".ini", ".zip")):
            continue

        # *.lib resides in T5L on-chip 512KB NOR user database (ID 0..127), separate from external SPI Flash slots
        if lower.endswith(".lib"):
            onchip_nor_libs.append({"file": name, "size": size})
            continue

        if lower.startswith("22") and lower.endswith(".bin"):
            cfg22 = parse_22_config(entry)
            special_files.append({"file": name, "size": size})
            continue

        if lower.startswith(("t5l", "12", "13", "14", "15")) and lower.endswith(".bin"):
            special_files.append({"file": name, "size": size})
            continue

        m = NUM_PREFIX_RE.match(name)
        if not m:
            special_files.append({"file": name, "size": size})
            continue

        start_id = int(m.group(1))
        if start_id in (12, 13, 14, 15, 22) and lower.endswith(".bin"):
            special_files.append({"file": name, "size": size})
            continue

        slots = max(1, math.ceil(size / SLOT_BYTES))
        end_id = start_id + slots - 1
        rec = {
            "file": name,
            "size": size,
            "start_id": start_id,
            "end_id": end_id,
            "slots_256k": slots,
        }
        if lower.endswith(".icl"):
            rec["icl"] = peek_icl(entry)
        elif lower.endswith((".bin", ".hzk", ".dzk")):
            rec["font"] = sniff_font(entry, size)
        resources.append(rec)

        for sid in range(start_id, end_id + 1):
            slot_owners.setdefault(sid, []).append(name)

    collisions = [
        {"slot": sid, "files": owners}
        for sid, owners in sorted(slot_owners.items())
        if len(owners) > 1
    ]

    warnings = []
    bg_ids = sorted({c["bg_icl_id"] for c in cfgs if "bg_icl_id" in c})
    for bg_id in bg_ids:
        owners = slot_owners.get(bg_id, [])
        if not owners:
            warnings.append(f"T5LCFG bg_icl_id={bg_id} has no matching {bg_id}*.icl in DWIN_SET")
        else:
            for fn in owners:
                if not fn.lower().endswith(".icl"):
                    warnings.append(f"T5LCFG bg_icl_id={bg_id} occupied by non-ICL file: {fn}")

    occupied = set(slot_owners.keys()) | set(bg_ids)
    free_16_63 = [s for s in range(16, 64) if s not in occupied]
    free_34_63 = [s for s in range(34, 64) if s not in occupied]

    return {
        "dwin_set": str(dwin_set),
        "t5lcfg": cfgs,
        "bg_icl_ids": bg_ids,
        "loose_jpg_pages": {
            "count": len(jpg_ids),
            "min_id": min(jpg_ids) if jpg_ids else None,
            "max_id": max(jpg_ids) if jpg_ids else None,
        },
        "slot_resources": resources,
        "onchip_nor_libs": onchip_nor_libs,
        "config_22_bin": cfg22,
        "other_files": special_files,
        "collisions": collisions,
        "warnings": warnings,
        "free_slots_16_63": free_16_63[:16],
        "recommended_icon_icl_slot": free_34_63[0] if free_34_63 else (free_16_63[0] if free_16_63 else None),
    }


def main() -> int:
    ap = argparse.ArgumentParser(description="Audit DWIN_SET T5LCFG, fonts, ICLs, 22_Config.bin, and 256KB slot occupancy.")
    ap.add_argument("target", help="Path to DGUS project root or DWIN_SET directory")
    args = ap.parse_args()
    report = audit_dwin_set(Path(args.target))
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 2 if report["collisions"] else 0


if __name__ == "__main__":
    sys.exit(main())
