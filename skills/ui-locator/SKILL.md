---
name: ui-locator
description: >-
  Detect, locate, and pixel-accurately snap UI controls from screen mockup images
  (buttons, sliders, data displays, icons, text labels) with MD5 incremental diffing
  and local OpenCV three-mode refinement (box_edge, icon_solid, text_tight),
  outputting frozen controls.json (with dgus_rect) and preview overlays.
---

# 串口屏 UI 控件像素级识图与 OpenCV 精修流程

本技能用于第一阶段“**GPT-6.1 Terra 子代理并发粗定位 → 本地 OpenCV 三路像素精修 → `preview/` 人工验收 → 冻结 `controls.json`**”。
理论原理与串口屏避坑细则见 [THEORY_AND_PIPELINE.md](./references/THEORY_AND_PIPELINE.md)，数据规范见 [DEV_SPEC.md](./references/DEV_SPEC.md)。

> 脚本目录：`<U> = %USERPROFILE%\.codex\skills\ui-locator\scripts`
> DGUS 工程推荐把结果写到 `.hmi/ui_locator/`（不污染 `DWIN_SET/` 和 `TFT/`）；独立测试目录可直接写到目标目录下 `controls.json` 与 `preview/`。

## 标准执行步骤

### 1. 扫描增量待识别图片（MD5 差量）
```powershell
python -B <U>\subagent_bridge.py --diff --image-dir <图片目录> --output <controls.json路径>
```
- 输出 `NO_CHANGES` 时直接复用现有 `controls.json`。需要用 Terra 重新识别已缓存的图片时，加 `--force`。

### 2. 用 GPT-6.1 Terra 子代理并发识图
对 `--diff` 列出的图片，使用 `spawn_agent` 启动子代理，显式设置 `model: "gpt-6.1-terra"` 和 `fork_turns: "none"`。有多批图片时，按可用槽位并发派发互不重叠的批次，每批建议 4～6 张。只有一批时交给一个 Terra 子代理。子代理可接续处理后续批次。

给每个子代理提供原图路径、原始文件名及下列识别和输出规则。每个子代理逐张查看底图，并将本批结果写入独立临时 JSON，使用 `0~1000` 归一化整数坐标 `[x1, y1, x2, y2]`。某批失败时优先重试该批。指定模型在当前环境不可用时，报告阻塞及待识别图片。
- **复合控件必须拆分**：图标/图形按钮配外部独立文字标签时，拆为 `icon`/`button` + `text_label` 两个控件；仅文字位于实体框/实心色块内部时合为一个控件。
- **空占位动态数值区**：无预绘数字的留白槽位标为 `data_display` 且 `"txt": ""`（OpenCV 会保护其留白不被误吸到旁边图标/`°C`/`%` 上）。
- **每图输出格式**：
```json
{"<filename>": {"controls": [{"id": "英文蛇形名", "t": "button|icon|text_label|data_display|slider", "txt": "原始文字无则空", "b": [x1, y1, x2, y2]}]}}
```

### 3. 合并写入并运行本地 OpenCV 三路像素精修（0 外部 API 依赖）
主代理确认每张待识别图片恰有一份结果后，将各批 JSON 汇总为临时文件 `_subagent_raw.json`，统一运行本地精修。新识别记录默认写入 `codex-terra`，用户指定模型标记时用其指定值替换 `--model` 参数。
```powershell
python -B <U>\subagent_bridge.py --merge _subagent_raw.json --image-dir <图片目录> --output <controls.json路径> --preview-dir <preview目录> --model codex-terra --cleanup
```
脚本自动完成：
1. `0~1000` 归一化坐标转原图像素坐标 + 字段规范化 + 与旧记录按 MD5 原子合并；
2. 自动运行 `batch_detect_snap.py --re-snap` 执行三路像素精修：
   - **`box_edge`**：三通道 RGB Sobel + 最长连续边段占比 + 闭合边框门控（矩形按钮/输入框/卡片/跨弹窗边角按钮）；
   - **`icon_solid`**：85 分位均匀背景校验 + 障碍物掩膜 + 前景连通域外包络（异形图标、锁、电源环、圆形按键）；
   - **`text_tight`**：邻居防撞窗 + 峰值自适应欧氏色差 / Top-Hat 双背景提字 + 防把按钮缩成内部文字保护；
3. 输出 `controls.json`（含可直接用于 DGUS 的 `dgus_rect: {"x", "y", "w", "h"}`）与 `preview/` 验收图（细黄框 = AI 原始框，粗红框 = OpenCV 精修最终框），并清理 `_subagent_raw.json`。

### 4. 本地 0 消耗调参重精修
```powershell
python -B <U>\batch_detect_snap.py --re-snap --image-dir <图片目录> --output <controls.json路径> --preview-dir <preview目录> [--text-margin 2] [--min-coverage 0.6] [--no-text-snap] [--no-icon-solid]
```
