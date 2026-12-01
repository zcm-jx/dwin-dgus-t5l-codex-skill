import argparse
import base64
import glob
import hashlib
import json
import mimetypes
import os
import re
import sys
import cv2
import numpy as np

# ================= 默认配置区 =================
PROVIDER_PRESETS = {
    "bailian": {
        "base_url": "https://ws-x9bn17urlrvl3n4l.cn-beijing.maas.aliyuncs.com/compatible-mode/v1",
        "model": "qwen4-max",  # 备选高性价比模型: qwen3.5-flash / qwen3-vl-plus
        "api_key_env": "DASHSCOPE_API_KEY",
        "disable_thinking": True,
    },
    "deepseek": {
        "base_url": "https://api.deepseek.com",
        "model": "deepseek-flash",
        "api_key_env": "DEEPSEEK_API_KEY",
        "disable_thinking": False,
    },
}
DEFAULT_PROVIDER = os.getenv("VISION_PROVIDER", "bailian")
DEFAULT_IMAGE_DIR = "images"
DEFAULT_PREVIEW_DIR = "preview"
DEFAULT_OUTPUT_JSON = "controls.json"

ALLOWED_TYPES = {"button", "slider", "data_display", "icon", "text_label"}
# 仅对带边框/色块的控件执行边缘吸附；icon 和 text_label 跳过吸附（完整四边实体方块 icon 除外）
SNAP_TYPES = {"button", "slider", "data_display"}
# ============================================


def calc_file_md5(path: str) -> str:
    """计算文件 MD5，用于增量识别判断"""
    h = hashlib.md5()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(8192), b""):
            h.update(chunk)
    return h.hexdigest()


def imread_unicode(path: str):
    """兼容 Windows 中文路径的图片读取"""
    with open(path, "rb") as f:
        data = np.frombuffer(f.read(), dtype=np.uint8)
    img = cv2.imdecode(data, cv2.IMREAD_COLOR)
    if img is None:
        raise RuntimeError(f"无法读取图片: {path}")
    return img


def imwrite_unicode(path: str, img) -> None:
    """兼容 Windows 中文路径与资源管理器/杀毒短锁的原子图片写入"""
    import time
    ext = os.path.splitext(path)[1] or ".png"
    ok, buf = cv2.imencode(ext, img)
    if not ok:
        raise RuntimeError(f"无法编码图片: {path}")
    raw = buf.tobytes()
    tmp = f"{path}.tmp"
    for attempt in range(5):
        try:
            with open(tmp, "wb") as f:
                f.write(raw)
            os.replace(tmp, path)
            return
        except OSError:
            if attempt == 4:
                raise
            time.sleep(0.1 * (attempt + 1))


def normalize_logical_id(raw_id: str, ctrl_type: str, idx: int, used: set) -> str:
    """规范化 logical_id 为蛇形命名，并确保单图内唯一"""
    prefix_map = {
        "button": "btn",
        "slider": "sld",
        "data_display": "val",
        "icon": "ico",
        "text_label": "lbl",
    }
    clean = re.sub(r"[^a-zA-Z0-9_]+", "_", (raw_id or "").strip().lower()).strip("_")
    if not clean or clean[0].isdigit():
        clean = f"{prefix_map.get(ctrl_type, 'ctrl')}_{idx}"

    candidate = clean
    suffix = 2
    while candidate in used:
        candidate = f"{clean}_{suffix}"
        suffix += 1
    used.add(candidate)
    return candidate


def compute_color_gradients(img):
    """计算 BGR 三通道最大 Sobel 梯度（兼容彩色等亮度色块）"""
    gx = np.max(np.abs(cv2.Sobel(img, cv2.CV_64F, 1, 0, ksize=3)), axis=2)
    gy = np.max(np.abs(cv2.Sobel(img, cv2.CV_64F, 0, 1, ksize=3)), axis=2)
    return gx, gy


def _longest_true_run(mask_1d: np.ndarray) -> int:
    """计算一维布尔数组中最长连续 True 的长度"""
    if mask_1d.size == 0 or not np.any(mask_1d):
        return 0
    padded = np.concatenate(([False], mask_1d, [False]))
    diff = np.diff(padded.astype(np.int8))
    starts = np.where(diff == 1)[0]
    ends = np.where(diff == -1)[0]
    return int(np.max(ends - starts)) if starts.size else 0


