---
name: t5l-firmware
description: >-
  Develop, review, or debug Keil C51 / DWIN OS firmware for DWIN T5L, T5L51, and T5F
  dual-core ASICs, including SFR initialization, DGUS VP dual-port RAM access, MDU,
  UART/CAN/timers/interrupts, Keil Code Banking (64KB+ expansion), vp.h struct
  word-offset mapping, NorFlash_Action/OTA, and TextShow/TextShowII zero-padding.
  Use dgus-engineering for DGUS HMI/TFT UI, ICL, or font resources, and dwin-migration
  for T5L-to-T5F0 porting or Dachai VisualTFT protocol compatibility.
---

# T5L / T5L51 固件与 VP 开发

先定位工程结构与 `vp.h` 契约，改旧工程沿用原架构，新建工程保持轻量清晰；改动后实际编译并如实区分编译/单测/实机验证范围。

## 1. 编译命令与高频实战坑点

### Keil C51 命令行无头编译（PowerShell 必用 `-Wait`）
```powershell
$p = Start-Process -FilePath "C:\Keil_v5\UV4\UV4.exe" `
  -ArgumentList "-b","T5L51.uvproj","-o","Objects\build.log" `
  -WorkingDirectory "<code目录>" -Wait -PassThru
Write-Host "UV4 ExitCode=$($p.ExitCode)"; Get-Content "<code目录>\Objects\build.log"
```
验收标准：`UV4 ExitCode=0`，`0 Error(s), 0 Warning(s)`，且 `Objects\T5L51.bin` 已更新。

### 8 个必查坑点
1. **单 64KB 非 Bank 工程**：`useCB=0` 时须将 `STARTUP_M5.A51` 中 `LOAD_BANK` 相关改为 `#if 0`。
2. **`T0_Init()` 不开总中断**：`main()` 初始化完成后显式开启 `EA = 1;`。
3. **`write_dgus_vp` / `read_dgus_vp` 长度按 Word（16-bit）**：Keil C51 整数天生大端，写 `u32` 传 `len=2U`，24B 文本传 `len=12U`。
4. **防 `s16` 溢出与 `BaseGraphs` VP 越界**：大坐标/定点数用 `s32`；`BaseGraphs 0x21 (0x0004)` 占 `3 + 5*count` Words，确认 `VP_GFX_BASE + totalWords` 不撞后续控件 VP。
5. **`IconShow` 值域与 SP 移位**：VP 写 `[V_Min..V_Max]`（非 `Icon_Min..Icon_Max`）；动态移位写 `SP+1`（`X, Y` 2 Words），隐藏时移出屏幕（如 `820, 480`）防负数回绕。
6. **屏幕实时触控（`VP 0x0016 TP_Status`）**：
   ```c
   read_dgus_vp(0x0016U, tp, 4U); /* D7=0x5A, D6=0松/1按下/2抬/3长按, X, Y */
   if (tp[0] == 0x5AU) {
       touchX = ((u16)tp[2] << 8) | tp[3]; touchY = ((u16)tp[4] << 8) | tp[5];
       touchDown = (tp[1] == 0x01U || tp[1] == 0x03U) ? 1U : 0U;
       tp[0] = 0x00U; write_dgus_vp(0x0016U, tp, 1U);
   } else if (tp[1] == 0x02U || tp[1] == 0x00U) { touchDown = 0U; }
   ```
7. **PowerShell 5.1 禁用 `&&`**：串行依赖用 `; if ($LASTEXITCODE -eq 0) { ... }`；多行 Python 写 `.py` 运行。
8. **先查工程自带构建/单测脚本**：先看根目录 `编译固件.ps1` / `build*.py` / `tests/` 与真实库函数签名，不盲猜编译参数；写超长报告（>200 行）分段追加写入防长输出中断。

## 2. 硬件与编码硬契约

- **严格 C90**：局部变量置顶声明（禁 `for (u16 i=0; ...)`）；静态 `xdata`/`code` 缓冲（禁用 `malloc`）；主循环非阻塞。
- **VP 字地址**：`field_vp = base_vp + (byte_offset >> 1)`；C51 紧致布局 `u8=1, u16=2, u32/float=4`，相邻 `u8` 共用 1 Word。
- **`TextShow`/`TextShowII` 全补 `0x00`**：整段显示字段先清 `0x00`，按编码写入正文后连同零尾整段写回 VP。
- **Code Banking 红线**：ISR、中断向量与 `code` 常量必须放 Common 区；**禁止在 ISR 中调用 Bank 函数**（切换约 30μs 且访问 DGUS RAM）；单模块 `< 32KB`、单 Bank `<= 16KB`；不占片内 NOR 前 128KB 与双向 RAM 后 128KB。

## 3. 脚本与深度参考

```powershell
python -B %USERPROFILE%\.codex\skills\t5l-firmware\scripts\vp_offsets.py map <vp.h> -s userRPara -b 0x1000
```

| 专项内容 | 参考文档 |
| --- | --- |
| T5L 硬件架构、存储器、SFR、MDU、UART/CAN、中断、JTAG | [T5L 硬件与 SFR 手册](./references/t5l-hardware-and-sfr.md) |
| 超 64KB 扩展、Keil Code Banking 三方案与 `AfterBuildRun.bat` | [T5L Code Banking 与注意事项](./references/t5l-code-banking.md) |
| 工程分层、C90、异步队列、`NorFlash_Action` | [固件工作流与编码规范](./references/firmware-workflow-and-style.md) |
| `vp.h` 结构体偏移公式与 `vp_offsets.py` | [VP 布局与偏移工具](./references/vp-layout-and-tools.md) |
| 证据链排障、文本全补零、外部 NOR/CRC 接口单位 | [契约排障与 NOR 接口](./references/contracts-and-ota-debugging.md) |
