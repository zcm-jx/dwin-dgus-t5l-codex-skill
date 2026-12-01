#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Pixel-level UI box edge snapping via 3-channel RGB Sobel gradient projection.

Best for: Gradient or textured UI backgrounds with framed controls (buttons,
input boxes, cards, progress bars). Zero OpenCV dependency (Pillow + NumPy only).
Coordinates use standard PIL/DGUS xyxy_right_bottom_exclusive: w = x2 - x1, h = y2 - y1.
"""

import argparse
import json
import sys
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw


def compute_rgb_sobel(rgb: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Compute 3-channel max-magnitude Sobel gradients (grad_x, grad_y) without OpenCV."""
    arr = rgb.astype(np.float32)
    padded = np.pad(arr, ((1, 1), (1, 1), (0, 0)), mode="edge")

    # Horizontal derivative (detects vertical edges)
    gx = (
        -padded[:-2, :-2] + padded[:-2, 2:]
        - 2.0 * padded[1:-1, :-2] + 2.0 * padded[1:-1, 2:]
        - padded[2:, :-2] + padded[2:, 2:]
    )
    # Vertical derivative (detects horizontal edges)
    gy = (
        -padded[:-2, :-2] - 2.0 * padded[:-2, 1:-1] - padded[:-2, 2:]
        + padded[2:, :-2] + 2.0 * padded[2:, 1:-1] + padded[2:, 2:]
    )

    grad_x = np.max(np.abs(gx), axis=2)
    grad_y = np.max(np.abs(gy), axis=2)
    return grad_x, grad_y


def _pick_edge(
    grad_strip: np.ndarray,
    orig_coord: int,
    search_start: int,
    is_far_edge: bool,
    min_strength: float,
    min_coverage: float,
    pixel_thresh: float,
) -> dict:
    """Select the control's own continuous outer edge along a 1D search strip.

    1. Group passing columns/rows into contiguous edge clusters (gap >= 2px separates
       distinct controls, e.g. adjacent keyboard keys).
    2. Pick the cluster closest to the box interior (prevents jumping across a gap onto
       a neighboring button's edge).
    3. Within that cluster, compute the exact outer boundary for 3x3 Sobel:
       - A step edge at E lights up [E-1, E], and a k-px border lights up [E-1..E+k].
       - Near edge (left/top, inclusive): outer foreground pixel = first strong index + 1.
       - Far edge (right/bottom, exclusive): exclusive coord = last strong index.
    """
    span_len, search_len = grad_strip.shape
    if span_len <= 0 or search_len <= 0:
        return {
            "original": orig_coord,
            "coordinate": orig_coord,
            "status": "kept",
            "reason": "empty_span",
        }

    strengths = grad_strip.mean(axis=0)
    coverages = (grad_strip >= pixel_thresh).mean(axis=0)

    passing = [
        i for i in range(search_len)
        if strengths[i] >= min_strength and coverages[i] >= min_coverage
    ]

    if not passing:
        best_i = int(np.argmax(strengths))
        return {
            "original": orig_coord,
            "coordinate": orig_coord,
            "status": "kept",
            "reason": "weak_or_discontinuous",
            "max_strength": round(float(strengths[best_i]), 2),
            "max_coverage": round(float(coverages[best_i]), 3),
        }

    # Group passing indices into contiguous clusters (allow 0px gap only; >=1 skipped col splits clusters)
    clusters = [[passing[0]]]
    for idx in passing[1:]:
        if idx <= clusters[-1][-1] + 1:
            clusters[-1].append(idx)
        else:
            clusters.append([idx])

    # Choose the cluster closest to the box interior (innermost cluster):
    # - Near edge (left/top): larger index is closer to center -> clusters[-1]
    # - Far edge (right/bottom): smaller index is closer to center -> clusters[0]
    chosen = clusters[0] if is_far_edge else clusters[-1]

    # Trim weak outer halo tails (< 35% of cluster peak) while keeping sharp border pixels
    peak = max(float(strengths[i]) for i in chosen)
    core = [i for i in chosen if float(strengths[i]) >= max(min_strength, peak * 0.35)]
    if not core:
        core = chosen

    if is_far_edge:
        coord = search_start + core[-1]
        rep_i = core[-1]
    else:
        coord = search_start + (core[0] + 1 if len(core) >= 2 else core[0])
        rep_i = core[0]

    return {
        "original": orig_coord,
        "coordinate": int(coord),
        "status": "snapped",
        "reason": "continuous_edge",
        "strength": round(float(peak), 2),
        "coverage": round(float(coverages[rep_i]), 3),
        "clusters_found": len(clusters),
    }


