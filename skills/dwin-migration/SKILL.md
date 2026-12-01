---
name: dwin-migration
description: >-
  Port DWIN T5L/T5L51 Keil C51 firmware to T5F0/T5F ASICs (including PAGESEL/D_PAGESEL,
  384B extended SFRs, FMU, MUX_SEL1, UART4/5 pin conflict, FSK, QSPI DMA, and 17-source
  interrupts), or migrate Dachai VisualTFT serial HMI projects to DWIN DGUS/T5L while
  preserving the original host protocol. Use t5l-firmware for standard T5L firmware and
  dgus-engineering for standalone DGUS UI/resources.
---

# 迪文芯片适配（T5L→T5F0）与兼容迁移（大彩→DGUS）

先确认当前属于哪条分支，再直接按分支红线执行：

| 迁移方向 | 必读参考 | 核心硬红线 |
| --- | --- | --- |
| **T5L/T5L51 → T5F0/T5F 芯片移植** | [T5F0 硬件与移植指南](./references/t5f0-hardware-and-migration.md) | ① `cfg_UART` 软件索引 ≠ 物理串口号；② **UART3 与 UART5 共用 `P0.6/P0.7`，严禁同时使能**；③ 核对扩展 SFR（`PAGESEL`/`D_PAGESEL`/FMU/`MUX_SEL1`/17 源中断）；④ 产物名必须为 **`T5F0_51.bin`**（不沿用 `T5L51.bin`）；⑤ 改动后走 Keil 原生编译验证 |
| **大彩 VisualTFT → DGUS/T5L 换屏** | [大彩兼容迁移指南](./references/dachai-to-dgus-migration.md) | ① 保持原主板线协议、主动画面通知、`B1 10` 分派与触控时序；② **不把本地设置回显成向主板发设置**，不把主板控键盘改成本地录入；③ 大彩 `.tft` 是 **XML**，DGUS `.tft` 是 **NRBF**，不可混用，也不执行原工程脚本读数据 |

- 涉及 DGUS 页面/资源修改时，直接复用 `dgus-engineering` 的离线脚本与 `DwinTerminal.dll` 模板；涉及 C51 编译时复用 `t5l-firmware` 的 Keil 无头编译流程。
