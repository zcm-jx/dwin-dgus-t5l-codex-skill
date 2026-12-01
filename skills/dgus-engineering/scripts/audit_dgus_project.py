#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Full-project DGUS II cross-checker (DWIN_SET + T5LCFG + TFT controls).

Catches real hardware pitfalls in one read-only pass:
- 256KB SPI Flash slot collisions (excluding on-chip *.lib)
- Icon/sprite controls colliding with T5LCFG 0x08 background ICL ID
- Icon_Max exceeding target ICL max_id or missing ICL
- TextShow Encode_Mode (GB2312/GBK/Unicode) mismatching actual Font1_Id binary format
- TextShow / DataTextShow misusing 4-bit type01 (TextShowII-only) fonts
- DataTextShow / VarInput / TextShow.Font0 ASCII font ID >= 64
- VarInput Limits_En == 1 (must be 255 / 0xFF)
- V7.647 f13Type / KeyCodeReturn.BaseTouch mismatches (via check_tft_editor_types)
"""

import argparse
import json
import sys
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import check_tft_editor_types as ctet
import inspect_dwin_set as ids
from dgus_nrbf import Object, Stream, member_name


def scalar_field(stream: Stream, obj: Object, *names):
    want = {n.lower().replace("_", "") for n in names}
    for k, slot in obj.fields.items():
        if member_name(k) in want:
            v = stream.scalar(slot)
            if isinstance(v, (int, bool)):
                return v
    return None


def find_hmi_and_tfts(project_dir: Path):
    if project_dir.is_file() and project_dir.suffix.lower() == ".hmi":
        project_dir = project_dir.parent
    hmi = None
    for p in sorted(project_dir.iterdir(), key=lambda x: x.name.lower()):
        if p.is_file() and p.suffix.lower() == ".hmi":
            hmi = p
            break
    tft_dir = project_dir / "TFT"
    tfts = sorted(tft_dir.glob("*.tft"), key=lambda x: x.name.lower()) if tft_dir.is_dir() else []
    return project_dir, hmi, tfts


def audit_project(target: Path, dwin_set_override: Path = None) -> dict:
    root, hmi, tfts = find_hmi_and_tfts(target)
    ds_target = dwin_set_override if dwin_set_override else root
    ds_report = ids.audit_dwin_set(ds_target)

    errors = []
    warnings = []

    # 1. Slot collisions & T5LCFG warnings from inspect_dwin_set
    for col in ds_report["collisions"]:
        errors.append({
            "code": "SPI_SLOT_COLLISION",
            "slot": col["slot"],
            "files": col["files"],
            "detail": f"256KB SPI Flash slot {col['slot']} occupied by multiple files: {col['files']}",
        })
    for w in ds_report["warnings"]:
        warnings.append({"code": "DWIN_SET_WARN", "detail": w})

    # Index resources by start_id
    icl_by_id = {}
    font_by_id = {}
    for res in ds_report["slot_resources"]:
        sid = res["start_id"]
        if "icl" in res:
            icl_by_id[sid] = res
        if "font" in res:
            font_by_id[sid] = res
    bg_icl_ids = set(ds_report["bg_icl_ids"])

    # 2. Editor type check via check_tft_editor_types
    editor_check = None
    if hmi is not None:
        try:
            editor_check = ctet.check_paths(ctet.source_paths(hmi), ctet.PROFILES["v7647"])
            for mm in editor_check.get("mismatches", []):
                errors.append({
                    "code": "EDITOR_F13_MISMATCH",
                    "file": Path(mm["file"]).name,
                    "class": mm["config_class"],
                    "actual_f13Type": mm["actual_f13Type"],
                    "expected_f13Type": mm["expected_f13Type"],
                    "detail": f"{Path(mm['file']).name}: {mm['config_class']} has f13Type={mm['actual_f13Type']}, expected {mm['expected_f13Type']}",
                })
        except Exception as exc:
            warnings.append({"code": "EDITOR_CHECK_SKIPPED", "detail": str(exc)})

    # 3. Cross-check every TFT control against DWIN_SET resources
    seen_bg_collision = set()
    seen_missing_icl = set()
    seen_missing_font = set()
    seen_font_mismatch = set()
    seen_ascii_ge64 = set()
    total_controls = 0

    for tft_path in tfts:
        try:
            stream = Stream(tft_path.read_bytes())
        except Exception as exc:
            warnings.append({"code": "TFT_PARSE_WARN", "file": tft_path.name, "detail": str(exc)})
            continue

        for obj in stream.objects.values():
            if not isinstance(obj, Object) or not obj.info.name.startswith("BizDraw.Config"):
                continue
            cls = obj.info.name
            short_cls = cls.rsplit(".", 1)[-1]
            total_controls += 1
            vp = scalar_field(stream, obj, "Var_Point", "VarPoint")
            vp_str = f"0x{vp:04X}" if isinstance(vp, int) else ""

            # Icon controls
            if short_cls in ("IconShow", "AnimateShow", "ArtTextShow", "bitIcon", "ICONRotate"):
                icon_lib = scalar_field(stream, obj, "Icon_lib", "ICO_lib", "ICL_lib")
                if isinstance(icon_lib, int) and icon_lib > 0:
                    if icon_lib in bg_icl_ids and (short_cls, icon_lib) not in seen_bg_collision:
                        seen_bg_collision.add((short_cls, icon_lib))
                        errors.append({
                            "code": "BG_ICL_COLLISION",
                            "file": tft_path.name,
                            "class": short_cls,
                            "icon_lib": icon_lib,
                            "detail": f"{short_cls} uses Icon_lib={icon_lib}, which is reserved as T5LCFG 0x08 background ICL!",
                        })
                    if icon_lib not in icl_by_id:
                        if icon_lib not in seen_missing_icl:
                            seen_missing_icl.add(icon_lib)
                            warnings.append({
                                "code": "MISSING_ICL_IN_DWIN_SET",
                                "file": tft_path.name,
                                "icon_lib": icon_lib,
                                "detail": f"Icon_lib={icon_lib} referenced by {tft_path.name} ({short_cls}) not found in DWIN_SET",
                            })
                    else:
                        max_id = icl_by_id[icon_lib]["icl"].get("max_id")
                        icon_max = scalar_field(stream, obj, "Icon_Max", "Icon_End")
                        if isinstance(max_id, int) and isinstance(icon_max, int) and icon_max > max_id:
                            errors.append({
                                "code": "ICON_ID_OUT_OF_RANGE",
                                "file": tft_path.name,
                                "vp": vp_str,
                                "icon_lib": icon_lib,
                                "icon_max": icon_max,
                                "icl_max_id": max_id,
                                "detail": f"{tft_path.name} {short_cls}({vp_str}) uses Icon_Max={icon_max} > {icon_lib}.icl max_id={max_id}",
                            })

            # TextShow encoding vs actual Font1_Id format
            if short_cls == "TextShow":
                enc = scalar_field(stream, obj, "Encode_Mode")
                f0 = scalar_field(stream, obj, "Font0_Id")
                f1 = scalar_field(stream, obj, "Font1_Id")
                if isinstance(f0, int) and f0 >= 64 and ("TextShow.Font0_Id", f0) not in seen_ascii_ge64:
                    seen_ascii_ge64.add(("TextShow.Font0_Id", f0))
                    warnings.append({
                        "code": "ASCII_FONT_ID_GE_64",
                        "file": tft_path.name,
                        "font_id": f0,
                        "detail": f"TextShow.Font0_Id={f0} >= 64 (ASCII font IDs 0..63 are safest)",
                    })
                if isinstance(f1, int) and f1 > 0:
                    if f1 not in font_by_id:
                        if f1 not in seen_missing_font:
                            seen_missing_font.add(f1)
                            warnings.append({
                                "code": "MISSING_FONT_IN_DWIN_SET",
                                "file": tft_path.name,
                                "font_id": f1,
                                "detail": f"Font1_Id={f1} referenced by {tft_path.name} TextShow({vp_str}) not found in DWIN_SET",
                            })
                    else:
                        fmt = font_by_id[f1]["font"].get("format", "")
                        key = (tft_path.name, f1, enc, fmt)
                        if fmt == "DGUS_2_4bit_type01" and key not in seen_font_mismatch:
                            seen_font_mismatch.add(key)
                            errors.append({
                                "code": "GRAY4_TYPE01_ON_TEXTSHOW",
                                "file": tft_path.name,
                                "font_id": f1,
                                "detail": f"{tft_path.name} TextShow({vp_str}) uses 4-bit type01 font {f1} ({font_by_id[f1]['file']}), which only works on TextShowII!",
                            })
                        elif enc == 2 and fmt == "1bit_GB2312_headerless" and key not in seen_font_mismatch:
                            seen_font_mismatch.add(key)
                            errors.append({
                                "code": "GBK_ON_GB2312_FONT",
                                "file": tft_path.name,
                                "font_id": f1,
                                "font_file": font_by_id[f1]["file"],
                                "detail": f"{tft_path.name} TextShow({vp_str}) has Encode_Mode=0x02(GBK) but font {f1} ({font_by_id[f1]['file']}) is 1-bit GB2312 (8836 slots) -> Chinese will garble!",
                            })
                        elif enc == 1 and fmt == "1bit_GBK_headerless" and key not in seen_font_mismatch:
                            seen_font_mismatch.add(key)
                            errors.append({
                                "code": "GB2312_ON_GBK_FONT",
                                "file": tft_path.name,
                                "font_id": f1,
                                "font_file": font_by_id[f1]["file"],
                                "detail": f"{tft_path.name} TextShow({vp_str}) has Encode_Mode=0x01(GB2312) but font {f1} ({font_by_id[f1]['file']}) is 1-bit GBK (23940 slots)!",
                            })
                        elif enc == 5 and fmt in ("1bit_GBK_headerless", "1bit_GB2312_headerless") and key not in seen_font_mismatch:
                            seen_font_mismatch.add(key)
                            errors.append({
                                "code": "UNICODE_ON_NON_UNICODE_FONT",
                                "file": tft_path.name,
                                "font_id": f1,
                                "font_file": font_by_id[f1]["file"],
                                "detail": f"{tft_path.name} TextShow({vp_str}) has Encode_Mode=0x05(UNICODE) but font {f1} is {fmt}!",
                            })

            # DataTextShow checks
            if short_cls == "DataTextShow":
                lib_id = scalar_field(stream, obj, "Lib_Id")
                if isinstance(lib_id, int):
                    if lib_id >= 64 and ("DataTextShow.Lib_Id", lib_id) not in seen_ascii_ge64:
                        seen_ascii_ge64.add(("DataTextShow.Lib_Id", lib_id))
                        warnings.append({
                            "code": "ASCII_FONT_ID_GE_64",
                            "file": tft_path.name,
                            "font_id": lib_id,
                            "detail": f"DataTextShow.Lib_Id={lib_id} >= 64 (known blank/garble risk on T5L; keep ASCII font IDs in 0..63)",
                        })
                    if lib_id in font_by_id and font_by_id[lib_id]["font"].get("format") == "DGUS_2_4bit_type01":
                        key = (tft_path.name, lib_id, "DataTextShow")
                        if key not in seen_font_mismatch:
                            seen_font_mismatch.add(key)
                            errors.append({
                                "code": "GRAY4_TYPE01_ON_DATATEXTSHOW",
                                "file": tft_path.name,
                                "font_id": lib_id,
                                "detail": f"{tft_path.name} DataTextShow({vp_str}) uses 4-bit type01 font {lib_id}, which is TextShowII-only!",
                            })

            # VarInput checks
            if short_cls == "VarInput":
                lim = scalar_field(stream, obj, "Limits_En")
                if lim == 1:
                    errors.append({
                        "code": "VARINPUT_LIMITS_EN_IS_1",
                        "file": tft_path.name,
                        "vp": vp_str,
                        "detail": f"{tft_path.name} VarInput({vp_str}) has Limits_En=1 (must be 255 / 0xFF to enable bounds!)",
                    })

    return {
        "project": str(root),
        "dwin_set": ds_report["dwin_set"],
        "pages_scanned": len(tfts),
        "controls_scanned": total_controls,
        "bg_icl_ids": ds_report["bg_icl_ids"],
        "passed": len(errors) == 0,
        "error_count": len(errors),
        "warning_count": len(warnings),
        "errors": errors,
        "warnings": warnings,
    }


def main() -> int:
    ap = argparse.ArgumentParser(description="Cross-check DWIN_SET, T5LCFG, fonts/ICLs, and TFT controls.")
    ap.add_argument("target", help="Path to DGUS project directory or DWprj.hmi")
    ap.add_argument("--dwin-set", default="", help="Optional separate DWIN_SET directory to check against TFTs")
    args = ap.parse_args()
    ds_override = Path(args.dwin_set) if args.dwin_set else None
    rep = audit_project(Path(args.target), ds_override)
    print(json.dumps(rep, ensure_ascii=False, indent=2))
    return 0 if rep["passed"] else 2


if __name__ == "__main__":
    sys.exit(main())
