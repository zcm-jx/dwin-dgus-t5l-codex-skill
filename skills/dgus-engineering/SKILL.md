---
name: dgus-engineering
description: >-
  Create, edit, or analyze DWIN DGUS II (up to V7.1) HMI/TFT projects, display and
  touch controls, VP/SP addresses, 13/14 BIN/JSON files, T5LCFG/T5.CRC/CTPCFG configs,
  DGUS_3 ICL icon/image packs, JPEG compression, and GBK/ASCII/Unicode bitmap or 4-bit
  grayscale fonts, including batch resource renumbering. Use t5l-firmware for Keil C51
  firmware and dwin-migration for T5F0 porting or Dachai VisualTFT compatibility.
---

# DGUS II 工程、协议与资源

> **开工第一原则：用现成 CLI 1 条命令查清工程现状，不盲翻 `Chinese.ini`，不手拼 NRBF 或 `13/14`。**
> 生成 `13/14` 一律走 `build_13_14.py`（无界面调用本机原厂 `DwinTerminal.dll`）；未上实机验证时如实说明。

## 1. 现成离线工具速查（`<S> = %USERPROFILE%\.codex\skills\dgus-engineering\scripts`）

| 我要做什么 | 直接执行这条命令 |
| --- | --- |
| **全工程交叉体检（推荐 Step 0 / 交付前必跑！）** | `python -B <S>\audit_dgus_project.py <工程目录> [--dwin-set <发布DWIN_SET>]` |
| **单查 `DWIN_SET` 槽位、`T5LCFG 0x08`、字库格式与 `22_Config`** | `python -B <S>\inspect_dwin_set.py <工程目录或DWIN_SET>` |
| **一键汇总全工程已用 VP/SP/字库号/ICL号** | `powershell.exe -NoProfile -ExecutionPolicy Bypass -File <S>\inspect_tft.ps1 <工程目录> -Summary` |
| **查看指定页或单页 `.tft` 控件明细** | `powershell.exe -NoProfile -ExecutionPolicy Bypass -File <S>\inspect_tft.ps1 <工程目录或tft> [-Pages "1,5-11,30"]` |
| **生成字库（4bit 灰度 ASCII / 1bit GB2312 / GBK / Unicode）** | `python -B <S>\build_dgus_font.py --mode {gray4-ascii\|gb2312-1bit\|gbk-1bit\|unicode-1bit} --out <输出.bin> --width 24 --height 24 --preview <preview.png>` |
| **打包 / 解包 / 校验 `DGUS_3` ICL** | `python -B <S>\icl_tool.py {pack\|unpack\|check} ...`（`pack <图目录> <输出.icl> [--manifest m.json]`） |
| **批量改 ICL 库号并同步所有 TFT（原子+可回滚）** | `python -B <S>\dgus_icl_rename.py {scan\|preview\|apply\|restore} <工程目录> [33=45 或 manifest.json]` |
| **批量改字库编号并同步所有 TFT（原子+可回滚）** | `python -B <S>\dgus_font_rename.py {scan\|preview\|apply\|restore} <工程目录> [24=28 或 manifest.json]` |
| **只读校验 V7.647 `f13Type` / `KeyCodeReturn` 双模式** | `python -B <S>\check_tft_editor_types.py <DWprj.hmi或tft> --profile v7647` |
| **由 `.tft` 无界面生成原厂 `13/14`（自动匹配版本）** | `python -B <S>\build_13_14.py <工程目录或DWprj.hmi或TFT目录> [--only 13\|14] [--verify] [--with-22-config]` |
| **只读排查既有 `13/14` BIN** | `python -B <S>\dgus_13_14_json.py parse {13\|14} <输入.bin> <输出.json>` |
| **整屏多控件并发识图 + OpenCV 三路像素精修** | 启用 `ui-locator` 技能（`subagent_bridge.py --diff/--merge` + `batch_detect_snap.py --re-snap`，输出 `.hmi/ui_locator/controls.json` 与 `preview/`） |
| **单框：渐变/纹理底图有框控件像素级边缘吸附** | `python -B <S>\snap_edge_box.py <底图> --boxes-json <粗框.json> [--text-height H] [--overlay out.png]` |
| **单框：纯色/近纯色底图无框图标色差包围盒吸附** | `python -B <S>\snap_solid_box.py <底图> --boxes-json <粗框.json> [--overlay out.png]` |
| **新建/修改 `.tft` 控件** | 用 C# + `DwinTerminal.dll`（见 [dwin-dll-tft-recipes.md](./references/dwin-dll-tft-recipes.md)），**严禁手撸 NRBF** |