def snap_box_to_edge(
    img,
    box,
    pad: int = 10,
    min_strength: float = 25,
    pixel_thresh: float = 15,
    min_coverage: float = 0.6,
    min_run_ratio: float = 0.45,
    require_all_four: bool = False,
    grads=None,
):
    """
    闭合边框四边 Sobel 梯度吸附（三通道梯度 + 连续段长度 + 闭合边框门控）
    返回 (snapped_box, matched_closed_box: bool)
    - 仅当水平和垂直方向共同构成闭合框（至少 3 边命中且横纵各 >=1 边；若 require_all_four 则需 4 边全中）
      才确认该控件存在实体边框/色块并应用吸附，彻底杜绝无边框纯文字单边误吸。
    """
    h, w = img.shape[:2]
    x1, y1, x2, y2 = [
        max(0, min(int(v), w - 1 if i % 2 == 0 else h - 1))
        for i, v in enumerate(box)
    ]
    if x2 <= x1 + 3 or y2 <= y1 + 3:
        return [x1, y1, x2, y2], False

    grad_x, grad_y = grads if grads is not None else compute_color_gradients(img)

    # 若控件较大，适度限制内缩搜索深度防止穿墙吸到内部文字
    bw, bh = x2 - x1, y2 - y1
    # 高度 < 18px 基本为超紧单行纯文字，直接跳过边框吸附交由 text_tight 处理
    if bh < 18:
        return [int(x1), int(y1), int(x2), int(y2)], False
    # 极矮控件（如单行纯文字链接/带下划线文字）容易误触上下边+首字竖画，提高闭合门槛
    strict_four = require_all_four or (bh <= 24)
    eff_min_cov = max(min_coverage, 0.75) if bh <= 24 else min_coverage
    eff_min_run = max(min_run_ratio, 0.65) if bh <= 24 else min_run_ratio
    max_ratio = 0.75 if require_all_four else 0.35
    pad_x = min(pad, max(4, int(bw * max_ratio)))
    # 纵向严格控制搜索半径（避免图标方块下沿跨过空白吸到下方文字上）
    pad_y = min(min(pad, 6) if require_all_four else pad, max(4, int(bh * 0.35)))

    def snap_v(x, ys, ye):
        xs, xe = max(0, x - pad_x), min(w - 1, x + pad_x)
        if xs >= xe or ys >= ye:
            return x, False
        strip = grad_x[ys:ye, xs:xe + 1]
        length = strip.shape[0]
        if length < 6:
            return x, False
        prof = strip.mean(axis=0)
        edge_mask = strip >= pixel_thresh
        covs = edge_mask.mean(axis=0)

        best_pos = x
        best_score = -1.0
        for idx in range(strip.shape[1]):
            if prof[idx] < min_strength or covs[idx] < eff_min_cov:
                continue
            run_ratio = _longest_true_run(edge_mask[:, idx]) / length
            if run_ratio < eff_min_run:
                continue
            pos = xs + idx
            dist_penalty = 1.0 - 0.25 * abs(pos - x) / max(1, pad_x)
            score = float(prof[idx] * covs[idx] * dist_penalty)
            if score > best_score:
                best_score = score
                best_pos = pos
        return best_pos, (best_score >= 0.0)

    def snap_h(y, xs, xe):
        ys, ye = max(0, y - pad_y), min(h - 1, y + pad_y)
        if ys >= ye or xs >= xe:
            return y, False
        strip = grad_y[ys:ye + 1, xs:xe]
        length = strip.shape[1]
        if length < 6:
            return y, False
        prof = strip.mean(axis=1)
        edge_mask = strip >= pixel_thresh
        covs = edge_mask.mean(axis=1)

        best_pos = y
        best_score = -1.0
        for idx in range(strip.shape[0]):
            if prof[idx] < min_strength or covs[idx] < eff_min_cov:
                continue
            run_ratio = _longest_true_run(edge_mask[idx, :]) / length
            if run_ratio < eff_min_run:
                continue
            pos = ys + idx
            dist_penalty = 1.0 - 0.25 * abs(pos - y) / max(1, pad_y)
            score = float(prof[idx] * covs[idx] * dist_penalty)
            if score > best_score:
                best_score = score
                best_pos = pos
        return best_pos, (best_score >= 0.0)

    nx1, ok_l = snap_v(x1, y1, y2)
    nx2, ok_r = snap_v(x2, y1, y2)
    # 先用试探出的左右边界约束上下边搜索范围
    tx1, tx2 = (nx1, nx2) if nx2 > nx1 + 3 else (x1, x2)
    ny1, ok_t = snap_h(y1, tx1, tx2)
    ny2, ok_b = snap_h(y2, tx1, tx2)

    # 若上下边已命中，再用精准上下边复查左右边（提高圆角/偏框命中率）
    if (ok_t or ok_b) and ny2 > ny1 + 3:
        nx1, ok_l = snap_v(x1, ny1, ny2)
        nx2, ok_r = snap_v(x2, ny1, ny2)

    h_hits = int(ok_t) + int(ok_b)
    v_hits = int(ok_l) + int(ok_r)
    total_hits = h_hits + v_hits

    closed_ok = (total_hits == 4) if strict_four else (
        h_hits >= 1 and v_hits >= 1 and total_hits >= 3
    )

    if closed_ok and nx2 > nx1 + 3 and ny2 > ny1 + 3:
        # 防止极端缩水或膨胀变形
        new_w, new_h = nx2 - nx1, ny2 - ny1
        if new_w >= bw * 0.55 and new_h >= bh * 0.55:
            return [int(nx1), int(ny1), int(nx2), int(ny2)], True

    return [int(x1), int(y1), int(x2), int(y2)], False


def _overlap_1d(a1: int, a2: int, b1: int, b2: int) -> int:
    return max(0, min(a2, b2) - max(a1, b1))


