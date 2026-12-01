# DWIN DGUS II & T5L Agent Skills

面向 **迪文（DWIN）DGUS II 串口屏工程** 与 **T5L / T5L51 / T5F 固件开发** 的开源 Agent Skills 与离线 CLI 工具集（适配 Codex / Antigravity 等支持 `SKILL.md` 规范的 AI 编程助手）。

> 本仓库**仅包含纯文档与 Python/PowerShell/C# 脚本文本**，不包含任何本地 AI 模型权重、不包含第三方闭源二进制文件（如迪文原厂 `DwinTerminal.dll` / `DWINDLL.dll`）。

## 包含的 4 个 Skills

| Skill | 适用场景 | 核心脚本与能力 |
| --- | --- | --- |
| [`skills/dgus-engineering`](./skills/dgus-engineering/SKILL.md) | DGUS II HMI/TFT 工程开发、资源打包与校验 | 全工程体检 `audit_dgus_project.py`、`DWIN_SET` 槽位/字库检查 `inspect_dwin_set.py`、`.tft` 控件汇总 `inspect_tft.ps1`、1bit/4bit 字库生成 `build_dgus_font.py`、`DGUS_3` ICL 打包/解包/校验 `icl_tool.py`（默认 SOS 补 `0x00` 对齐原厂）、批量改 ICL/字库号并同步所有 TFT（原子可回滚）、WAE 语音库解析 `wae_tool.py`、**无界面调用原厂 `DwinTerminal.dll` 生成 `13/14` 号文件** `build_13_14.py` |
| [`skills/t5l-firmware`](./skills/t5l-firmware/SKILL.md) | DWIN T5L / T5L51 / T5F Keil C51 固件开发与排障 | SFR/MDU/UART/CAN/中断/Code Banking 规范、NorFlash/OTA 避坑、`TextShow`/`TextShowII` 零填充规范、`vp.h` 结构体字偏移计算与核对 `vp_offsets.py` |
| [`skills/dwin-migration`](./skills/dwin-migration/SKILL.md) | 跨芯片与跨品牌串口屏迁移 | T5L 移植至 T5F0（`PAGESEL`/扩展 SFR/FMU/MUX/UART4-5 冲突/QSPI DMA/17 源中断）及大彩 VisualTFT 迁移至迪文 DGUS/T5L |
| [`skills/ui-locator`](./skills/ui-locator/SKILL.md) | 串口屏 UI 效果图控件坐标提取 | MD5 增量差量扫描 `subagent_bridge.py` + AI 视觉粗定位 + 本地 OpenCV 三路像素级边缘吸附 `batch_detect_snap.py`（`box_edge` / `icon_solid` / `text_tight`），输出 `controls.json` 与 `preview/` 验收图 |

## 环境依赖

- **Python 3.10+**，常用第三方库：
  ```powershell
  pip install pillow numpy opencv-python
  ```
- **Windows + 迪文官方 DGUS 工具**（仅在读写 `.tft` 或运行 `build_13_14.py` 生成 `13/14` 号文件时需要）：
  - 本仓库不附带迪文原厂 DLL，请从迪文官网自行安装 DGUS 工具（如 `D:\DGUS_V7647`、`D:\DGUS_V7648` 等）；
  - `build_13_14.py` 会按 `DWprj.hmi` 中的 `ProVersion` 自动匹配本机 `D:\DGUS_V7xxx`（或通过环境变量 `DGUS_TOOL_DIR` / 参数 `--dgus-dir` 指定，换新版 DGUS 无需改脚本）。

## 快速安装（Windows PowerShell）

```powershell
git clone https://github.com/zcm-jx/dwin-dgus-t5l-codex-skill.git
cd dwin-dgus-t5l-codex-skill

# 默认安装到 Codex 技能目录（%USERPROFILE%\.codex\skills）并自动替换脚本路径
powershell -ExecutionPolicy Bypass -File .\install.ps1

# 如需安装到 Antigravity（%USERPROFILE%\.gemini\config\skills）或同时安装到两者
powershell -ExecutionPolicy Bypass -File .\install.ps1 -Target antigravity
powershell -ExecutionPolicy Bypass -File .\install.ps1 -Target both
```

也可以手动将 `skills/` 下的 4 个文件夹复制到 `%USERPROFILE%\.codex\skills\`。

## 常用 CLI 速览

```powershell
# 1. 全工程交叉体检
python -B %USERPROFILE%\.codex\skills\dgus-engineering\scripts\audit_dgus_project.py <工程目录>

# 2. 由 .tft 无界面生成原厂 13TouchFile.bin & 14ShowFile.bin（默认不动 22_Config.bin）
python -B %USERPROFILE%\.codex\skills\dgus-engineering\scripts\build_13_14.py <工程目录>
python -B %USERPROFILE%\.codex\skills\dgus-engineering\scripts\build_13_14.py <工程目录> --verify

# 3. 打包 / 校验 DGUS_3 ICL 图库
python -B %USERPROFILE%\.codex\skills\dgus-engineering\scripts\icl_tool.py pack <图片目录> <输出.icl>
python -B %USERPROFILE%\.codex\skills\dgus-engineering\scripts\icl_tool.py check <输入.icl>

# 4. 生成 4bit 灰度 ASCII / 1bit GB2312 / GBK / Unicode 字库
python -B %USERPROFILE%\.codex\skills\dgus-engineering\scripts\build_dgus_font.py --mode gray4-ascii --out 32.bin --width 24 --height 24
```

## 开源协议与免责声明

- 本仓库脚本与文档采用 [MIT License](./LICENSE) 开源。
- **DWIN / DGUS / T5L** 为北京迪文科技有限公司商标，本项目为独立开发者社区工具，与迪文官方无隶属关系；使用前请备份工程并在实机充分验证。
