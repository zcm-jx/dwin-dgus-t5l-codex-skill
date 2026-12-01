# 控件契约、SP 三坐标与 13/14 离线核对

## 1. 编辑器类型与 `KeyCodeReturn` 双模式契约（V7.647 / 7.3.6.0）

- **区分三类编号**：`DrawRectangle.ConfigVar`（配置类）、`DrawRectangle.f13Type`（编辑器内部编号，决定点击后绑定的属性面板）和运行时 13/14 功能码（如 `0x5A10`）。**不可混用**（例如 `DataTextShow` 为 `f13Type=106`，若误留 `IconShow` 的 `100` 会导致编辑器报 `cannot bind to V_min` 异常）。
- **`KeyCodeReturn` 双模式必须与 `BaseTouch` 联合核对**：

| 业务用途 | `f13Type` | `BaseTouch` | 运行时导出记录 |
| --- | ---: | --- | --- |
| 基础触控（含内建录入键盘字符/功能键） | `6` | `true` | `GetByte()` 16 字节 |
| 向业务 VP 返回键值的按键返回 | `7` | `false` | `FEorFD=false` 时 32 字节（字节 14/15=`FD 05`） |

使用 `scripts/check_tft_editor_types.py <DWprj.hmi或TFT> --profile v7647` 可只读检查 `IconShow(100)`、`DataTextShow(106)` 与 `KeyCodeReturn(6/7 + BaseTouch)`；回归测试用 `scripts/test_check_tft_editor_types.py`。

## 2. 数值录入/显示配对、`Limits_En=0xFF` 与键盘规范

- **两端类型枚举独立核对**（V7.647 / 7.3.6.0 加载中文语言后）：

| 编码 | `DataTextShow.VarType`（显示） | `VarInput.Var_Type`（录入） |
| ---: | --- | --- |
| 0 | 整数，2 字节 | 整数，字 |
| 1 | 长整数，4 字节 | 长整数，双字 |
| 2 | VP 高字节 | VP 高字节 |
| 3 | VP 低字节 | VP 低字节 |
| 4 | 超长整数，8 字节 | 超长整数，8 字节 |
| 5 | **无符号整数，2 字节** | **浮点数**（极易错配！） |
| 6 / 7 / 8 | 无符号长整(4B) / 单精度浮点(4B) / 双精度浮点(8B) | 无对应选项 |

- **整数 `N_Dot=0`**：整数业务在显示与录入两端均显式设 `N_Dot=0`；小数按实际量纲与倍率匹配。
- **上下限启用码 `Limits_En = 255 (0xFF)`**：开启数值录入上下限必须写入 **`255`（`0xFF`）**（64 字节触控记录偏移 49），将 `Limits_En = 1` 判为配置错误。
- **键盘初始光标与明文/掩码**：
  - 打开键盘时，**文本输入初始光标在输入框左侧，数值录入初始光标在输入框右侧**（以有效文字区为参照，不等同确认后的常态水平对齐）。
  - 普通文本/数值参数默认**明文**显示；密码/PIN 显式设为**掩码**并保存回读。
- **按压效果与跳页**：`Pic_On` 为按压效果页，`Pic_Next` 才是松开后跳转的目标页（V7.647 源值 `-1` 导出 `FF00`）。内建 ASCII 键盘 F0=取消、F1=`0x00F1`确认、F2=退格、F4=大小写、F9=切符号页（仅两页）。
- **文本编码枚举 `Encode_Mode`（V7.647 `Chinese.ini` 已核实）**：
  - `0x00`=8bit（走 `Font1_Id`/`Font_ID`）、`0x01`=GB2312、`0x02`=GBK、`0x03`=BIG5、`0x04`=SJIS（`0x01..0x04` 的 ASCII 走 `Font0_Id`，非 ASCII 走 `Font1_Id`）、`0x05`=UNICODE（UCS-2 大端，全字符走 `Font1_Id`/`Font_ID`）。
  - 水平对齐 `Align`：`0` 左 / `1` 右 / `2` 中 / `3` 从右向左；垂直对齐 `verticalDuiqi`：`0` 上对齐（必选）/ `1` 居中。
- **`IconShow` 值域与图标号映射**：固件写 VP 必须落在 **`[V_Min .. V_Max]`**（而非直接写 `Icon_Min..Icon_Max`，除非两者相同）；超范围会导致实屏不显示。

## 3. TextShow / TextShowII VP 写入全补 `0x00`

应用代码写入 `TextShow` 或 `TextShowII` 的 VP 字段时：先将整个已分配 `field_bytes` 清 `0x00`，再按编码边界写入正文，**连同全零尾部一并写回 VP**（空串写全零）。不以 `'0'`、空格或 `0xFF` 填充显示区，也不误改内建录入 `0xFFFF`/`VP-1`、SP=`0xFFFF` 或 `13/14` 文件尾。

## 4. SP 描述指针三种偏移坐标（严禁混用）

1. **`14ShowFile.bin` 记录字节偏移**：相对 32 字节编译记录起点（如 `record+0x02` 为 `*SP`）。
2. **指令存储格式“地址”列**：相对控件指令字节起点（如 `0x5A10` 中 `0x0008` 为 `(X,Y)`）。
3. **`*SP` 相对偏移（Word 单位）**：`SP+0` 对应指令地址 `0x0006` 的 `*VP`（如 `0x5A10` 中 `X=SP+1, Y=SP+2, Color=SP+3, Lib_ID=(SP+4):H`；`0x5A11` 中 `Xs..Ye=SP+4..SP+7, Text_length=SP+8`）。`:H`/`:L` 指该 Word 的高低字节。

## 5. `13/14` 正式生成与离线排查工具

- **正式生成（首选）**：`scripts/build_13_14.py`（配套 `scripts/build_13_14_worker.ps1`）通过 32 位 PowerShell 在临时沙箱中直接调用本机原厂 `DwinTerminal.dll`（`BuildInputBinFile` + `BuildShowBinFile` + `DWINDLL.dll`）：
  - 自动按 `DWprj.hmi` 的 `ProVersion` 匹配本机 `D:\DGUS_V7xxx`（亦支持 `--dgus-dir` 或 `DGUS_TOOL_DIR` 指定版本，换新版 DGUS 无需改脚本）；
  - 默认只原子写入 `13TouchFile.bin` 与 `14ShowFile.bin`（或按原 `DWIN_SET` 保留中文文件名），**不误覆盖 `22_Config.bin` 和 `TFT/coords_13.json`**（需显式加 `--with-22-config` / `--with-coords-json`）；
  - 支持 `--verify` 无损试跑并与既有 `DWIN_SET` 逐字节 SHA-256 核对，也支持无 `DWprj.hmi` 的裸 `TFT/` 目录（按文件名前缀推断页号）。
- **只读解析**：`scripts/dgus_13_14_json.py` 用于将既有 `13/14` BIN 解析为 JSON 排查；其 `generate` 子命令仅采用 legacy 默认值（如 `PopMenu=32` 及零尾部），**严禁用它冒充原厂 DGUS 工具编译输出**。
