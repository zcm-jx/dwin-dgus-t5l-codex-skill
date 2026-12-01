# T5F0 ASIC 硬件规格与 T5L→T5F0 移植指南

资料来源：《T5F0 ASIC 应用开发指南 Ver1.0》（`T5F0 ASIC应用开发指南.pdf`）及已验证 T5F 移植工程实践。

## 1. T5F0 与 T5L 核心硬件/SFR 差异速查

| 对比维度 | T5L | T5F0 |
| --- | --- | --- |
| **OS 主频与 1T** | 11.0592MHz×56/3 = `206.4384 MHz`（高分 `383.3856 MHz`） | 低功耗 `74.6496 MHz`（13.396ns） / 高性能 `298.5984 MHz`（3.349ns） |
| **GUI 显存与接口** | 16MB~64MB NOR / +NAND；DGUS II | 内置显存 18bit（DGUS 到 `480×480`，TA 到 `800×600`）；QSPI 接单颗 128Mb NOR 或 1Gb NAND |
| **OS 代码/XRAM** | 64KB Code RAM + 32KB XRAM(`0x8000-0xFFFF`) | **128KB RAM 分 4 个 32KB 页**：页0固定代码(`0x0000-0x7FFF`)，1~3 页经 `PAGESEL(0x94)`(Code) / `D_PAGESEL(0x95)`(Data, 最多 96KB XRAM，单页推荐 `0x03`) 映射到 `0x8000-0xFFFF` |
| **DGUS 变量空间** | 256KB（`0x00:0000-0x00:FFFF`） | **128KB**（`0x00:0000-0x00:7FFF`） |
| **扩展 SFR** | 64B（`EXADR 0xFE`, `EXDATA 0xFF`） | **384B（`0x000-0x17F`）**：使用 `EXADR_H(0xF5)` + `EXADR_L(0xFE)` + `EXDATA(0xFF)`（主程序访问须关中断防与 ISR 冲突） |
| **硬件数学加速** | 整数 MDU（MAC/DIV） | 整数 MDU + **硬件浮点单元 FMU**（`FMU_CN` 位于扩展 SFR `0x07F`，支持单/双精度、整数互转、加减乘除/MAC） |
| **IO 与驱动** | 28 个 IO（P0/P1/P2 + P3.0~3）；`PORTDRV` 4~32mA | 24 个 IO（**P0/P1/P3**，无 P2）；`PORTDRV(0xF9)` 低 3bit 支持 **4~100mA**；仍需 `P0MDOUT`/`P1MDOUT`/`P3MDOUT` |
| **新增外设复用** | `MUX_SEL(0xC9)` 控制 CAN/UART2/UART3/WDT | `MUX_SEL(0xC9)` 控 CAN(`.7`)、UART2(`.6`)、**FSK(`.4`→P3.6/3.7)**、WDT；新增 **`MUX_SEL1(0xE9)`** 控 **UART5(`.5`→P0.6/0.7)**、**UART4(`.4`→P0.0/0.1)**、**PWM3..0(`.3..0`→P3.5..P3.2)** |
| **UART4/5 寄存器** | `BODE2_DIV_L` = **`0xD7`**；波特率 = `FOSC/(8*baud)` | `BODE2_DIV_L` = **`0xE7`**（注意地址变了！）；文档给出 `37324800 / baud`（115200=`0x0144`） |
| **UART3 vs UART5** | 各自独立引脚 | **T5F 模板下 UART3 与 UART5 共占 `P0.6/P0.7`，严禁同时使能** |
| **CAN 数据区** | 位于 DGUS 空间 `0xFF:0060-0xFF:006B` | 移入**扩展 SFR `0x057-0x070`**（需通过 `EXADR_H/L/EXDATA` 访问） |
| **WDT 溢出设定** | 固定约 1s（11.0592MHz 晶振） | 扩展 SFR `0x030(4B)` 可配 `WDT_Time_Set = 秒数 * CPU主频`（修改前须先关 WDT） |
| **AD / PWM / FSK / QSPI** | AD 经 DGUS `0x32`；PWM 经 `0x86/0x88` | 12bit 16KSPS AD 在扩展 SFR `0x018`（中断 `0x00AB`, `IEN2.5`, 清 `MUX_SEL1.7`）；4 路硬件 PWM(`0x034..0x047`, `PWM0..3_CN`)；硬件 FSK(`FSK_CN 0xEA`, 扩展 SFR `0x048..`, TX/RX Buf `0x080`/`0x100`)；QSPI DMA(`SYSREG 0xF6`, 扩展 SFR `0x028..0x02F`) |
| **中断数量** | 12 个中断 | **17 个中断**（分 6 组 G0~G5，新增 FSK `0x0043`、PWM0~3 `0x008B..0x00A3`、AD `0x00AB`；注意 T5F0 手册中断表不含 UART3） |
| **HME05 JTAG 引脚** | `OS/GUI(PIN#32)=0, JTAGS(PIN#34)=1` | **`OS/GUI(PIN#21)=1, JTAGS(PIN#25)=0`**；同样要求 `0x00F8 = 0xFFFF` + `"DWINT5"`（SD 烧录自动写 `0x0000` 禁 JTAG） |

## 2. 工程级移植步骤与检查清单

1. **备份后成组替换底层驱动**：按匹配目标芯片的模板成组替换 `driver/t5los8051.h`（核对 `BODE2_DIV_L`、`EXADR_H`、`MUX_SEL1` 等 SFR 定义）、`sys.c/h`、`timer.c/h`、`debug.c/h`、`STARTUP_M5.A51`，再适配 `uart.c/h` 与 `source/config.h`。
2. **核对启动代码（`STARTUP_M5.A51`）**：确认 `PAGESEL=1`、`D_PAGESEL=2`（或按需 `1..3`）、`CKCON=0`、`DPC=0`、`T2CON=0x70`、`MUX_SEL=0`、`RAMMODE=0`、`PORTDRV=1`、`0xF8` 写 `DWINT5`；**静态无 Bank 工程可移除中断中保存/恢复 `PAGESEL/D_PAGESEL`，但 Bank 工程不可删**。
3. **核对串口软件索引与引脚冲突**：
   - 模板中的 `cfg_UART` 软件索引（例如部分 T5F 模板 `UART2=3, UART3=2, UART4=1, UART5=0`）与硬件串口号不同，必须按实际驱动核对。
   - 检查 `UART2` 是否设置 `ADCON=0x80` 使用 `SREL0`（非 T1），以及 `SMOD` 与分频公式是否匹配当前主频。
   - 检查 `UART4/5` 的 `MUX_SEL1`、`PxMDOUT` 与 `debug` 串口号，确认 `P0.6/P0.7` 无冲突，且 RS485 方向脚随收发状态切换并稳定。
4. **上层模块与构建产物**：保持 `read_dgus_vp` / `write_dgus_vp` / `u8..u32` 等调用契约可保留上层业务，但须实际 Keil 编译并检查 uvproj Device、`AfterMake` 脚本与输出文件名——**T5F0 固件输出通常为 `T5F0_51.bin`**（若使用 Bank 仍生成 `0_bank51.lib`）。
