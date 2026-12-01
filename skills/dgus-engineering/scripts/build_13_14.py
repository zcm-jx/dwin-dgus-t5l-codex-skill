#!/usr/bin/env python3
"""Headless DGUS 13TouchFile.bin / 14ShowFile.bin compiler backed by official DwinTerminal.dll.

Invokes the installed 32-bit DWIN DGUS Tool assembly (BuildInputBinFile / BuildShowBinFile)
inside an isolated temp sandbox so all 47+ DGUS controls stay bit-for-bit identical to
clicking "Generate" in DGUS Tool, without mutating 22_Config.bin or coords_13.json unless
explicitly requested.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

PS_X86 = Path(r"C:\Windows\SysWOW64\WindowsPowerShell\v1.0\powershell.exe")
WORKER_PS1 = Path(__file__).resolve().with_name("build_13_14_worker.ps1")

DEFAULT_SEARCH_ROOTS = [
    Path(r"D:\\"),
    Path(r"C:\\"),
]


def discover_dgus_dirs() -> list[Path]:
    """Find installed DGUS directories containing both DwinTerminal.dll and DWINDLL.dll."""
    found: list[Path] = []
    seen: set[str] = set()

    def _add(d: Path) -> None:
        key = str(d.resolve()).lower()
        if key in seen:
            return
        if (d / "DwinTerminal.dll").is_file() and (d / "DWINDLL.dll").is_file():
            seen.add(key)
            found.append(d.resolve())

    env_dir = os.environ.get("DGUS_TOOL_DIR")
    if env_dir:
        _add(Path(env_dir))

    for root in DEFAULT_SEARCH_ROOTS:
        if not root.is_dir():
            continue
        try:
            entries = list(root.iterdir())
        except OSError:
            continue
        for entry in entries:
            if not entry.is_dir() or "dgus" not in entry.name.lower():
                continue
            _add(entry)
            try:
                for sub in entry.iterdir():
                    if sub.is_dir():
                        _add(sub)
            except OSError:
                pass
    return found


def select_dgus_dir(explicit: str | None, pro_version: str | None) -> tuple[Path, str]:
    """Select the best matching DGUS tool directory for a project's ProVersion."""
    if explicit:
        p = Path(explicit).resolve()
        if not (p / "DwinTerminal.dll").is_file():
            raise FileNotFoundError(f"DwinTerminal.dll not found in --dgus-dir: {p}")
        return p, "explicit"

    candidates = discover_dgus_dirs()
    if not candidates:
        raise FileNotFoundError(
            "No DWIN DGUS installation found (need DwinTerminal.dll + DWINDLL.dll). "
            "Pass --dgus-dir <path> or set DGUS_TOOL_DIR."
        )

    def _rank(d: Path) -> tuple[int, int, float, int]:
        low = str(d).lower()
        is_copy = 1 if ("副本" in low or "copy" in low or "bak" in low) else 0
        # Prefer dedicated D:\ / C:\ tool installs over copies nested inside project folders
        is_nested_project = 0 if (len(d.parts) <= 3 and d.drive.upper() in ("D:", "C:")) else 1
        mtime = (d / "DwinTerminal.dll").stat().st_mtime
        return (is_copy, is_nested_project, -mtime, len(str(d)))

    if pro_version:
        pv = re.sub(r"\D+", "", str(pro_version))
        if pv:
            exact = [
                d for d in candidates
                if re.search(rf"(?:v7|v|_|\b){re.escape(pv)}(?:\b|[^0-9])", str(d), re.I)
            ]
            if exact:
                exact.sort(key=_rank)
                return exact[0], f"auto(ProVersion={pv})"

    # Fallback: prefer 7647 if present, else newest installed
    v7647 = [d for d in candidates if "7647" in str(d)]
    if v7647:
        v7647.sort(key=_rank)
        return v7647[0], "fallback(7647)"
    candidates.sort(key=_rank)
    return candidates[0], "fallback(newest)"


