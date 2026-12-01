# T5L ASIC 硬件与 OS CPU 编程参考

资料来源：《迪文 T5L ASIC 应用开发指南 Ver1.0》（`T5L_ASIC.pdf`）及《基于 T5L ASIC 的 DGUS II 屏应用指南 Ver7.1》（`T5L_DGUS2应用指南_V71.pdf`）。

## 1. 双核与时钟

- **双核结构**：GUI 核运行 DGUS II 系统，OS 核运行用户 8051 代码（1T 单指令周期）或 DWIN OS 平台。
- **主频公式**：`CPU 主频 = 晶体频率 * 56 / 3`。
  - 常规分辨率（11.0592MHz 晶振）：`206.4384 MHz`（1T ≈ 4.844 ns）。
  - 1920×1080 / 1600×900 版本：运行频率 `383.3856 MHz`。

## 2. 上电初始化必配 SFR

| SFR | 地址 | 推荐/默认初值 | 说明 |
| --- | --- | --- | --- |
| `CKCON` | `0x8E` | `0x00` | CPU 运行在 1T 模式 |
| `T2CON` | `0xC8` | `0x70` | 扩展中断系统 + T2 16-bit Autoload |
| `DPC` | `0x93` | `0x00` | MOVX 后 DPTR 变化模式；**C51 开发必须为 `0x00`**（`0x01` 自增、`0x03` 自减仅汇编局部使用） |
| `PAGESEL` | `0x94` | `0x01` | 64KB 代码空间页选择 |
| `D_PAGESEL` | `0x95` | `0x02` | 32KB MOVX 访问的 RAM 空间，映射 `0x8000-0xFFFF` |
| `MUX_SEL` | `0xC9` | 按应用（如 `0x60`） | `.7` CAN→P0.2/P0.3；`.6` UART2→P0.4/P0.5；`.5` UART3→P0.6/P0.7；`.1` WDT 开关；`.0` WDT 喂狗（写 1 清零，溢出 1s） |
| `PORTDRV` | `0xF9` | `0x01` | IO 驱动能力：`0=4mA, 1=8mA(推荐), 2=16mA, 3=32mA` |
| `RAMMODE` | `0xF8` | `0x00` | DGUS 变量存储器接口控制（可位寻址） |

## 3. 七种存储器与地址映射

| 存储器 | 容量 | 地址空间 | 访问方式与约束 |
| --- | --- | --- | --- |
| 代码存储器 | 64KB | `0x0000-0xFFFF` | 只能 `MOVC` 读；应用代码从 `0x0100` 起（最大 63.75KB）；存于片内 1MB Flash `0x01:0000-0x01:FFFF` |
| 内部数据 RAM | 256B | `0x00-0xFF` | 同标准 8051 |
| SFR 寄存器 | 128B | `0x80-0xFF` | 同标准 8051 |
| 扩展 SFR | 64B | `0x00-0x3F` | 通过 `EXADR(0xFE)`、`EXDATA(0xFF)` 访问（访问后 `EXADR` 自动+1）；`0x00-0x17` 为 MDU `A7..A0/B7..B0/C7..C0`，`0x18-0x3F` 为 `EXR0-EXR39` |
| 数据存储器 (XRAM) | 32KB | `0x8000-0xFFFF` | `MOVX`（3T）；**禁止对 `0x0000-0x7FFF` 执行 MOVX 读写** |
| DGUS 变量存储器 | 256KB | `0x00:0000-0x00:FFFF` | **32bit 位宽**（每地址 4 字节）：`0x00:0000-0x00:7FFF` 对应 DGUS VP `0x0000-0xFFFF`（128KB）；例如 DGUS VP `0x1000`(高/低字节)=`D3/D2`，`0x1001`=`D1/D0`，对应 8051 地址 `0x00:0800`；`0x00:8000-0x00:FFFF` 为扩展 128KB |
| CAN 接口区 | 48B | `0xFF:0060-0xFF:006B` | 通过 DGUS 变量存储器接口访问 |

### DGUS 变量存储器安全读写规程

1. 若中断内也会访问 DGUS VP 或扩展 SFR（`EXADR/EXDATA`），**主程序访问前必须关中断（`EA=0`）**，不可嵌套。
2. 配置 `ADR_H(0xF1)`、`ADR_M(0xF2)`、`ADR_L(0xF3)` 和自增步长 `ADR_INC(0xF4)`。
3. 写 `RAMMODE = 0x8F`（写全4字节）或 `0xAF`（读），循环等待 `APP_ACK`（`RAMMODE.4 == 1`）。
4. 逐双字操作 `DATA3..DATA0(0xFA..0xFD)` 并置位 `APP_EN`（`RAMMODE.6=1`）；写模式可通过 `RAMMODE.3..0` 按字节选通。
5. 完成后必须清零：`RAMMODE = 0x00`，释放总线。

## 4. MDU、定时器、WDT 与 IO