> **执行纪律**：① 多行 Python（>3 行或含引号/反斜杠）一律 `write_file` 写 `.py` 再 `python -B` 运行，禁止在 PowerShell 硬塞多行 `python -c`。② 本地工具路径默认 `D:\DGUS_V7647\DwinTerminal.dll`（亦可通过环境变量 `DGUS_TOOL_DIR` 或 `--dgus-dir` / `-DllPath` 指定任意 DGUS 安装目录）。③ 任何超过 **150 行**的构建脚本、手册或长报告，拆成短脚本或分段 `write_file(Append=true)`（每段 ≤120 行）写入防 60s 断流；主对话**禁止批量读入超过 10 张大图/拼图**（需批量看图时用脚本统计或派子代理返回摘要）。④ 辅助脚本、预览图与备份放工程根 `.hmi/`，不污染 `DWIN_SET/` 和 `TFT/`。

## 2. 真机硬件硬红线与高频枚举

- **SPI Flash 256KB 槽位与背景库防撞**：
  - 外部 SPI Flash 每个 ID 占 `256KB`（`3MB` 的 `0_DWIN_ASC.HZK` 占 `0..11` 槽）；**`*.LIB` 存在片内 512KB NOR 用户库，不与外部字库/ICL 撞槽**。
  - **`T5LCFG` 字节 `0x08` 指定的 ID（常见 `32`/`23`/`16`）是背景图库 `*.icl`**，图标/精灵库必须另选空闲槽位，否则页面背景错载且全局拖影。
  - ASCII 字库下载号及 `DataTextShow.Lib_Id` / `VarInput.Lib_Id` / `TextShow.Font0_Id` 优先安排在 **0～63 号**（≥64 号在目标屏 `DataTextShow` 可能空白/乱码）。
- **文本编码 `Encode_Mode` 与乱码秒查（V7.647 已核实）**：
  - `0x00`=8bit（走 `Font1_Id`/`Font_ID`）、`0x01`=GB2312、`0x02`=GBK、`0x03`=BIG5、`0x04`=SJIS（ASCII 走 `Font0_Id`，非 ASCII 走 `Font1_Id`）、`0x05`=UNICODE（UCS-2 大端，全字符走 `Font1_Id`/`Font_ID`）。
  - **数字英文正常、汉字变斜条纹乱码**：核对 1-bit 字库文件大小——`÷8836` 是 **GB2312**（必须 `0x01`），`÷23940` 是 **GBK**（必须 `0x02`），别信 `GBK2312` 这类文件名！
- **控件与字库强约束**：
  - **4bit `type01` 灰度字库仅供 `TextShowII`（`f13Type=122`）**；ASCII/数据变量能用兼容灰度优先用灰度。
  - 文本/数值显示**一律上对齐（`verticalDuiqi=0`）**；`Align`：`0` 左 / `1` 右 / `2` 中；正向自动字距全开（`DataTextShow.Modify=1`、`TextShow.IsAdjust=true`、`TextShowII.DisAdjust=0`、`ScrTextShow` bit7=0）。
  - `KeyCodeReturn`：`f13Type=6 + BaseTouch=true`（基础触控） vs `f13Type=7 + BaseTouch=false`（按键返回）。
  - `DataTextShow.VarType=5` 是 `u16`（`6` 是 `u32`），`VarInput.Var_Type=5` 是 **浮点数**；整数两端显式 `N_Dot=0`；**数值上下限启用码 `Limits_En = 255 (0xFF)`**（`1` 错误）。
  - `IconShow` 固件写 VP 必须在 `[V_Min..V_Max]` 范围内；写 `TextShow`/`TextShowII` VP 时**剩余字节全补 `0x00` 整段写回**。
  - AI 作图直接用电脑 TTF/OTF/TTC 字体，按钮文字按可见笔画包围盒在按钮内容区内上下左右居中；新项目无开机动画预留全黑 `000.jpg` 作 page0；**写入 ICL 的 SOS 扫描头默认补 `0x00`（对齐原厂 DGUS Tool），避免重打包改变复用图标格式**。

## 3. 深度参考路由（按需加载）

| 专项内容 | 参考文档 |
| --- | --- |
| `DwinTerminal.dll` C# 读写 `.tft` 模板、`f13Type` 与控件字段 | [DwinTerminal.dll `.tft` 模板](./references/dwin-dll-tft-recipes.md) |
| V7.1 控件功能码表、UART2/ED4 协议、系统变量 `0x0000-0x0FFF`、`T5LCFG` | [DGUS II V7.1 系统参考](./references/dgus2-v71-system-reference.md) |
| `DGUS_3` ICL 二进制格式、CRC-16、JPEG 清理与 AI 作图衔接 | [ICL 格式与图片资源](./references/icl-format-and-assets.md) |
| 控件选型、宽高计算、自动字距、像素级吸附与 `0xE8` 弹窗 | [UI 选型与布局规则](./references/ui-controls-and-layout-rules.md) |
| `VarType/Var_Type` 对照、SP 三坐标偏移与 `13/14` 边界 | [控件契约、SP 与 13/14](./references/controls-contracts-sp-and-13-14.md) |
| 1bit/4bit 字库格式、GB2312/GBK 排查与静态预览 | [字库规范与静态预览](./references/fonts-and-preview-rules.md) |

