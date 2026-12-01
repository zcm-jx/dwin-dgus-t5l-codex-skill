#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Pixel-level UI bounding box snapping via local background color-difference mask.

Best for: Solid or near-solid UI backgrounds, especially frameless icons,
curved arrows, text labels, and irregular buttons where gradient edge projection
fails. Zero OpenCV dependency (Pillow + NumPy only).
Coordinates use standard PIL/DGUS xyxy_right_bottom_exclusive: w = x2 - x1, h = y2 - y1.
"""

import argparse
import json
import sys
from collections import deque
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw


def sample_perimeter_bg(rgb: np.ndarray, box: list[int], ring: int = 4) -> tuple[np.ndarray, float]:
    """Estimate local background RGB (median) and spread (90th pct L-inf deviation) around box."""
    h, w, _ = rgb.shape
    x1, y1, x2, y2 = box
    ox1, oy1 = max(0, x1 - ring), max(0, y1 - ring)
    ox2, oy2 = min(w, x2 + ring), min(h, y2 + ring)
    ix1, iy1 = max(0, x1), max(0, y1)
    ix2, iy2 = min(w, x2), min(h, y2)

    samples = []
    if oy1 < iy1:
        samples.append(rgb[oy1:iy1, ox1:ox2].reshape(-1, 3))
    if iy2 < oy2:
        samples.append(rgb[iy2:oy2, ox1:ox2].reshape(-1, 3))
    if ox1 < ix1:
        samples.append(rgb[iy1:iy2, ox1:ix1].reshape(-1, 3))
    if ix2 < ox2:
        samples.append(rgb[iy1:iy2, ix2:ox2].reshape(-1, 3))

    if not samples:
        pts = rgb[oy1:oy2, ox1:ox2].reshape(-1, 3)
    else:
        pts = np.concatenate(samples, axis=0)

    med = np.median(pts, axis=0)
    diffs = np.max(np.abs(pts.astype(np.float32) - med), axis=1)
    spread = float(np.percentile(diffs, 85))
    return med.astype(np.float32), spread


def connected_components_overlap(mask: np.ndarray, core_rect: tuple[int, int, int, int], min_area: int = 8) -> np.ndarray:
    """Keep foreground connected components that overlap the rough box interior and meet min_area."""
    h, w = mask.shape
    cx1, cy1, cx2, cy2 = core_rect
    visited = np.zeros((h, w), dtype=bool)
    keep = np.zeros((h, w), dtype=bool)

    ys, xs = np.nonzero(mask)
    for y0, x0 in zip(ys.tolist(), xs.tolist()):
        if visited[y0, x0]:
            continue
        q = deque([(y0, x0)])
        visited[y0, x0] = True
        comp = []
        touches_core = False
        while q:
            cy, cx = q.popleft()
            comp.append((cy, cx))
            if cx1 <= cx < cx2 and cy1 <= cy < cy2:
                touches_core = True
            for dy in (-1, 0, 1):
                ny = cy + dy
                if ny < 0 or ny >= h:
                    continue
                for dx in (-1, 0, 1):
                    if dy == 0 and dx == 0:
                        continue
                    nx = cx + dx
                    if 0 <= nx < w and mask[ny, nx] and not visited[ny, nx]:
                        visited[ny, nx] = True
                        q.append((ny, nx))
        if touches_core and len(comp) >= min_area:
            for cy, cx in comp:
                keep[cy, cx] = True
    return keep


def snap_box_solid_bg(
    rgb: np.ndarray,
    box: list[int],
    pad: int = 12,
    color_tol: float = 20.0,
    max_bg_spread: float = 18.0,
    min_fg_pixels: int = 16,
    bg_override: tuple[int, int, int] | None = None,
) -> dict:
    h, w, _ = rgb.shape
    x1, y1, x2, y2 = [int(v) for v in box]

    if bg_override is not None:
        bg_rgb = np.array(bg_override, dtype=np.float32)
        bg_spread = 0.0
    else:
        bg_rgb, bg_spread = sample_perimeter_bg(rgb, [x1, y1, x2, y2], ring=max(3, min(6, pad // 2)))

    base = {
        "original_box": [x1, y1, x2, y2],
        "bg_rgb": [round(float(c), 1) for c in bg_rgb],
        "bg_spread": round(bg_spread, 2),
    }

    if bg_spread > max_bg_spread:
        base.update({
            "box": [x1, y1, x2, y2],
            "delta": [0, 0, 0, 0],
            "dgus_rect": {"x": x1, "y": y1, "w": x2 - x1, "h": y2 - y1},
            "status": "skipped_non_solid_bg",
            "reason": f"Perimeter spread {bg_spread:.1f} > max_bg_spread {max_bg_spread}; use snap_edge_box.py for gradient/textured backgrounds.",
        })
        return base

    sx1, sy1 = max(0, x1 - pad), max(0, y1 - pad)
    sx2, sy2 = min(w, x2 + pad), min(h, y2 + pad)
    patch = rgb[sy1:sy2, sx1:sx2].astype(np.float32)

    eff_tol = max(color_tol, bg_spread * 2.2 + 6.0)
    diff = np.max(np.abs(patch - bg_rgb), axis=2)
    raw_mask = diff >= eff_tol

    # Despeckle isolated 1-pixel JPEG noise via 3x3 neighbor sum >= 3 (including self)
    if raw_mask.shape[0] >= 3 and raw_mask.shape[1] >= 3:
        m_u8 = raw_mask.astype(np.uint8)
        p = np.pad(m_u8, 1, mode="constant")
        nbr = (
            p[:-2, :-2] + p[:-2, 1:-1] + p[:-2, 2:]
            + p[1:-1, :-2] + p[1:-1, 1:-1] + p[1:-1, 2:]
            + p[2:, :-2] + p[2:, 1:-1] + p[2:, 2:]
        )
        clean_mask = raw_mask & (nbr >= 3)
    else:
        clean_mask = raw_mask

    core = (x1 - sx1, y1 - sy1, x2 - sx1, y2 - sy1)
    fg_mask = connected_components_overlap(clean_mask, core, min_area=max(4, min_fg_pixels // 2))
    fg_count = int(fg_mask.sum())

    if fg_count < min_fg_pixels:
        base.update({
            "box": [x1, y1, x2, y2],
            "delta": [0, 0, 0, 0],
            "dgus_rect": {"x": x1, "y": y1, "w": x2 - x1, "h": y2 - y1},
            "fg_pixels": fg_count,
            "effective_tol": round(eff_tol, 2),
            "status": "empty_background",
            "reason": f"Foreground pixels ({fg_count}) below min_fg_pixels ({min_fg_pixels}).",
        })
        return base

    ys, xs = np.nonzero(fg_mask)
    nx1 = sx1 + int(xs.min())
    ny1 = sy1 + int(ys.min())
    nx2 = sx1 + int(xs.max()) + 1
    ny2 = sy1 + int(ys.max()) + 1

    base.update({
        "box": [nx1, ny1, nx2, ny2],
        "delta": [nx1 - x1, ny1 - y1, nx2 - x2, ny2 - y2],
        "dgus_rect": {"x": nx1, "y": ny1, "w": nx2 - nx1, "h": ny2 - ny1},
        "fg_pixels": fg_count,
        "effective_tol": round(eff_tol, 2),
        "status": "snapped",
        "reason": "solid_bg_color_diff_bbox",
    })
    return base


def draw_overlay(img: Image.Image, results: list[dict], out_path: Path):
    vis = img.convert("RGB").copy()
    draw = ImageDraw.Draw(vis)
    for item in results:
        ox1, oy1, ox2, oy2 = item["original_box"]
        nx1, ny1, nx2, ny2 = item["box"]
        draw.rectangle([ox1, oy1, ox2 - 1, oy2 - 1], outline=(56, 189, 248), width=1)
        col = (34, 197, 94) if item["status"] == "snapped" else (250, 204, 21)
        draw.rectangle([nx1, ny1, nx2 - 1, ny2 - 1], outline=col, width=2)
        label = item.get("id", "")
        if label:
            draw.text((nx1 + 2, max(0, ny1 - 12)), label, fill=col)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    vis.save(out_path)


def main() -> int:
    ap = argparse.ArgumentParser(description="Snap rough UI boxes to foreground pixels on solid/uniform backgrounds.")
    ap.add_argument("image", help="Path to source UI image (JPG/PNG/BMP)")
    ap.add_argument("--box", default="", help="Single rough box 'x1,y1,x2,y2'")
    ap.add_argument("--boxes-json", default="", help="JSON file with {\"boxes\": [{\"id\":..., \"box\":[x1,y1,x2,y2]}]}")
    ap.add_argument("--pad", type=int, default=12, help="Search expansion in pixels around rough box (default: 12)")
    ap.add_argument("--tol", type=float, default=20.0, help="Minimum RGB channel diff from background (default: 20)")
    ap.add_argument("--max-bg-spread", type=float, default=18.0, help="Reject non-solid background above this spread (default: 18)")
    ap.add_argument("--min-fg", type=int, default=16, help="Minimum foreground pixels required to snap (default: 16)")
    ap.add_argument("--bg", default="", help="Optional explicit background RGB 'R,G,B'")
    ap.add_argument("--out", default="", help="Optional output JSON report path")
    ap.add_argument("--overlay", default="", help="Optional PNG path to draw rough (cyan) vs snapped (green) overlay")
    args = ap.parse_args()

    if not args.box and not args.boxes_json:
        ap.error("Provide either --box x1,y1,x2,y2 or --boxes-json <file>")

    bg_override = None
    if args.bg:
        parts = [int(v.strip()) for v in args.bg.split(",")]
        if len(parts) != 3:
            ap.error("--bg must be 'R,G,B'")
        bg_override = (parts[0], parts[1], parts[2])

    img = Image.open(args.image).convert("RGB")
    rgb = np.asarray(img)

    entries = []
    if args.box:
        coords = [int(v.strip()) for v in args.box.split(",")]
        if len(coords) != 4:
            ap.error("--box must have 4 comma-separated integers: x1,y1,x2,y2")
        entries.append({"id": "box_0", "box": coords})
    if args.boxes_json:
        raw = json.loads(Path(args.boxes_json).read_text(encoding="utf-8"))
        items = raw["boxes"] if isinstance(raw, dict) and "boxes" in raw else raw
        for idx, it in enumerate(items):
            entries.append({"id": it.get("id", f"box_{idx}"), "box": it["box"]})

    results = []
    for e in entries:
        r = snap_box_solid_bg(
            rgb, e["box"],
            pad=args.pad,
            color_tol=args.tol,
            max_bg_spread=args.max_bg_spread,
            min_fg_pixels=args.min_fg,
            bg_override=bg_override,
        )
        r["id"] = e["id"]
        results.append(r)

    report = {
        "tool": "snap_solid_box",
        "image": str(Path(args.image).resolve()),
        "width": img.width,
        "height": img.height,
        "coordinates": "xyxy_right_bottom_exclusive",
        "params": {
            "pad": args.pad,
            "tol": args.tol,
            "max_bg_spread": args.max_bg_spread,
            "min_fg": args.min_fg,
        },
        "boxes": results,
    }

    if args.overlay:
        draw_overlay(img, results, Path(args.overlay))
        report["overlay"] = str(Path(args.overlay).resolve())

    text = json.dumps(report, ensure_ascii=False, indent=2)
    if args.out:
        out_p = Path(args.out)
        out_p.parent.mkdir(parents=True, exist_ok=True)
        out_p.write_text(text, encoding="utf-8")
    print(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