- **硬件 MDU**：通过 `EXADR=0x00..0x17` 读写 64-bit `A/B/C`（大端序 `7..0`）；`MAC_CN(0xE5)` 控制 32/64-bit 有/无符号乘加（`C=A*B+C` 或 `A*B`），`DIV_CN(0xE6)` 控制除法（`C/A`，商在 `A`，余在 `B`）。轮询 `.7` 清零即完成。
- **定时器 T0/T1/T2**：T0/T1 时钟固定 `FOSC/12`（中断自动清 `TF0`/`TF1`）；T2 仅 16-bit Autoload，时钟 `FOSC/12`（`T2CON.7=0`）或 `FOSC/24`（`T2CON.7=1`），重装寄存器 `TRL2H:L(0xCB:0xCA)`，`重装载值 = 65536 - 间隔(us) * T2时钟(MHz)`（206.4384MHz、1/12 分频下 1ms = `48333 = 0xBCCD`）。**T2 中断必须软件清 `TF2(IRCON.6)`**。
- **WDT**：`MUX_SEL |= 0x02` 开启，`&= 0xFD` 关闭，`|= 0x01` 喂狗；11.0592MHz 晶振下溢出约 1s。WDT 复位不破坏 32KB XRAM 及 `0x008000-0x00FFFF` 空间数据。
- **IO 口**：P0/P1/P2（8bit）+ P3.0~P3.3（4bit），共 28 个。**所有 IO 输入浮空常开，无内部上下拉**；作输出前必须配置 `P0MDOUT(0xB7)`/`P1MDOUT(0xBC)`/`P2MDOUT(0xBD)`/`P3MDOUT(0xBE)` 为推挽输出，硬件上电复位期间为输入态，需外部上下拉防误动作。

## 5. UART2~UART5 与 CAN

| 接口 | 引脚与复用 | 关键 SFR | 波特率计算公式 | 中断入口 / 使能 / 清标志 |
| --- | --- | --- | --- | --- |
| UART2 | `P0.4/P0.5` (`MUX_SEL.6=1`) | `SCON0(0x98)`, `SBUF0(0x99)`, `ADCON(0xD8)`, `PCON(0x87)`, `SREL0H:L(0xBA:0xAA)` | `ADCON=0x80` 时不占 T1：`SMOD=0` → `1024 - FOSC/(64*baud)`；`SMOD=1` → `1024 - FOSC/(32*baud)` | `0x0023` / `IEN0.4` / 软件清 `RI0/TI0` |
| UART3 | `P0.6/P0.7` (`MUX_SEL.5=1`) | `SCON1(0x9B)`(不可位寻址), `SBUF1(0x9C)`, `SREL1H:L(0xBB:0x9D)` | `1024 - FOSC/(32*baud)` | `0x0083` / `IEN2.0` / 软件清 `SCON1.0/.1` |
| UART4 | 固定引脚 | `SCON2T(0x96)`, `SCON2R(0x97)`, `SBUF2_TX/RX(0x9E/0x9F)`, `BODE2_DIV_H:L(0xD9:0xD7)` | `FOSC/(8*baud)` | TX `0x0053`(`IEN1.2`), RX `0x005B`(`IEN1.3`) / 软件清 `.0` |
| UART5 | 固定引脚 | `SCON3T(0xA7)`, `SCON3R(0xAB)`, `SBUF3_TX/RX(0xAC/0xAD)`, `BODE3_DIV_H:L(0xAE:0xAF)` | `FOSC/(8*baud)` | TX `0x0063`(`IEN1.4`), RX `0x006B`(`IEN1.5`) / 软件清 `.0` |
| CAN | `P0.2/P0.3` (`MUX_SEL.7=1`) | `CAN_CR(0x8F)`, `CAN_IR(0x91)`, `CAN_ET(0xE8)` + DGUS `0xFF:0060..0xFF:006B` | `T0+T1+T2 = FOSC/(baud*(BRP*2+1)) - 4` | `0x004B` / `IEN1.1` / 软件清 `CAN_IR`/`CAN_ET` |

## 6. 中断系统与仿真烧录

- **12 个中断分 6 组（G0~G5）**：`G0(EX0, UART3)`, `G1(T0, CAN)`, `G2(EX1, UART4_TX)`, `G3(T1, UART4_RX)`, `G4(UART2, UART5_TX)`, `G5(T2, UART5_RX)`。`IP0`/`IP1` 配 4 级组间优先级；同优先级权值从高到低：`EX0(11) > UART3(10) > ET0(9) > CAN(8) > EX1(7) > UART4-TX(6) > ET1(5) > UART4-RX(4) > UART2(3) > UART5-TX(2) > ET2(1) > UART5-RX(0)`。
- **推荐非嵌套**：T5L OS CPU 每微秒约执行 130~150 条指令，建议在每个 ISR 入口关中断 `EA=0`、退出开中断 `EA=1`，避免复杂嵌套。
- **代码标识与 JTAG**：
  - 代码地址 `0x00FA` 必须为 `"DWINT5"`（`44 57 49 4E 54 35`），否则 OS 8051 停机。
  - `0x00F8` 为 `0xFFFF` 允许 HME05 JTAG 仿真调试（需 `PIN#32(OS/GUI)=0`、`PIN#34(JTAGS)=1`，断点看 XDATA 前确保 `DPC=0x00`）；SD 卡烧录时底层会自动将 `0x00F8` 改为 `0x0000` 禁用 JTAG。
  - HME05 仿真仅下载到 Code RAM，固化烧录需通过 SD 卡或 UART1（系统变量 `0x00FE` 写 `0x55AA5AA5`）。
