# 串口屏 UI 自动化工作流（第一阶段：控件识别与验收）

本阶段仅负责 **UI 底图控件批量识别 → OpenCV 双模态像素级精修 → 预览画框验收 → 冻结 `controls.json`**。
待人工确认坐标无误并冻结 `controls.json` 后，第二阶段再基于该文件生成串口屏工程配置、VP 变量地址表及单片机 C 代码。

在 Codex 中使用 `$ui-locator` 时，按 [技能主流程](../SKILL.md) 调度 GPT-6.1 Terra 子代理。下面的百炼、DeepSeek 参数用于独立调用 `batch_detect_snap.py` 的外部 API 模式。

## 1. 目录结构

```text
.
├── images/                 # 串口屏 UI 底图输入目录（支持 png/jpg/jpeg/bmp）
├── preview/                # 验收预览图输出目录（自动生成）
├── batch_detect_snap.py    # 第一阶段批量识别、双模态精修与增量更新脚本
├── controls.json           # 汇总后的结构化控件坐标文件（供第二阶段消费）
└── DEV_SPEC.md             # 本文档
```

## 2. 核心技术流水线

1. **独立 API 模式的粗定位与复合控件拆分（默认阿里云百炼 `qwen4-max`）**：
   - 通过 OpenAI 兼容协议接入阿里云百炼 Workspace（`--provider bailian`，默认模型 `qwen4-max`，备选高性价比 `qwen3.5-flash` / `qwen3-vl-plus`），也支持 `--provider deepseek` 切换回 DeepSeek。
   - 统一采用 **`0~1000` 归一化坐标输出**再按原图分辨率换算回像素坐标，默认关闭思考模式（`enable_thinking: False`）+ `temperature: 0`，兼顾极速与高稳定性。
   - **强制拆分规则**：图形按钮/图标配外部独立文字标签（如图标 + 下方/右侧文字）会拆分为两个独立控件（`icon`/`button` + `text_label`）；仅文字嵌在实体边框/色块内部时合并为一个控件。

2. **OpenCV 两阶段双模态像素精修**：
   - **Pass 1 — 实体闭合边框吸附（`snap_mode: "box_edge"`）**：
     - 计算 BGR 三通道最大 Sobel 梯度（兼容彩色等亮度色块）。
     - 结合平均梯度（`min_strength=25`）、单像素覆盖率（`min_coverage=0.6`）、最长连续边段占比（`min_run_ratio=0.45`）及**闭合边框门控**（横纵方向共同构成闭合框，矮控件与方块图标要求四边全中），杜绝无边框纯文字被基线/分割线单边切坏。
   - **Pass 2 — 无边框纯文字紧致精修（`snap_mode: "text_tight"`）**：
     - 针对 `text_label` 及未通过闭合边框门控的无边框纯文字链接/数值区，按从上到下顺序精修。
     - 自动带入同行列邻居防撞边界、已锁定实体边框障碍掩膜和同列纵向系统漂移先验；纯色/干净背景用欧氏色差精确提字，复杂纹理背景启用带膨胀防呆保护的 Top-Hat / Black-Hat 提字。
     - 水平闭运算聚类（垂直核 = 1，不粘连上下行）+ 像素级外包络紧缩 + 呼吸边距（`--text-margin`，默认 `2px`）。

3. **增量更新与原子写入**：
   - 对 `images/` 下每张底图计算 MD5；后续美工返工替换单张图片时，仅重新识别 MD5 变化的图片，未变动图片直接复用旧结果。
   - `controls.json` 采用内存序列化 + 临时文件原子替换写入，防止异常中断损坏已有数据。

## 3. `controls.json` 数据规范

顶层以 `images/` 中的图片文件名为 Key，结构如下：

```json
{
  "page_main.png": {
    "md5": "d41d8cd98f00b204e9800998ecf8427e",
    "width": 800,
    "height": 480,
    "model": "qwen4-max",
    "controls": [
      {
        "id": 1,
        "logical_id": "btn_start",
        "type": "button",
        "text": "启动",
        "meaning": "启动设备运行",
        "raw_box": [100, 200, 220, 260],
        "box": [102, 198, 218, 258],
        "snap_mode": "box_edge"
      }
    ]
  }
}
```

### 字段说明
- `logical_id`：语义化英文蛇形逻辑名（单图内唯一），与像素坐标解耦，后续 UI 微调只需更新 `box` 而不改动单片机代码。
- `type`：严格限定 5 类：`button`、`slider`、`data_display`、`icon`、`text_label`。
- `raw_box`：视觉模型返回的原始像素坐标 `[x1, y1, x2, y2]`。
- `box`：OpenCV 双模态精修后的最终像素坐标。
- `snap_mode`：精修模式标记：`box_edge`（闭合边框吸附）、`text_tight`（无边框文字紧致精修）或 `none`（保留原框）。

## 4. 预览图验收规范（`preview/`）

- **细黄框（1px）**：视觉模型原始框（`raw_box`）。
- **粗红框（2px）**：OpenCV 精修后的最终框（`box`）。未触发精修时红框与黄框重合。
- **左上角 `#id`**：对应 `controls.json` 中的控件 `id`，便于对照核验。

## 5. 环境配置与脚本用法

### 安装依赖
```bash
pip install opencv-python numpy openai
```

### 环境变量
- **默认阿里云百炼**（`--provider bailian`）：读取 `DASHSCOPE_API_KEY`（已写入本机用户环境变量）。
- **备用 DeepSeek**（`--provider deepseek`）：读取 `DEEPSEEK_API_KEY`。
- 可选覆盖：`VISION_PROVIDER`、`VISION_MODEL`、`VISION_BASE_URL`。

### 常用命令
```bash
# 1. 默认增量运行（阿里云百炼 qwen4-max，仅识别新增或 MD5 变更的底图）
python batch_detect_snap.py

# 2. 切换高性价比模型或切换服务商
python batch_detect_snap.py --model qwen3.5-flash --force
python batch_detect_snap.py --provider deepseek --force

# 3. 本地零 API 消耗调参（复用已有 raw_box，仅重跑 OpenCV 精修与预览）
python batch_detect_snap.py --re-snap

# 4. 忽略 MD5 缓存，强制全量重新识别
python batch_detect_snap.py --force

# 5. 常用 OpenCV 调参示例
python batch_detect_snap.py --re-snap --min-coverage 0.7 --text-margin 3
python batch_detect_snap.py --re-snap --no-text-snap
```
