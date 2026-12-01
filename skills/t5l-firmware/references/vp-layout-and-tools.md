# VP 字地址计算与 `vp_offsets.py`

## 1. 核心公式与 Keil C51 紧致布局

```text
field_vp = base_vp + (byte_offset >> 1)   // 括号不可省
```

- Keil C51 无 32/64 位对齐填充：`u8/char = 1B`、`u16/int/short = 2B`、`u32/long/float = 4B`。
- 相邻两个 `u8` 共享同一个 VP 的高/低字节；修改既有结构体时须核对旧字段偏移、`sizeof` 末端及 `22_Config` 占用，不擅自平推旧 VP。

## 2. `vp_offsets.py` 用法与适用边界

```powershell
python -B %USERPROFILE%\.codex\skills\t5l-firmware\scripts\vp_offsets.py map <vp.h> -s userRPara -b 0x1000
python -B %USERPROFILE%\.codex\skills\t5l-firmware\scripts\vp_offsets.py verify <vp.h> <vp.txt> -s userRPara -b 0x1000
```

- 适用于结构清晰的 `typedef struct` 快速查表（`-o` 输出写新 `.txt`，不覆盖源 `vp.h`）。
- 遇到 `#if/#ifdef`、宏数组长度、位域、指针或跨头文件嵌套类型时，直接用 Keil C51 编译核对 `sizeof/offsetof` 或 `.m51` 映射表。