def snap_text_box(
    img,
    raw_box,
    all_raw_boxes,
    self_idx: int,
    obstacle_boxes=None,
    margin: int = 2,
    prior_dy: float = 0.0,
):
    """
    无边框纯文字 / 标签 / 纯文字链接的像素级紧致包围盒精修
    1. 自动按同行列邻居截断搜索窗，避免误吞相邻控件；
    2. 自动区分“平滑/纯色背景”与“复杂壁纸背景（Top-Hat/Black-Hat 形态学提字）”；
    3. 过滤分割线与已锁定的实体边框障碍，水平连通域聚类并紧缩至文字精确外包络 + margin。
    返回 (refined_box, matched: bool)
    """
    h, w = img.shape[:2]
    rx1, ry1, rx2, ry2 = [
        max(0, min(int(v), w - 1 if i % 2 == 0 else h - 1))
        for i, v in enumerate(raw_box)
    ]
    bw, bh = rx2 - rx1, ry2 - ry1
    if bw < 5 or bh < 5:
        return [rx1, ry1, rx2, ry2], False

    # 1. 带邻居防撞约束的局部搜索窗（适配 Hydrogen 等高精度模型，避免搜索窗过大吞入远处阴影/装饰）
    pad_x = max(10, min(18, int(bh * 0.75)))
    pad_y = max(8, min(14, int(bh * 0.55)))
    sx1, sy1 = max(0, rx1 - pad_x), max(0, ry1 - pad_y)
    sx2, sy2 = min(w, rx2 + pad_x), min(h, ry2 + pad_y)

    for j, ob in enumerate(all_raw_boxes):
        if j == self_idx:
            continue
        ox1, oy1, ox2, oy2 = ob
        # 同行左右邻居：纵向有明显重叠且横向分离
        v_ov = _overlap_1d(ry1, ry2, oy1, oy2)
        if v_ov >= min(bh, max(1, oy2 - oy1)) * 0.3:
            if ox2 <= rx1 + 4:
                mid_x = (ox2 + rx1) // 2
                sx1 = max(sx1, min(rx1 - 2, mid_x + 1))
            elif ox1 >= rx2 - 4:
                mid_x = (rx2 + ox1) // 2
                sx2 = min(sx2, max(rx2 + 2, mid_x - 1))

        # 同列上下邻居：横向有明显重叠且纵向分离
        h_ov = _overlap_1d(rx1, rx2, ox1, ox2)
        if h_ov >= min(bw, max(1, ox2 - ox1)) * 0.3:
            if oy2 <= ry1 + 4:
                # 若上方邻居已被锁定在 obstacle_boxes 中，直接紧贴其真实底边 oy2+1；否则取中点
                if obstacle_boxes and ob in obstacle_boxes:
                    sy1 = max(sy1, oy2 + 1)
                else:
                    mid_y = (oy2 + ry1) // 2
                    sy1 = max(sy1, min(ry1 - 2, mid_y + 1))
            elif oy1 >= ry2 - 4:
                if obstacle_boxes and ob in obstacle_boxes:
                    sy2 = min(sy2, oy1 - 1)
                else:
                    mid_y = (ry2 + oy1) // 2
                    sy2 = min(sy2, max(ry2 + 2, mid_y - 1))

    if sx2 <= sx1 + 5 or sy2 <= sy1 + 5:
        return [rx1, ry1, rx2, ry2], False

    roi = img[sy1:sy2, sx1:sx2]
    rh, rw = roi.shape[:2]

    # 构造障碍物掩膜（将已确定的实体边框控件区域屏蔽，防止标签吞进上方图标/按钮）
    valid_mask = np.ones((rh, rw), dtype=np.uint8)
    if obstacle_boxes:
        for ox1, oy1, ox2, oy2 in obstacle_boxes:
            ix1 = max(0, ox1 - sx1 - 1)
            iy1 = max(0, oy1 - sy1 - 1)
            ix2 = min(rw, ox2 - sx1 + 2)
            iy2 = min(rh, oy2 - sy1 + 2)
            if ix2 > ix1 and iy2 > iy1:
                valid_mask[iy1:iy2, ix1:ix2] = 0

    # 2. 估计局部背景均匀度并自适应提取文字前景掩膜
    border_pts = []
    for sl_y, sl_x in [
        (slice(0, min(2, rh)), slice(None)),
        (slice(max(0, rh - 2), rh), slice(None)),
        (slice(None), slice(0, min(2, rw))),
        (slice(None), slice(max(0, rw - 2), rw)),
    ]:
        vm = valid_mask[sl_y, sl_x] > 0
        if np.any(vm):
            border_pts.append(roi[sl_y, sl_x][vm])
    if not border_pts:
        return [rx1, ry1, rx2, ry2], False

    border_arr = np.concatenate(border_pts, axis=0)
    bg_color = np.median(border_arr, axis=0)
    # 使用 MAD/标准差衡量背景干净程度
    bg_mad = float(np.median(np.abs(border_arr - bg_color)))
    bg_std = float(np.std(border_arr, axis=0).mean())

    is_clean_bg = (bg_std < 28.0 or bg_mad < 10.0)
    if is_clean_bg:
        # 情况 A：干净/纯色背景 —— 结合文字自身对比度峰值的自适应欧氏色差，滤除微弱渐变/外发光阴影
        diff = np.linalg.norm(roi.astype(np.float32) - bg_color.astype(np.float32), axis=2)
        lrx1_t, lry1_t = max(0, rx1 - sx1), max(0, ry1 - sy1)
        lrx2_t, lry2_t = min(rw, rx2 - sx1 + 1), min(rh, ry2 - sy1 + 1)
        raw_diff = diff[lry1_t:lry2_t, lrx1_t:lrx2_t]
        peak_diff = float(np.percentile(raw_diff, 96)) if raw_diff.size else 0.0
        thresh = max(22.0, min(55.0, bg_std * 2.2), peak_diff * 0.38)
        fg_mask = (diff >= thresh).astype(np.uint8) * 255
    else:
        # 情况 B：复杂纹理/壁纸背景 —— 形态学 Top-Hat / Black-Hat 滤除背景起伏提取高对比度文字
        gray = cv2.cvtColor(roi, cv2.COLOR_BGR2GRAY)
        k_sz = max(11, min(25, (int(bh * 0.85) | 1)))
        k_hat = cv2.getStructuringElement(cv2.MORPH_RECT, (k_sz, k_sz))
        tophat = cv2.morphologyEx(gray, cv2.MORPH_TOPHAT, k_hat)
        blackhat = cv2.morphologyEx(gray, cv2.MORPH_BLACKHAT, k_hat)

        # 在 raw_box 映射区域内比较亮字与暗字谁占优
        lrx1, lry1 = max(0, rx1 - sx1), max(0, ry1 - sy1)
        lrx2, lry2 = min(rw, rx2 - sx1), min(rh, ry2 - sy1)
        sub_t = tophat[lry1:lry2, lrx1:lrx2]
        sub_b = blackhat[lry1:lry2, lrx1:lrx2]
        t_peak = float(np.percentile(sub_t, 98)) if sub_t.size else 0.0
        b_peak = float(np.percentile(sub_b, 98)) if sub_b.size else 0.0
        resp = tophat if t_peak >= b_peak else blackhat
        peak = max(t_peak, b_peak)
        if peak < 65.0:
            # 复杂背景且文字对比度不足，安全回退 raw_box
            return [rx1, ry1, rx2, ry2], False
        fg_mask = (resp >= max(55.0, peak * 0.42)).astype(np.uint8) * 255

    # 应用障碍物掩膜
    fg_mask = cv2.bitwise_and(fg_mask, valid_mask * 255)

    # 3. 预清洗字符掩膜：去除噪点、细长跨页分割线和过大色块
    n_cc, cc_labels, cc_stats, _ = cv2.connectedComponentsWithStats(fg_mask)
    clean_mask = np.zeros_like(fg_mask)
    char_heights = []
    max_char_h = max(bh * 1.45, 45)
    for i in range(1, n_cc):
        cx, cy, cw, ch, area = cc_stats[i]
        # 跳过孤立单像素噪点
        if area <= 1:
            continue
        # 跳过跨页/全宽细水平分割线
        if ch <= 3 and cw >= max(rw * 0.75, bw * 0.9):
            continue
        # 跳过高窄竖分割线
        if cw <= 2 and ch >= rh * 0.85:
            continue
        # 跳过超出文字高度上限的大图形
        if ch > max_char_h:
            continue
        clean_mask[cc_labels == i] = 255
        if ch >= 5:
            char_heights.append(ch)

    if not char_heights:
        return [rx1, ry1, rx2, ry2], False

    est_ch = float(np.median(char_heights))
    # 4. 纯水平闭运算（垂直核=1，绝不把上下两行粘连！）
    merge_gap = max(10, min(26, int(round(est_ch * 1.35))))
    closed = cv2.morphologyEx(
        clean_mask,
        cv2.MORPH_CLOSE,
        cv2.getStructuringElement(cv2.MORPH_RECT, (merge_gap, 1)),
    )

    n_blk, _, blk_stats, _ = cv2.connectedComponentsWithStats(closed)
    # raw_box 在 ROI 内的局部坐标
    lrx1, lry1, lrx2, lry2 = rx1 - sx1, ry1 - sy1, rx2 - sx1, ry2 - sy1
    rcx, rcy = (lrx1 + lrx2) / 2.0, (lry1 + lry2) / 2.0

    # 收集所有合理候选水平文本块
    cands = []
    for i in range(1, n_blk):
        bx, by, cw, ch, area = blk_stats[i]
        if cw < 3 or ch < 5:
            continue
        cands.append((bx, by, bx + cw, by + ch))

    if not cands:
        return [rx1, ry1, rx2, ry2], False

    # 将候选块按垂直行分组（同一行纵坐标重叠）
    cands.sort(key=lambda b: b[1])
    rows = []
    for b in cands:
        placed = False
        for row in rows:
            ry_min = min(x[1] for x in row)
            ry_max = max(x[3] for x in row)
            ov = _overlap_1d(b[1], b[3], ry_min, ry_max)
            min_h = min(b[3] - b[1], ry_max - ry_min)
            if ov >= max(2, min_h * 0.35):
                row.append(b)
                placed = True
                break
        if not placed:
            rows.append([b])

    # 在每一行内，筛选与 raw_box 横向关联的文本块组并打分选最佳行
    best_row_box = None
    best_score = -1e9
    for row in rows:
        # 取该行内与 raw_box 横向相交或在 merge_gap 邻近链内的块
        row_sorted = sorted(row, key=lambda b: b[0])
        # 先找与 raw_box 横向有交集（或扩 12px 有交集）的种子块
        seeds = [
            idx
            for idx, b in enumerate(row_sorted)
            if _overlap_1d(b[0], b[2], lrx1 - 10, lrx2 + 10) > 0
        ]
        if not seeds:
            continue
        # 从种子块向左右生长：只要水平间距 <= max(merge_gap * 1.4, 18)（同一短语的词间距）就并入
        word_gap = max(int(merge_gap * 1.4), 18)
        lo, hi = min(seeds), max(seeds)
        while lo > 0 and (row_sorted[lo][0] - row_sorted[lo - 1][2]) <= word_gap:
            lo -= 1
        while hi + 1 < len(row_sorted) and (row_sorted[hi + 1][0] - row_sorted[hi][2]) <= word_gap:
            hi += 1
        selected = row_sorted[lo : hi + 1]

        ux1 = min(b[0] for b in selected)
        uy1 = min(b[1] for b in selected)
        ux2 = max(b[2] for b in selected)
        uy2 = max(b[3] for b in selected)

        # 用 clean_mask 做像素级精确紧缩
        sub = clean_mask[uy1:uy2, ux1:ux2]
        ys, xs = np.where(sub > 0)
        if xs.size == 0:
            continue
        tx1, ty1 = ux1 + int(xs.min()), uy1 + int(ys.min())
        tx2, ty2 = ux1 + int(xs.max()), uy1 + int(ys.max())
        # 过滤实心色块（如相邻图标的底边白块）：文字笔画填充密度不会极高
        tight_sub = clean_mask[ty1 : ty2 + 1, tx1 : tx2 + 1]
        if tight_sub.size > 0 and (tight_sub > 0).mean() > 0.80:
            continue

        # 计算与 raw_box 的综合匹配分（引入同列漂移先验 prior_dy + 连续重叠度 + 宽度相似度）
        gx1, gy1, gx2, gy2 = sx1 + tx1, sy1 + ty1, sx1 + tx2, sy1 + ty2
        tcx, tcy = (tx1 + tx2) / 2.0, (ty1 + ty2) / 2.0
        est_rcy = rcy + prior_dy
        dy = abs(tcy - est_rcy)
        dx = abs(tcx - rcx)
        cand_w = max(1, tx2 - tx1)
        cand_h = max(1, ty2 - ty1)
        h_ov = _overlap_1d(tx1, tx2, lrx1, lrx2)
        h_ratio = h_ov / max(1.0, min(cand_w, bw))
        v_ov = _overlap_1d(ty1, ty2, lry1 + prior_dy, lry2 + prior_dy)
        v_ratio = v_ov / max(1.0, min(cand_h, bh))
        w_sim = min(cand_w, bw) / max(1.0, max(cand_w, bw))

        # 检查候选框中心是否更靠近某个其他同列控件（防止漂移时抢走下一行文字）
        stolen = False
        g_cx, g_cy = (gx1 + gx2) / 2.0, (gy1 + gy2) / 2.0
        for j, ob in enumerate(all_raw_boxes):
            if j == self_idx:
                continue
            ox1, oy1, ox2, oy2 = ob
            if ox1 <= g_cx <= ox2 and oy1 <= g_cy <= oy2:
                if not (rx1 <= g_cx <= rx2 and ry1 <= g_cy <= ry2):
                    stolen = True
                    break
        if stolen:
            continue

        score = v_ratio * 25.0 + h_ratio * 35.0 + w_sim * 20.0 - dy * 2.2 - dx * 0.4
        if score > best_score:
            best_score = score
            best_row_box = (gx1, gy1, gx2, gy2)

    if best_row_box is None:
        return [rx1, ry1, rx2, ry2], False

    gx1, gy1, gx2, gy2 = best_row_box
    # 加上舒适呼吸边距（防止红框紧压文字笔画）
    fx1 = max(0, gx1 - margin)
    fy1 = max(0, gy1 - margin)
    fx2 = min(w - 1, gx2 + margin)
    fy2 = min(h - 1, gy2 + margin)

    # 5. 安全合理性兜底检查
    fw, fh = fx2 - fx1, fy2 - fy1
    if fw < 6 or fh < 6:
        return [rx1, ry1, rx2, ry2], False
    # 复杂纹理背景（壁纸等）极易粘连背景高光，严格限制膨胀幅度，超限则保留模型精准 raw_box
    if not is_clean_bg:
        if fh > bh + 5 or fw > bw + 10 or abs((fy1 + fy2) / 2.0 - (ry1 + ry2) / 2.0) > 10.0:
            return [rx1, ry1, rx2, ry2], False
    # 通用防膨胀保护：单行文字精修后高度不应暴涨（否则说明粘连了下方壁纸高光或图形）
    if fw > max(bw * 1.65, bw + 45) or fh > max(bh * 1.35, bh + 6):
        return [rx1, ry1, rx2, ry2], False
    # 中心偏移不能超过允许上限（允许最多 30px 回拉多行累加漂移）
    if abs((fy1 + fy2) / 2.0 - (ry1 + ry2) / 2.0) > max(30.0, bh * 1.5):
        return [rx1, ry1, rx2, ry2], False

    return [int(fx1), int(fy1), int(fx2), int(fy2)], True


