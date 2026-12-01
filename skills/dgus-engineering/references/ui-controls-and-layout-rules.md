# DGUS UI 控件选型、布局规则与 `.hmi/` 工作区

## 1. 布局范围与 `.hmi/` 辅助区

- **参考图与自由设计**：有参考图/客户需求清单时严格按图落位，不凭空多加多余提示框；无参考图（如新建 Demo）时保持简洁实用。
- **`.hmi/` 辅助目录**：获准修改 DGUS 工程时，把辅助脚本、预览图、报告和备份集中放在工程根 `.hmi/`（按需建 `scripts/`、`previews/` 等子目录即可，不污染 `DWIN_SET/` 和 `TFT/`）。扫描工程根 `.hmi` 文件时用 `is_file()`，避免把 `.hmi/` 目录误当工程文件。

## 2. 按内容语义选型

| 显示内容 | 默认优选控件 | 核对要点 |
| --- | --- | --- |
| 固定标题/标签/单位 | 直接画在底图或用文本图标 | 底图已有则不建冗余动态文本控件 |
| 少量固定候选状态文案 | 文本图标组 + `IconShow` | `V_Min/V_Max` 用 `0/1/2` 业务枚举，`Icon_Min/Icon_Max` 填实际图标索引 |
| `7/8` 页码或普通数值 | `DataTextShow`（页码可双控件 + 固定 `/`） | 整数设 `N_Dot=0`、`VarType` 核对有/无符号 |
| 大字号非输入框数字 | `ArtTextShow` | 核对图组、位数、小数点与对齐 |
| 数值参数录入 | `VarInput` + `DataTextShow` | `Var_Type`/`VarType` 独立核对、`Limits_En=255 (0xFF)` |
| 动态字符串/列表名称 | `TextShow` / `TextShowII` + `TextInput` | 核对 `Encode_Mode`、字节长度与补 `0x00` 规则 |

## 3. 对齐、尺寸与自动字距硬规则

1. **一律上对齐（禁垂直居中）**：`TextShow`、`TextShowII`、`DataTextShow` 垂直对齐保持上对齐（`verticalDuiqi=0`），水平对齐 `Align` 按需设（`0` 左 / `1` 右 / `2` 中）。需要框内视觉垂直居中时直接调控件 `Y` 坐标。
2. **单行高度 = 字体画布高 `H`**：不随热区拉高；`TextShowII.FontHeight=100` 表示 **100% 缩放**，不是 `100px`。
3. **宽度估算**：
   - GBK 文本：`W0 = (X / 2) * L`（`L` 为 `Text_Length` 字节数）；
   - 数据变量数值部分：`W0 = w * (I + D + (D > 0 ? 1 : 0))`（再加负号/单位余量）。
4. **自动字距（V7.647 实测位）**：

| 控件类 | 源属性 | `14ShowFile` 对应位 |
| --- | --- | --- |
| `DataTextShow` | `Modify = 1` | `Data[16]` bit7 == 1 |
| `TextShow` | `IsAdjust = true` | `Data[28]` bit7 == 1 |
| `TextShowII` | `DisAdjust = 0` | `Data[28]` bit7 == 0 |
| `ScrTextShow` | `Encode_Mode` bit7 = 0 | `Data[26]` bit7 == 0 |

## 4. `0xE8` 控件层弹窗叠加

- **`0xE8` 只叠加目标页控件，不显示该页 JPG 底图**。
- 弹窗页须自带：压暗底层用的区域亮度调节（`0x26`）、充当弹窗底框/按钮的固定图标控件、动态文本与触控返回控件（注意 V7.647 先 `Add` 的控件在底层）。

## 5. 参考底图控件坐标像素级吸附

AI 从参考底图/成品截图反推 DGUS 控件坐标（`[x1, y1, x2, y2]`，右/下边界半开：`w = x2 - x1, h = y2 - y1`）时，先目测给粗框，再用下面两个零 OpenCV 依赖脚本（仅 Pillow + NumPy）做像素级精修，并用 `--overlay` 叠画蓝框（粗框）vs 绿/黄框（吸附后）人工复核：

| 场景 | 选用脚本 | 原理与关键参数 |
| --- | --- | --- |
| **渐变/纹理底图 + 有框控件**（输入框、按键、卡片、进度条） | `snap_edge_box.py` | 3 通道 RGB Sobel 梯度四边独立投影，带圆角避让（`--inset-ratio 0.15`）与连续边簇邻键防串吸；加 `--text-height H` 可同步输出上对齐（`verticalDuiqi=0`）视觉居中 `dgus_text_rect`。若某边无明显框线则自动保持原值 |
| **纯色/近纯色底图 + 无框图标/箭头/文字** | `snap_solid_box.py` | 采样粗框外围环估算局部背景色，对与粗框相交的前景连通域求紧致包围盒；底图不均匀时（`bg_spread > --max-bg-spread`）自动放弃吸附并保留原框，可显式指定 `--bg R,G,B` |

- **批量输入 JSON 格式**（`--boxes-json`）：
  ```json
  {"boxes": [{"id": "btn_ok", "box": [120, 310, 260, 370]}]}
  ```
- **单框调试**：用 `--box x1,y1,x2,y2 --out result.json --overlay preview.png`。
- **注意**：吸附框只给几何边界，DGUS 文本控件最终高度仍按 `H = 字体画布高` 落位（用 `--text-height H` 自动算 `Y`），不要把 `TextShow`/`DataTextShow` 高度直接拉成整个按钮框高。
