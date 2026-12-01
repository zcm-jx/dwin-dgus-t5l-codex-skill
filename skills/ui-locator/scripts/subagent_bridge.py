import argparse
import glob
import hashlib
import json
import os
import subprocess
import sys
import cv2
import numpy as np


def calc_md5(path: str) -> str:
    h = hashlib.md5()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(8192), b""):
            h.update(chunk)
    return h.hexdigest()


def get_image_size(path: str):
    with open(path, "rb") as f:
        data = np.frombuffer(f.read(), dtype=np.uint8)
    img = cv2.imdecode(data, cv2.IMREAD_COLOR)
    if img is None:
        raise RuntimeError(f"无法读取图片: {path}")
    h, w = img.shape[:2]
    return w, h


def collect_images(image_dir: str):
    paths = []
    for pat in ("*.png", "*.jpg", "*.jpeg", "*.bmp"):
        paths.extend(glob.glob(os.path.join(image_dir, pat)))
    return sorted(set(paths))


def load_json(path: str) -> dict:
    if not os.path.exists(path):
        return {}
    try:
        with open(path, "r", encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except Exception:
        return {}


def cmd_diff(args):
    img_paths = collect_images(args.image_dir)
    if not img_paths:
        print(f"NO_IMAGES in {args.image_dir}")
        return
    existing = load_json(args.output)
    todo = []
    for p in img_paths:
        fname = os.path.basename(p)
        md5 = calc_md5(p)
        old = existing.get(fname)
        if not args.force and isinstance(old, dict) and old.get("md5") == md5 and isinstance(old.get("controls"), list):
            continue
        w, h = get_image_size(p)
        todo.append({
            "filename": fname,
            "abs_path": os.path.abspath(p),
            "width": w,
            "height": h,
            "md5": md5,
            "reason": "force" if args.force else ("updated" if old else "new"),
        })
    if not todo:
        print("NO_CHANGES")
        return
    print(json.dumps({"pending_count": len(todo), "pending": todo}, ensure_ascii=False, indent=2))


def normalize_controls(raw_controls, w: int, h: int):
    out = []
    for idx, c in enumerate(raw_controls, 1):
        bv = c.get("raw_box") or c.get("b") or c.get("box")
        if not bv or len(bv) != 4:
            continue
        x1, y1, x2, y2 = [float(v) for v in bv]
        if max(x1, y1, x2, y2) <= 1000.0:
            px1, py1 = int(round(x1 * w / 1000.0)), int(round(y1 * h / 1000.0))
            px2, py2 = int(round(x2 * w / 1000.0)), int(round(y2 * h / 1000.0))
        else:
            px1, py1, px2, py2 = int(round(x1)), int(round(y1)), int(round(x2)), int(round(y2))
        px1, px2 = max(0, min(px1, w - 1)), max(0, min(px2, w - 1))
        py1, py2 = max(0, min(py1, h - 1)), max(0, min(py2, h - 1))
        if px2 < px1:
            px1, px2 = px2, px1
        if py2 < py1:
            py1, py2 = py2, py1
        out.append({
            "id": idx,
            "logical_id": str(c.get("logical_id") or c.get("id") or f"ctrl_{idx}"),
            "type": str(c.get("type") or c.get("t") or "text_label"),
            "text": str(c.get("text") if "text" in c else c.get("txt", "")),
            "meaning": str(c.get("meaning", "")),
            "raw_box": [px1, py1, px2, py2],
            "box": [px1, py1, px2, py2],
        })
    return out


def cmd_merge(args):
    existing = load_json(args.output)
    incoming = load_json(args.merge)
    img_map = {os.path.basename(p): p for p in collect_images(args.image_dir)}

    # 仅保留当前 images/ 中仍存在的图片记录
    merged = {k: v for k, v in existing.items() if k in img_map}

    for fname, item in incoming.items():
        if fname not in img_map:
            continue
        p = img_map[fname]
        w, h = get_image_size(p)
        md5 = calc_md5(p)
        raw_cs = item.get("controls", item) if isinstance(item, dict) else item
        controls = normalize_controls(raw_cs, w, h)
        merged[fname] = {
            "md5": md5,
            "width": w,
            "height": h,
            "model": args.model,
            "controls": controls,
        }

    # 原子写入 controls.json（自动建父目录）
    out_dir = os.path.dirname(os.path.abspath(args.output))
    if out_dir:
        os.makedirs(out_dir, exist_ok=True)
    tmp = f"{args.output}.tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(json.dumps(merged, ensure_ascii=False, indent=2))
    os.replace(tmp, args.output)
    print(f"已合并 {len(incoming)} 张图片至 {args.output}，开始执行 OpenCV --re-snap 精修...")

    # 调用主脚本执行本地多模态精修与验收画框（优先使用同目录内置脚本）
    snap_script = args.snap_script
    if not snap_script or not os.path.exists(snap_script):
        bundled = os.path.join(os.path.dirname(os.path.abspath(__file__)), "batch_detect_snap.py")
        if os.path.exists(bundled):
            snap_script = bundled
    cmd = [
        sys.executable,
        snap_script,
        "--re-snap",
        "--image-dir", args.image_dir,
        "--preview-dir", args.preview_dir,
        "--output", args.output,
    ]
    subprocess.run(cmd, check=True)
    if args.cleanup and os.path.exists(args.merge):
        os.remove(args.merge)


def main():
    parser = argparse.ArgumentParser(description="Antigravity 子代理识图桥接脚本（MD5 差量 + 合并 + OpenCV 精修）")
    parser.add_argument("--diff", action="store_true", help="扫描 images/ 并输出需新识别的图片清单")
    parser.add_argument("--merge", default=None, help="合并子代理输出的紧凑 JSON 文件并触发 --re-snap")
    parser.add_argument("--image-dir", default="images")
    parser.add_argument("--preview-dir", default="preview")
    parser.add_argument("--output", default="controls.json")
    parser.add_argument("--snap-script", default="batch_detect_snap.py")
    parser.add_argument("--model", default="antigravity-hydrogen")
    parser.add_argument("--force", action="store_true")
    parser.add_argument("--cleanup", action="store_true", help="合并完成后删除临时 JSON")
    args = parser.parse_args()

    if args.diff:
        cmd_diff(args)
    elif args.merge:
        cmd_merge(args)
    else:
        parser.print_help()


if __name__ == "__main__":
    main()