def read_text_compat(path: Path) -> str:
    raw = path.read_bytes()
    for enc in ("utf-8-sig", "gb18030", "gbk", "latin1"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("gb18030", errors="replace")


def parse_hmi_project(hmi_path: Path) -> dict[str, Any]:
    proj_dir = hmi_path.parent
    tft_dir = proj_dir / "TFT"
    if not tft_dir.is_dir():
        raise FileNotFoundError(f"TFT directory not found next to {hmi_path}: {tft_dir}")

    section = ""
    width, height = 0, 0
    var_count, version_bh = 64, 0
    pro_version: str | None = None
    pages: list[dict[str, Any]] = []

    for raw in read_text_compat(hmi_path).splitlines():
        line = raw.strip()
        if not line or line.startswith(";") or line.startswith("#"):
            continue
        if line.startswith("[") and line.endswith("]"):
            section = line[1:-1].strip().upper()
            continue
        if "=" not in line:
            continue
        k, v = line.split("=", 1)
        k, v = k.strip(), v.strip()
        if section == "INIT":
            ku = k.upper()
            if ku == "VARCOUNT":
                try:
                    vc = int(v)
                    var_count = vc if vc in (64, 128, 256) else 64
                except ValueError:
                    var_count = 64
            elif ku == "VERSION":
                try:
                    version_bh = int(v)
                except ValueError:
                    version_bh = 0
            elif ku == "PROVERSION":
                pro_version = v
            elif ku == "SCREENDSIZE":
                m = re.match(r"(\d+)\s*[xX]\s*(\d+)", v)
                if m:
                    width, height = int(m.group(1)), int(m.group(2))
        elif section == "IMG":
            if re.fullmatch(r"\d+", k):
                tft_path = tft_dir / f"{v}.tft"
                pages.append({"pic_id": int(k), "name": v, "tft_path": str(tft_path)})

    if not pages:
        raise ValueError(f"No [IMG] page entries found in {hmi_path}")

    return {
        "source_mode": "hmi",
        "hmi_path": str(hmi_path),
        "project_dir": str(proj_dir),
        "width": width,
        "height": height,
        "var_count": var_count,
        "version_bh": version_bh,
        "pro_version": pro_version,
        "pages": pages,
    }


def scan_bare_tft_dir(tft_dir: Path) -> dict[str, Any]:
    tfts = sorted(tft_dir.glob("*.tft"))
    if not tfts:
        raise FileNotFoundError(f"No .tft files found in {tft_dir}")

    parsed: list[tuple[int, str, Path]] = []
    seen_ids: set[int] = set()
    for p in tfts:
        img_name = p.name[:-4]  # strip .tft
        m = re.match(r"^(\d+)", img_name)
        if not m:
            raise ValueError(
                f"Cannot infer Pic_Id from bare .tft filename '{p.name}'. "
                "Provide DWprj.hmi or prefix .tft names with page numbers."
            )
        pid = int(m.group(1))
        if pid in seen_ids:
            raise ValueError(f"Duplicate inferred Pic_Id {pid} in {tft_dir} ({p.name})")
        seen_ids.add(pid)
        parsed.append((pid, img_name, p))

    parsed.sort(key=lambda x: x[0])
    proj_dir = tft_dir.parent if tft_dir.name.upper() == "TFT" else tft_dir
    return {
        "source_mode": "bare-tft",
        "hmi_path": None,
        "project_dir": str(proj_dir),
        "width": 0,
        "height": 0,
        "var_count": 64,
        "version_bh": 0,
        "pro_version": None,
        "pages": [{"pic_id": pid, "name": name, "tft_path": str(path)} for pid, name, path in parsed],
    }


def resolve_project_input(target: Path) -> dict[str, Any]:
    target = target.resolve()
    if target.is_file() and target.suffix.lower() == ".hmi":
        return parse_hmi_project(target)
    if target.is_dir():
        hmi = target / "DWprj.hmi"
        if hmi.is_file():
            return parse_hmi_project(hmi)
        hmis = sorted(target.glob("*.hmi"))
        if hmis:
            return parse_hmi_project(hmis[0])
        if (target / "TFT").is_dir() and any((target / "TFT").glob("*.tft")):
            return scan_bare_tft_dir(target / "TFT")
        if any(target.glob("*.tft")):
            return scan_bare_tft_dir(target)
    raise FileNotFoundError(f"Not a DGUS project (.hmi) or TFT folder: {target}")


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def diff_binary(existing_path: Path, generated_path: Path) -> dict[str, Any]:
    gen = generated_path.read_bytes()
    info: dict[str, Any] = {
        "generated_size": len(gen),
        "generated_sha256": sha256_bytes(gen),
    }
    if not existing_path.is_file():
        info["status"] = "new"
        return info
    orig = existing_path.read_bytes()
    info["existing_size"] = len(orig)
    info["existing_sha256"] = sha256_bytes(orig)
    if orig == gen:
        info["status"] = "exact_match"
        return info
    diffs: list[dict[str, Any]] = []
    n = min(len(orig), len(gen))
    diff_count = abs(len(orig) - len(gen))
    for i in range(n):
        if orig[i] != gen[i]:
            diff_count += 1
            if len(diffs) < 10:
                diffs.append({"offset": f"0x{i:04X}", "orig": f"0x{orig[i]:02X}", "gen": f"0x{gen[i]:02X}"})
    info["status"] = "diff"
    info["diff_bytes"] = diff_count
    info["first_diffs"] = diffs
    return info


def atomic_copy(src: Path, dst: Path) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    tmp = dst.with_name(f".{dst.name}.tmp.{os.getpid()}")
    shutil.copy2(src, tmp)
    os.replace(tmp, dst)


def detect_target_name(out_dir: Path, explicit: str | None, default_en: str, alt_cn: str) -> str:
    if explicit:
        return explicit
    if (out_dir / default_en).is_file():
        return default_en
    if (out_dir / alt_cn).is_file():
        return alt_cn
    return default_en


def build_args_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        description="Compile DGUS .tft files into 13TouchFile.bin and 14ShowFile.bin using official DwinTerminal.dll."
    )
    p.add_argument("project", help="DGUS project directory, DWprj.hmi path, or bare TFT folder.")
    p.add_argument("--only", choices=("both", "13", "14"), default="both", help="Which BIN file(s) to emit (default: both).")
    p.add_argument("--out-dir", help="Output directory for BIN files (default: <project>/DWIN_SET).")
    p.add_argument("--verify", action="store_true", help="Dry-run in sandbox and compare byte-for-byte with existing outputs.")
    p.add_argument("--with-22-config", action="store_true", help="Also emit 22_Config.bin (default: off to preserve manual 22_Config.bin).")
    p.add_argument("--with-coords-json", action="store_true", help="Also emit TFT/coords_13.json if generated.")
    p.add_argument("--dgus-dir", help="Path to DWIN DGUS installation dir (containing DwinTerminal.dll + DWINDLL.dll).")
    p.add_argument("--width", type=int, default=0, help="Override screen width (px).")
    p.add_argument("--height", type=int, default=0, help="Override screen height (px).")
    p.add_argument("--var-count", type=int, choices=(64, 128, 256), help="Override VARCount (64/128/256).")
    p.add_argument("--version", type=int, dest="version_bh", help="Override DWprj.hmi Version (Globel.VersionBh).")
    p.add_argument("--mode", type=int, default=-1, help="Override Build mode/nJiami (-1 = DLL default Globel.Project_Custom).")
    p.add_argument("--name-13", help="Output filename for 13 touch file (default: 13TouchFile.bin).")
    p.add_argument("--name-14", help="Output filename for 14 show file (default: 14ShowFile.bin).")
    p.add_argument("--timeout", type=int, default=120, help="Subprocess timeout in seconds (default: 120).")
    p.add_argument("--json", action="store_true", help="Emit structured JSON report.")
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_args_parser().parse_args(argv)
    if not PS_X86.is_file():
        print(f"ERROR: 32-bit PowerShell not found: {PS_X86}", file=sys.stderr)
        return 2
    if not WORKER_PS1.is_file():
        print(f"ERROR: Companion worker script missing: {WORKER_PS1}", file=sys.stderr)
        return 2

    spec = resolve_project_input(Path(args.project))
    proj_dir = Path(spec["project_dir"])
    out_dir = Path(args.out_dir).resolve() if args.out_dir else (proj_dir / "DWIN_SET")

    dgus_dir, dgus_reason = select_dgus_dir(args.dgus_dir, spec.get("pro_version"))
    file_13 = detect_target_name(out_dir, args.name_13, "13TouchFile.bin", "13触控配置文件.bin")
    file_14 = detect_target_name(out_dir, args.name_14, "14ShowFile.bin", "14变量配置文件.bin")

    want_13 = args.only in ("both", "13")
    want_14 = args.only in ("both", "14")
    # BuildInputBinFile populates iniData_Touch needed when writing 22_Config.bin
    run_13 = want_13 or args.with_22_config
    run_14 = want_14 or args.with_22_config

    with tempfile.TemporaryDirectory(prefix="dgus_13_14_") as tmp:
        sandbox = Path(tmp) / "sandbox"
        (sandbox / "DWIN_SET").mkdir(parents=True, exist_ok=True)
        (sandbox / "TFT").mkdir(parents=True, exist_ok=True)

        # Mirror 22.bakdata into sandbox if present so 22_Config.bin matches official DGUS
        bak22 = proj_dir / "DWIN_SET" / "22.bakdata"
        if bak22.is_file():
            shutil.copy2(bak22, sandbox / "DWIN_SET" / "22.bakdata")

        job_json = Path(tmp) / "job.json"
        result_json = Path(tmp) / "result.json"
        job = {
            "project_dir": str(proj_dir),
            "sandbox_dir": str(sandbox),
            "result_json": str(result_json),
            "width": args.width if args.width > 0 else spec["width"],
            "height": args.height if args.height > 0 else spec["height"],
            "var_count": args.var_count if args.var_count is not None else spec["var_count"],
            "version_bh": args.version_bh if args.version_bh is not None else spec["version_bh"],
            "mode_override": args.mode,
            "file_13": file_13,
            "file_14": file_14,
            "run_13": run_13,
            "run_14": run_14,
            "pages": spec["pages"],
        }
        job_json.write_text(json.dumps(job, ensure_ascii=False, indent=2), encoding="utf-8")

        cmd = [
            str(PS_X86),
            "-NoProfile",
            "-ExecutionPolicy",
            "Bypass",
            "-File",
            str(WORKER_PS1),
            "-DgusDir",
            str(dgus_dir),
            "-JobJson",
            str(job_json),
        ]
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=args.timeout)
        if proc.returncode != 0 or not result_json.is_file():
            msg = (proc.stderr or proc.stdout or f"worker exited with {proc.returncode}").strip()
            print(f"ERROR: Official DGUS export failed:\n{msg}", file=sys.stderr)
            return 1

        worker_res = json.loads(result_json.read_text(encoding="utf-8"))
        gen_13 = sandbox / "DWIN_SET" / file_13
        gen_14 = sandbox / "DWIN_SET" / file_14
        gen_22 = sandbox / "DWIN_SET" / "22_Config.bin"
        gen_coords = sandbox / "TFT" / "coords_13.json"

        outputs: dict[str, Any] = {}
        if want_13:
            if not gen_13.is_file() or gen_13.stat().st_size == 0:
                print(f"ERROR: 13 file was not produced: {gen_13}", file=sys.stderr)
                return 1
            dst_13 = out_dir / file_13
            outputs["13"] = {"path": str(dst_13), **diff_binary(dst_13, gen_13)}
            if not args.verify:
                atomic_copy(gen_13, dst_13)

        if want_14:
            if not gen_14.is_file() or gen_14.stat().st_size == 0:
                print(f"ERROR: 14 file was not produced: {gen_14}", file=sys.stderr)
                return 1
            dst_14 = out_dir / file_14
            outputs["14"] = {"path": str(dst_14), **diff_binary(dst_14, gen_14)}
            if not args.verify:
                atomic_copy(gen_14, dst_14)

        if args.with_22_config and gen_22.is_file():
            dst_22 = out_dir / "22_Config.bin"
            outputs["22"] = {"path": str(dst_22), **diff_binary(dst_22, gen_22)}
            if not args.verify:
                atomic_copy(gen_22, dst_22)

        if args.with_coords_json and gen_coords.is_file():
            dst_c = proj_dir / "TFT" / "coords_13.json"
            outputs["coords_13"] = {"path": str(dst_c), **diff_binary(dst_c, gen_coords)}
            if not args.verify:
                atomic_copy(gen_coords, dst_c)

    report = {
        "action": "verify" if args.verify else "build",
        "source_mode": spec["source_mode"],
        "project_dir": str(proj_dir),
        "out_dir": str(out_dir),
        "dgus_dir": str(dgus_dir),
        "dgus_select": dgus_reason,
        "pro_version": spec.get("pro_version"),
        "width": worker_res["Width"],
        "height": worker_res["Height"],
        "var_count": worker_res["VarCount"],
        "version_bh": worker_res["VersionBh"],
        "mode": worker_res["Mode"],
        "pages": worker_res["PagesLoaded"],
        "max_pic_id": worker_res["MaxPicId"],
        "touch_controls": worker_res["TouchCount"],
        "show_controls": worker_res["ShowCount"],
        "control_types": worker_res.get("ControlTypes", {}),
        "outputs": outputs,
    }

    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        tag = "[VERIFY]" if args.verify else "[BUILD]"
        print(
            f"{tag} {proj_dir.name} ({spec['source_mode']}) | DGUS={dgus_dir} ({dgus_reason}) | "
            f"{report['width']}x{report['height']} VARCount={report['var_count']} Version={report['version_bh']} Mode={report['mode']}"
        )
        print(
            f"  Pages={report['pages']} (maxPic={report['max_pic_id']}) | "
            f"Touch={report['touch_controls']} Show={report['show_controls']} "
            f"({len(report['control_types'])} control types)"
        )
        for key, info in outputs.items():
            st = info["status"]
            extra = f" diff_bytes={info['diff_bytes']}" if st == "diff" else ""
            print(
                f"  [{key}] {info['path']} | {info['generated_size']} B | "
                f"sha256={info['generated_sha256'][:16]} | status={st}{extra}"
            )
            for d in info.get("first_diffs", [])[:5]:
                print(f"       @ {d['offset']}: existing={d['orig']} generated={d['gen']}")

    if args.verify:
        all_exact = all(v["status"] == "exact_match" for v in outputs.values())
        return 0 if all_exact else 3
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