def snap_box_to_edge(
    grad_x: np.ndarray,
    grad_y: np.ndarray,
    box: list[int],
    pad: int = 10,
    min_strength: float = 25.0,
    min_coverage: float = 0.60,
    pixel_thresh: float = 20.0,
    inset_ratio: float = 0.15,
    text_height: int = 0,
    text_pad_x: int = 8,
) -> dict:
    h, w = grad_x.shape
    x1, y1, x2, y2 = [int(v) for v in box]
    bw = max(1, x2 - x1)
    bh = max(1, y2 - y1)

    inset_y = min(max(3, int(round(bh * inset_ratio))), max(0, (bh - 4) // 2))
    inset_x = min(max(3, int(round(bw * inset_ratio))), max(0, (bw - 4) // 2))

    # Left & right vertical edges
    ys = max(0, y1 + inset_y)
    ye = min(h, y2 - inset_y)
    if ye <= ys:
        ys, ye = max(0, y1), min(h, y2)

    l_xs, l_xe = max(0, x1 - pad), min(w, x1 + pad + 1)
    r_xs, r_xe = max(0, (x2 - 1) - pad), min(w, (x2 - 1) + pad + 1)

    left_res = _pick_edge(grad_x[ys:ye, l_xs:l_xe], x1, l_xs, False, min_strength, min_coverage, pixel_thresh)
    right_res = _pick_edge(grad_x[ys:ye, r_xs:r_xe], x2, r_xs, True, min_strength, min_coverage, pixel_thresh)

    nx1 = left_res["coordinate"]
    nx2 = right_res["coordinate"]
    if nx2 <= nx1:
        nx1, nx2 = x1, x2

    # Top & bottom horizontal edges using updated horizontal span
    nbw = max(1, nx2 - nx1)
    inset_x2 = min(max(3, int(round(nbw * inset_ratio))), max(0, (nbw - 4) // 2))
    xs = max(0, nx1 + inset_x2)
    xe = min(w, nx2 - inset_x2)
    if xe <= xs:
        xs, xe = max(0, nx1), min(w, nx2)

    t_ys, t_ye = max(0, y1 - pad), min(h, y1 + pad + 1)
    b_ys, b_ye = max(0, (y2 - 1) - pad), min(h, (y2 - 1) + pad + 1)

    # Transpose so axis 0 = span (x), axis 1 = search (y)
    top_res = _pick_edge(grad_y[t_ys:t_ye, xs:xe].T, y1, t_ys, False, min_strength, min_coverage, pixel_thresh)
    bot_res = _pick_edge(grad_y[b_ys:b_ye, xs:xe].T, y2, b_ys, True, min_strength, min_coverage, pixel_thresh)

    ny1 = top_res["coordinate"]
    ny2 = bot_res["coordinate"]
    if ny2 <= ny1:
        ny1, ny2 = y1, y2

    snapped = [nx1, ny1, nx2, ny2]
    edges = {"left": left_res, "top": top_res, "right": right_res, "bottom": bot_res}
    snapped_count = sum(1 for e in edges.values() if e["status"] == "snapped")
    res = {
        "original_box": [x1, y1, x2, y2],
        "box": snapped,
        "delta": [nx1 - x1, ny1 - y1, nx2 - x2, ny2 - y2],
        "dgus_rect": {"x": nx1, "y": ny1, "w": nx2 - nx1, "h": ny2 - ny1},
        "snapped_edges": snapped_count,
        "fully_supported": snapped_count == 4,
        "edges": edges,
    }
    if text_height > 0:
        th = text_height
        ty = ny1 + max(0, ((ny2 - ny1) - th) // 2)
        tx = nx1 + text_pad_x
        tw = max(8, (nx2 - nx1) - 2 * text_pad_x)
        res["dgus_text_rect"] = {"x": tx, "y": ty, "w": tw, "h": th}
    return res


def draw_overlay(img: Image.Image, results: list[dict], out_path: Path):
    vis = img.convert("RGB").copy()
    draw = ImageDraw.Draw(vis)
    for item in results:
        ox1, oy1, ox2, oy2 = item["original_box"]
        nx1, ny1, nx2, ny2 = item["box"]
        # Rough box in cyan
        draw.rectangle([ox1, oy1, ox2 - 1, oy2 - 1], outline=(56, 189, 248), width=1)
        # Snapped box in bright green (full) or amber (partial/kept)
        col = (34, 197, 94) if item["fully_supported"] else (250, 204, 21)
        draw.rectangle([nx1, ny1, nx2 - 1, ny2 - 1], outline=col, width=2)
        label = item.get("id", "")
        if label:
            draw.text((nx1 + 2, max(0, ny1 - 12)), label, fill=col)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    vis.save(out_path)


def main() -> int:
    ap = argparse.ArgumentParser(description="Snap rough UI boxes to pixel edges via 3-channel RGB Sobel projection.")
    ap.add_argument("image", help="Path to source UI image (JPG/PNG/BMP)")
    ap.add_argument("--box", default="", help="Single rough box 'x1,y1,x2,y2'")
    ap.add_argument("--boxes-json", default="", help="JSON file with {\"boxes\": [{\"id\":..., \"box\":[x1,y1,x2,y2]}]}")
    ap.add_argument("--pad", type=int, default=10, help="Search half-width in pixels (default: 10)")
    ap.add_argument("--min-strength", type=float, default=25.0, help="Minimum mean gradient strength (default: 25)")
    ap.add_argument("--min-coverage", type=float, default=0.60, help="Minimum continuous edge coverage 0..1 (default: 0.60)")
    ap.add_argument("--pixel-thresh", type=float, default=20.0, help="Per-pixel edge threshold for coverage (default: 20)")
    ap.add_argument("--inset-ratio", type=float, default=0.15, help="Corner inset ratio to avoid rounded corners (default: 0.15)")
    ap.add_argument("--text-height", type=int, default=0, help="Optional DGUS font height H to also compute top-aligned text rect")
    ap.add_argument("--out", default="", help="Optional output JSON report path")
    ap.add_argument("--overlay", default="", help="Optional PNG path to draw rough (cyan) vs snapped (green) overlay")
    args = ap.parse_args()

    if not args.box and not args.boxes_json:
        ap.error("Provide either --box x1,y1,x2,y2 or --boxes-json <file>")

    img = Image.open(args.image).convert("RGB")
    rgb = np.asarray(img)
    grad_x, grad_y = compute_rgb_sobel(rgb)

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
        r = snap_box_to_edge(
            grad_x, grad_y, e["box"],
            pad=args.pad,
            min_strength=args.min_strength,
            min_coverage=args.min_coverage,
            pixel_thresh=args.pixel_thresh,
            inset_ratio=args.inset_ratio,
            text_height=args.text_height,
        )
        r["id"] = e["id"]
        results.append(r)

    report = {
        "tool": "snap_edge_box",
        "image": str(Path(args.image).resolve()),
        "width": img.width,
        "height": img.height,
        "coordinates": "xyxy_right_bottom_exclusive",
        "params": {
            "pad": args.pad,
            "min_strength": args.min_strength,
            "min_coverage": args.min_coverage,
            "inset_ratio": args.inset_ratio,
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