def snap_icon_solid_box(
    img,
    raw_box,
    all_raw_boxes,
    self_idx: int,
    obstacle_boxes=None,
    pad: int = 10,
    color_tol: float = 22.0,
    max_bg_std: float = 18.0,
    min_fg_pixels: int = 16,
):
    """
    纯色/近纯色背景下的无框异形图标前景连通域紧致精修（Pass 2b: icon_solid）
    - 仅当局部外围背景高度均匀（bg_std < max_bg_std 或 bg_mad < 6）才触发；
    - 渐变/复杂纹理背景安全返回 (raw_box, False)，绝不误切图标。
    """
    h, w = img.shape[:2]
    rx1, ry1, rx2, ry2 = [
        max(0, min(int(v), w - 1 if i % 2 == 0 else h - 1))
        for i, v in enumerate(raw_box)
    ]
    bw, bh = rx2 - rx1, ry2 - ry1
    if bw < 6 or bh < 6:
        return [rx1, ry1, rx2, ry2], False

    sx1, sy1 = max(0, rx1 - pad), max(0, ry1 - pad)
    sx2, sy2 = min(w, rx2 + pad + 1), min(h, ry2 + pad + 1)

    for j, ob in enumerate(all_raw_boxes):
        if j == self_idx:
            continue
        ox1, oy1, ox2, oy2 = ob
        v_ov = _overlap_1d(ry1, ry2, oy1, oy2)
        if v_ov >= min(bh, max(1, oy2 - oy1)) * 0.3:
            if ox2 <= rx1 + 3:
                sx1 = max(sx1, min(rx1 - 1, (ox2 + rx1) // 2 + 1))
            elif ox1 >= rx2 - 3:
                sx2 = min(sx2, max(rx2 + 2, (rx2 + ox1) // 2))
        h_ov = _overlap_1d(rx1, rx2, ox1, ox2)
        if h_ov >= min(bw, max(1, ox2 - ox1)) * 0.3:
            if oy2 <= ry1 + 3:
                sy1 = max(sy1, min(ry1 - 1, (oy2 + ry1) // 2 + 1))
            elif oy1 >= ry2 - 3:
                sy2 = min(sy2, max(ry2 + 2, (ry2 + oy1) // 2))

    if sx2 <= sx1 + 5 or sy2 <= sy1 + 5:
        return [rx1, ry1, rx2, ry2], False

    roi = img[sy1:sy2, sx1:sx2]
    rh, rw = roi.shape[:2]
    valid_mask = np.ones((rh, rw), dtype=np.uint8)
    if obstacle_boxes:
        for ox1, oy1, ox2, oy2 in obstacle_boxes:
            ix1 = max(0, ox1 - sx1 - 1)
            iy1 = max(0, oy1 - sy1 - 1)
            ix2 = min(rw, ox2 - sx1 + 2)
            iy2 = min(rh, oy2 - sy1 + 2)
            if ix2 > ix1 and iy2 > iy1:
                valid_mask[iy1:iy2, ix1:ix2] = 0

    border_pts = []
    for sl_y, sl_x in [
        (slice(0, min(2, rh)), slice(None)),
        (slice(max(0, rh - 2), rh), slice(None)),
        (slice(None), slice(0, min(2, rw))),
        (slice(None), slice(max(0, rw - 2), rw)),
    ]:
        vm = valid_mask[sl_y, sl_x] > 0
        if np.any(vm):
            border_pts.append(roi[sl_y, sl_x][vm])
    if not border_pts:
        return [rx1, ry1, rx2, ry2], False

    border_arr = np.concatenate(border_pts, axis=0).astype(np.float32)
    bg_color = np.median(border_arr, axis=0)
    border_diffs = np.max(np.abs(border_arr - bg_color), axis=1)
    bg_mad = float(np.median(border_diffs))
    bg_p85 = float(np.percentile(border_diffs, 85))
    bg_std = float(np.std(border_arr, axis=0).mean())
    # 必须四周背景整体均匀（过滤跨弹窗边角/双色背景误吸）
    if bg_p85 > 28.0 or bg_mad >= 8.0 or bg_std >= max_bg_std * 1.4:
        return [rx1, ry1, rx2, ry2], False

    diff = np.max(np.abs(roi.astype(np.float32) - bg_color), axis=2)
    thresh = max(color_tol, bg_p85 * 1.4)
    fg_mask = ((diff >= thresh) & (valid_mask > 0)).astype(np.uint8) * 255

    n_cc, cc_labels, cc_stats, _ = cv2.connectedComponentsWithStats(fg_mask, connectivity=8)
    lrx1, lry1, lrx2, lry2 = rx1 - sx1, ry1 - sy1, rx2 - sx1, ry2 - sy1
    keep = np.zeros_like(fg_mask)
    kept_area = 0
    for i in range(1, n_cc):
        cx, cy, cw, ch, area = cc_stats[i]
        if area < 4:
            continue
        if _overlap_1d(cx, cx + cw - 1, lrx1, lrx2) > 0 and _overlap_1d(cy, cy + ch - 1, lry1, lry2) > 0:
            keep[cc_labels == i] = 255
            kept_area += int(area)

    if kept_area < min_fg_pixels:
        return [rx1, ry1, rx2, ry2], False

    ys, xs = np.where(keep > 0)
    fx1, fy1 = sx1 + int(xs.min()), sy1 + int(ys.min())
    fx2, fy2 = sx1 + int(xs.max()), sy1 + int(ys.max())
    fw, fh = fx2 - fx1, fy2 - fy1
    if fw < 6 or fh < 6 or fw > max(bw * 1.45, bw + 18) or fh > max(bh * 1.45, bh + 18):
        return [rx1, ry1, rx2, ry2], False
    if fw < bw * 0.35 or fh < bh * 0.35:
        return [rx1, ry1, rx2, ry2], False
    return [int(fx1), int(fy1), int(fx2), int(fy2)], True


def detect_single_image(client, model_name: str, img_path: str, disable_thinking: bool = True):
    """调用视觉模型识别单张 UI 底图中的控件（0~1000 归一化坐标 + 按钮/标签拆分）"""
    img = imread_unicode(img_path)
    h, w = img.shape[:2]
    mime_type, _ = mimetypes.guess_type(img_path)
    if not mime_type:
        mime_type = "image/png"

    with open(img_path, "rb") as f:
        b64 = base64.b64encode(f.read()).decode("utf-8")

    prompt = f"""你是嵌入式单片机串口屏 UI 分析专家。原图分辨率为 {w}x{h}。
请识别图中所有需要交互或动态显示的 UI 控件，忽略纯装饰背景线和无关装饰元素。
严格只返回 JSON 对象，不要包含任何 Markdown 标记或多余解释，格式如下：
{{
  "controls": [
    {{
      "logical_id": "语义化英文蛇形逻辑名，如 btn_start / sld_volume / val_temp / ico_wifi / lbl_title",
      "type": "button | slider | data_display | icon | text_label",
      "text": "控件上的原始文字或数字，无则留空字符串",
      "meaning": "简短中文功能描述",
      "raw_box": [x1, y1, x2, y2]
    }}
  ]
}}
核心要求：
1. 【严格拆分复合控件】：
   - 如果一个图形按钮/图标带有**外部独立文字标签**（如：图标+下方名称、图形按钮+下方/右侧说明文字、小图标+右侧文字），**必须拆分为两个独立控件**：
     * 图形/按钮本体标为 `button` 或 `icon`（`raw_box` 只紧框图形/方块本体，绝不包含外部文字）；
     * 外部文字标为 `text_label`（`raw_box` 只紧框文字本身，`text` 填文字内容，并与图形共享相近语义前缀，如 `ico_bilibili` + `lbl_bilibili`）。
   - 仅当文字完全位于实体边框或实心背景色块内部时（如带底色的按钮、带框输入框内的占位字），才保留为一个整体控件。
2. `type` 必须严格限定在 `button`、`slider`、`data_display`、`icon`、`text_label` 五种之一：
   - 仅含纯文字且无实体边框/底色的静态标题、独立标签、纯文字导航项请优先标为 `text_label`（若强调可点击的纯文字链接可标 `button`，但框仍须紧贴文字）；
   - 带实体边框/色块的可点击控件标为 `button`；动态数值/输入框标为 `data_display`。
3. `logical_id` 必须为小写英文蛇形命名，语义清晰且在同张图内唯一。
4. `raw_box` 必须使用 **0~1000 整数归一化坐标** `[左上x, 左上y, 右下x, 右下y]`（整图左上角为 `[0, 0]`，右下角为 `[1000, 1000]`），请尽量紧贴目标真实外边缘。"""

    req_kwargs = {
        "model": model_name,
        "temperature": 0.0,
        "messages": [
            {
                "role": "user",
                "content": [
                    {
                        "type": "image_url",
                        "image_url": {"url": f"data:{mime_type};base64,{b64}"},
                    },
                    {"type": "text", "text": prompt},
                ],
            }
        ],
    }
    if disable_thinking:
        req_kwargs["extra_body"] = {"enable_thinking": False}
    else:
        req_kwargs["response_format"] = {"type": "json_object"}

    resp = client.chat.completions.create(**req_kwargs)
    raw = (resp.choices[0].message.content or "").strip()
    m = re.search(r"\{[\s\S]*\}", raw)
    data = json.loads(m.group(0) if m else raw)
    controls = data.get("controls", [])

    # 将 0~1000 归一化坐标精准换算回原图像素坐标
    for c in controls:
        box_vals = c.get("raw_box") or c.get("box")
        if not box_vals or len(box_vals) != 4:
            continue
        nx1, ny1, nx2, ny2 = [float(v) for v in box_vals]
        # 兜底：若模型已直接返回超过 1000 的像素坐标则不重复缩放
        if max(nx1, ny1, nx2, ny2) <= 1000.0:
            px1 = int(round(nx1 * w / 1000.0))
            py1 = int(round(ny1 * h / 1000.0))
            px2 = int(round(nx2 * w / 1000.0))
            py2 = int(round(ny2 * h / 1000.0))
        else:
            px1, py1, px2, py2 = int(round(nx1)), int(round(ny1)), int(round(nx2)), int(round(ny2))
        px1, px2 = max(0, min(px1, w - 1)), max(0, min(px2, w - 1))
        py1, py2 = max(0, min(py1, h - 1)), max(0, min(py2, h - 1))
        if px2 < px1:
            px1, px2 = px2, px1
        if py2 < py1:
            py1, py2 = py2, py1
        c["raw_box"] = [px1, py1, px2, py2]

    return img, w, h, controls


def render_preview(img, controls, out_path: str) -> None:
    """绘制验收预览图：细黄线=AI原始框，粗红线=吸附后最终框，左上角标注 #id"""
    preview = img.copy()
    for c in controls:
        raw_box = c["raw_box"]
        final_box = c["box"]
        idx = c["id"]
        cv2.rectangle(
            preview,
            (raw_box[0], raw_box[1]),
            (raw_box[2], raw_box[3]),
            (0, 255, 255),
            1,
        )
        cv2.rectangle(
            preview,
            (final_box[0], final_box[1]),
            (final_box[2], final_box[3]),
            (0, 0, 255),
            2,
        )
        cv2.putText(
            preview,
            f"#{idx}",
            (final_box[0], max(15, final_box[1] - 4)),
            cv2.FONT_HERSHEY_SIMPLEX,
            0.5,
            (0, 0, 255),
            1,
        )
    imwrite_unicode(out_path, preview)


def collect_images(image_dir: str):
    patterns = ("*.png", "*.jpg", "*.jpeg", "*.bmp")
    paths = []
    for pat in patterns:
        paths.extend(glob.glob(os.path.join(image_dir, pat)))
    return sorted(set(paths))


def load_existing_json(path: str) -> dict:
    if not os.path.exists(path):
        return {}
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except Exception as exc:
        print(f"警告: 读取旧 {path} 失败（将重新生成）: {exc}")
        return {}


def parse_args():
    parser = argparse.ArgumentParser(
        description="单片机串口屏 UI 控件批量识别、边缘吸附与验收流水线（第一阶段）"
    )
    parser.add_argument(
        "--provider",
        choices=list(PROVIDER_PRESETS.keys()),
        default=DEFAULT_PROVIDER if DEFAULT_PROVIDER in PROVIDER_PRESETS else "bailian",
        help="视觉模型服务商预设：bailian（默认 qwen4-max）或 deepseek",
    )
    parser.add_argument("--image-dir", default=DEFAULT_IMAGE_DIR, help="输入底图目录，默认 images")
    parser.add_argument("--preview-dir", default=DEFAULT_PREVIEW_DIR, help="验收预览图目录，默认 preview")
    parser.add_argument("--output", default=DEFAULT_OUTPUT_JSON, help="输出 JSON 路径，默认 controls.json")
    parser.add_argument("--model", default=None, help="覆盖视觉模型 ID（如 qwen4-max / qwen3.5-flash / deepseek-flash）")
    parser.add_argument("--base-url", default=None, help="覆盖 API Base URL")
    parser.add_argument("--pad", type=int, default=10, help="边缘吸附搜索半径，默认 10")
    parser.add_argument("--min-strength", type=float, default=25, help="平均梯度阈值，默认 25")
    parser.add_argument("--pixel-thresh", type=float, default=15, help="单像素边缘阈值，默认 15")
    parser.add_argument("--min-coverage", type=float, default=0.6, help="连续边框覆盖率阈值，默认 0.6")
    parser.add_argument("--text-margin", type=int, default=2, help="无边框文字紧致框的外扩呼吸边距（像素），默认 2")
    parser.add_argument("--no-text-snap", action="store_true", help="关闭无边框纯文字紧致包围盒精修")
    parser.add_argument("--no-icon-solid", action="store_true", help="关闭纯色背景无框图标的前景连通域精修")
    parser.add_argument("--force", action="store_true", help="忽略 MD5 缓存，强制重新识别全部图片")
    parser.add_argument("--re-snap", action="store_true", help="复用已有 controls.json 中的 raw_box，仅重跑本地 OpenCV 吸附与预览（不调用 API）")
    return parser.parse_args()


def refine_controls(img, raw_controls, args):
    """
    双模态两阶段 OpenCV 精修流水线：
    - Pass 1 (box_edge): 先锁定所有带实体边框/色块的控件（三通道梯度 + 闭合边框门控）；
    - Pass 2 (text_tight): 将已锁定的实体框作为障碍物，对无边框纯文字/链接/标签执行紧致文字包围盒精修。
    """
    grads = compute_color_gradients(img)
    items = []
    used_ids = set()

    for idx, c in enumerate(raw_controls, 1):
        ctrl_type = str(c.get("type", "")).strip()
        if ctrl_type not in ALLOWED_TYPES:
            ctrl_type = "text_label"

        raw_box_vals = c.get("raw_box") or c.get("box")
        if not raw_box_vals or len(raw_box_vals) != 4:
            continue
        raw_box = [int(round(float(v))) for v in raw_box_vals]

        logical_id = normalize_logical_id(
            c.get("logical_id", ""), ctrl_type, idx, used_ids
        )
        items.append(
            {
                "id": idx,
                "logical_id": logical_id,
                "type": ctrl_type,
                "text": str(c.get("text", "")),
                "meaning": str(c.get("meaning", "")),
                "raw_box": raw_box,
                "box": list(raw_box),
                "snap_mode": "none",
            }
        )

    # Pass 1: 实体边框 / 色块闭合吸附（注：无文字正方形/圆形图标按钮优先留给 Pass 2b icon_solid，避免切掉圆弧或锁环）
    locked_boxes = []
    all_raw_boxes = [it["raw_box"] for it in items]
    for i, item in enumerate(items):
        ctrl_type = item["type"]
        raw_box = item["raw_box"]
        bw = max(1, raw_box[2] - raw_box[0])
        bh = max(1, raw_box[3] - raw_box[1])
        is_textless_icon_btn = (
            ctrl_type == "button"
            and not item["text"].strip()
            and 0.65 <= (bw / bh) <= 1.55
            and max(bw, bh) <= 96
        )

        # 对 icon 和无文字小图标按钮，若局部底色均匀，优先用 icon_solid 保留完整异形轮廓（如锁环、电源圆环）
        if (ctrl_type == "icon" or is_textless_icon_btn) and not getattr(args, "no_icon_solid", False):
            solid_box, solid_ok = snap_icon_solid_box(
                img,
                raw_box,
                all_raw_boxes,
                self_idx=i,
                obstacle_boxes=locked_boxes,
                pad=args.pad,
            )
            if solid_ok:
                item["box"] = solid_box
                item["snap_mode"] = "icon_solid"
                locked_boxes.append(solid_box)
                continue

        if ctrl_type in SNAP_TYPES:
            snapped, ok = snap_box_to_edge(
                img,
                raw_box,
                pad=args.pad,
                min_strength=args.min_strength,
                pixel_thresh=args.pixel_thresh,
                min_coverage=args.min_coverage,
                require_all_four=False,
                grads=grads,
            )
            if ok:
                item["box"] = snapped
                item["snap_mode"] = "box_edge"
                locked_boxes.append(snapped)
            elif ctrl_type == "button" and not getattr(args, "no_icon_solid", False):
                # 圆形/胶囊形实体按钮（四边非直线导致 box_edge 未命中）：尝试纯色背景前景轮廓精修，绝不落入 text_tight 切掉按钮本体
                solid_box, solid_ok = snap_icon_solid_box(
                    img,
                    raw_box,
                    all_raw_boxes,
                    self_idx=i,
                    obstacle_boxes=locked_boxes,
                    pad=args.pad,
                )
                if solid_ok:
                    item["box"] = solid_box
                    item["snap_mode"] = "icon_solid"
                    locked_boxes.append(solid_box)
        elif ctrl_type == "icon":
            # 渐变/复杂背景下的实体 4 边方块/圆角容器图标
            snapped, ok = snap_box_to_edge(
                img,
                raw_box,
                pad=max(args.pad, 12),
                min_strength=args.min_strength,
                pixel_thresh=args.pixel_thresh,
                min_coverage=args.min_coverage,
                require_all_four=True,
                grads=grads,
            )
            if ok:
                item["box"] = snapped
                item["snap_mode"] = "box_edge"
                locked_boxes.append(snapped)

    # Pass 2: 按从上到下、从左到右顺序精修无边框纯文字（实时更新已锁定框 + 传递同列纵向漂移先验）
    if not args.no_text_snap:
        all_ref_boxes = [it["box"] for it in items]
        refined_dys = {}  # idx -> 纵向漂移量 (refined_cy - raw_cy)
        order = sorted(range(len(items)), key=lambda idx: (items[idx]["raw_box"][1], items[idx]["raw_box"][0]))
        for i in order:
            item = items[i]
            if item["snap_mode"] != "none":
                continue
            # 跳过纯图形 icon
            if item["type"] == "icon":
                continue
            # 关键：DGUS 空占位动态数值区（无预绘文字，text 为空）绝不做 text_tight，防止吞并左右图标或 °C/% 单位！
            if item["type"] == "data_display" and not item["text"].strip():
                continue
            # 查找同列紧邻上方已精修文字控件的纵向系统漂移作为先验（解决列表逐行累加漂移）
            rx1, ry1, rx2, ry2 = item["raw_box"]
            bw = max(1, rx2 - rx1)
            prior_dy = 0.0
            best_gap = 60
            for prev_i, prev_dy in refined_dys.items():
                px1, py1, px2, py2 = items[prev_i]["raw_box"]
                gap = ry1 - py2
                if -5 <= gap <= best_gap:
                    h_ov = _overlap_1d(rx1, rx2, px1, px2)
                    if h_ov >= min(bw, max(1, px2 - px1)) * 0.45 and abs(rx1 - px1) <= 20:
                        best_gap = gap
                        prior_dy = prev_dy * 0.85

            refined, ok = snap_text_box(
                img,
                item["raw_box"],
                all_ref_boxes,
                self_idx=i,
                obstacle_boxes=locked_boxes,
                margin=args.text_margin,
                prior_dy=prior_dy,
            )
            if ok:
                # 防止 button 落入 text_tight 时把整个按钮框缩水成内部小文字
                if item["type"] == "button":
                    rw0 = max(1, rx2 - rx1)
                    rh0 = max(1, ry2 - ry1)
                    if (refined[2] - refined[0]) < rw0 * 0.65 or (refined[3] - refined[1]) < rh0 * 0.65:
                        continue
                item["box"] = refined
                item["snap_mode"] = "text_tight"
                all_ref_boxes[i] = refined
                locked_boxes.append(refined)
                refined_dys[i] = ((refined[1] + refined[3]) - (ry1 + ry2)) / 2.0

    # Pass 2b: 纯色/近纯色背景下的无框异形图标前景连通域精修
    if not getattr(args, "no_icon_solid", False):
        all_ref_boxes = [it["box"] for it in items]
        for i, item in enumerate(items):
            if item["snap_mode"] != "none" or item["type"] != "icon":
                continue
            refined, ok = snap_icon_solid_box(
                img,
                item["raw_box"],
                all_ref_boxes,
                self_idx=i,
                obstacle_boxes=locked_boxes,
                pad=args.pad,
            )
            if ok:
                item["box"] = refined
                item["snap_mode"] = "icon_solid"
                all_ref_boxes[i] = refined
                locked_boxes.append(refined)

    # 附加 DGUS 左上角+宽高格式，消除闭区间 [x1, y1, x2, y2] 的 +1 换算歧义
    for item in items:
        bx1, by1, bx2, by2 = item["box"]
        item["dgus_rect"] = {
            "x": int(bx1),
            "y": int(by1),
            "w": int(bx2 - bx1 + 1),
            "h": int(by2 - by1 + 1),
        }

    return items


def main():
    args = parse_args()
    preset = PROVIDER_PRESETS[args.provider]
    model_name = args.model or os.getenv("VISION_MODEL") or preset["model"]
    base_url = args.base_url or os.getenv("VISION_BASE_URL") or preset["base_url"]
    api_key_env = preset["api_key_env"]
    disable_thinking = preset["disable_thinking"]
    os.makedirs(args.preview_dir, exist_ok=True)

    img_paths = collect_images(args.image_dir)
    if not img_paths:
        print(f"未在目录 '{args.image_dir}' 中找到图片文件（支持 png/jpg/jpeg/bmp）。")
        sys.exit(1)

    existing = load_existing_json(args.output)
    results = {}
    client = None
    reused_count = 0
    detected_count = 0

    for path in img_paths:
        filename = os.path.basename(path)
        md5 = calc_file_md5(path)
        preview_path = os.path.join(args.preview_dir, filename)
        old_entry = existing.get(filename)

        # 仅重跑本地 OpenCV 吸附（不消耗 API）；未入库图片在 --re-snap 模式下跳过，不回落外部 API
        if args.re_snap:
            if isinstance(old_entry, dict) and isinstance(old_entry.get("controls"), list):
                print(f"[重吸附-本地] {filename} (MD5={md5[:8]}) ...")
                img = imread_unicode(path)
                h, w = img.shape[:2]
                processed = refine_controls(img, old_entry["controls"], args)
                render_preview(img, processed, preview_path)
                results[filename] = {
                    "md5": md5,
                    "width": w,
                    "height": h,
                    "model": old_entry.get("model", model_name),
                    "controls": processed,
                }
                reused_count += 1
            else:
                print(f"[跳过-未识图] {filename} 尚未写入 {args.output}，--re-snap 模式跳过")
            continue

        # 增量校验：MD5 未变且非强制重跑 -> 直接复用旧数据
        if (
            not args.force
            and isinstance(old_entry, dict)
            and old_entry.get("md5") == md5
            and isinstance(old_entry.get("controls"), list)
        ):
            print(f"[跳过-未变更] {filename} (MD5={md5[:8]})，复用已有识别结果")
            results[filename] = old_entry
            reused_count += 1
            if not os.path.exists(preview_path):
                img = imread_unicode(path)
                render_preview(img, old_entry["controls"], preview_path)
            continue

        if client is None:
            api_key = os.getenv(api_key_env, "").strip()
            if not api_key:
                print(f"错误: 未检测到环境变量 {api_key_env}（当前 provider={args.provider}）。")
                sys.exit(1)
            try:
                from openai import OpenAI
            except ImportError:
                print("错误: 调用外部视觉 API 需先安装 openai 包（pip install openai）；若走本地 --re-snap 则无需安装。")
                sys.exit(1)
            client = OpenAI(api_key=api_key, base_url=base_url)

        reason = "强制重跑" if args.force else ("图片已更新" if old_entry else "新增图片")
        print(f"[识别-{reason}] {filename} (model={model_name}, MD5={md5[:8]}) ...")
        img, w, h, raw_controls = detect_single_image(
            client, model_name, path, disable_thinking=disable_thinking
        )
        processed = refine_controls(img, raw_controls, args)

        render_preview(img, processed, preview_path)
        results[filename] = {
            "md5": md5,
            "width": w,
            "height": h,
            "model": model_name,
            "controls": processed,
        }
        detected_count += 1

    # 原子写入 JSON：先在内存中完整序列化并写入临时文件，避免中途异常破坏原有 controls.json
    out_dir = os.path.dirname(os.path.abspath(args.output))
    if out_dir:
        os.makedirs(out_dir, exist_ok=True)
    payload = json.dumps(results, ensure_ascii=False, indent=2)
    tmp_output = f"{args.output}.tmp"
    with open(tmp_output, "w", encoding="utf-8") as f:
        f.write(payload)
    os.replace(tmp_output, args.output)

    print(
        f"全部完成！共 {len(img_paths)} 张图（新识别 {detected_count} 张，MD5 复用 {reused_count} 张），"
        f"已输出 {args.output} 和 {args.preview_dir}/"
    )


if __name__ == "__main__":
    main()
