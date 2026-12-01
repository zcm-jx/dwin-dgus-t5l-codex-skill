# T5L Keil C51 Code Banking（代码空间扩展）

资料来源：《T5L ASIC 代码空间扩展的实现方法》（`T5L ASIC代码空间扩展的实现方法.pdf`）及《keil banking注意事项.docx》。

## 1. 三种扩展方案对比

T5L OS 核原生 64KB 代码空间，超限后通过 Code Banking 分块动态加载（最多 64 个 Bank，每次仅 1 个 Bank 映射到代码空间）：

| 方案 | 编译产物与存储位置 | 加载方式与上限 | 特点 |
| --- | --- | --- | --- |
| **方案一（最常用）** | Bank 裁剪为 `0_bank51.lib`，与 `22_Config.bin`（前 128KB）合并为 `22_Config_out.bin` 存片外 NOR `22#` 字库（后 128KB） | 上电内核（**需 ≥ V65**，低于 V65 只加载前 128KB）自动一次性全量载入 DGUS 变量存储器；切 Bank 时直接从变量区读入 RAM。Bank 总上限 128KB，16KB/Bank 时总代码 `128+64-16=176KB` | **切换效率最高** |
| **方案二** | 编译成 `*.BIN` 存片外 NOR `16~31#` 字库 | 每次切 Bank 先经系统变量 `0xAA`（`D10=0x01`）从外部 NOR 读入 DGUS 变量缓冲，再载入 RAM。总代码最大 `2MB+...`（64×32KB 视角文档写总可达 4128KB） | **容量最大**，切换开销更大 |
| **方案三** | 编译成 `*.LIB` 存片内 512KB 用户 NOR 数据库 | 切 Bank 经系统变量 `0x08`（`D7=0x5A`）从片内 NOR 读入 DGUS 变量缓冲再入 RAM。总代码 `512+64-16=560KB` | 节省片外 Flash |

## 2. 方案一典型存储器规划（16KB Bank）

T5L 物理 RAM：RAM1（`0x0000-0x7FFF`，Code/Xdata 复用）、RAM2（`0x8000-0xFFFF`，仅 Code）、RAM3（`0x8000-0xFFFF`，仅 Xdata）。

| 地址范围 | 大小 | 用途 | 所在物理区 |
| --- | --- | --- | --- |
| `0x0000-0x00FF` | `0x0100` (256B) | 复位与中断向量表 | RAM1 |
| `0x0100-0x40FF` | `0x4000` (16KB) | 代码块 Banks 映射窗（最大可扩至 32KB 占满 RAM1） | RAM1 |
| `0x4100-0xFFFF` | `0xBF00` (47.75KB) | 公共区域 Common | RAM1 + RAM2 |
| `0x8000-0xFFFF` | `0x8000` (32KB) | 程序 XDATA RAM | RAM3 |

## 3. Keil 工程配置要点

1. **新建工程**：选芯片后点击“否”，**不导入默认 Startup 文件**；添加迪文提供的 `STARTUP_M.A51` 与 `L51_BANK.A51` 到 `startup` 组。
2. **Target 选项卡**：
   - `Code`: Start `0x4100`, Size `0xBF00`
   - `Xdata`: Start `0x8000`, Size `0x8000`
   - 勾选 `Code Banking`，`Banks` 设为 2/4/8/16/32/64（8 Bank 对应 `128KB`）；`Bank Area`: Start `0x0100`, End `0x40FF`。
3. **Output 选项卡**：可执行文件名 `T5L51`；**`HEX Format` 必须设为 `HEX-386`**（默认 `HEX-86` 无法输出大于 64KB 程序）。
4. **分组分配 Bank**：创建 `bank0`..`bank7` 组，右键 `Options for File/Group` 将 `Code Bank` 分别设为 `Bank #0`..`Bank #7`（默认 `common`）。
5. **User 选项卡 After Build**：运行 `AfterBuildRun.bat`：
   - 用 `srec_cat.exe` 从 `T5L51.hex` 裁剪 `0x0000..0xFFFF` 为 `T5L51.bin`（Common 区）；
   - 按 `0x%%i0100 ~ +0x3FFF` 裁剪各 Bank 偏移拼出 `0_bank51.lib` 并回显各 `*.bank` 字节大小；
   - 借助 `tool.exe` 将 `0_bank51.lib` 与 `Download/22_Config.bin` 合并生成 `22_Config_out.bin`。

## 4. Keil Banking 14 条必避坑点

1. **Common 必须放**：复位和中断向量、**所有中断服务程序（ISR）**、代码常量（`code` 存储修饰的全局变量/常量无论写在哪个 C 文件都会被编译到 Common）、高频/多模块共用函数。
2. **严禁在 ISR 中调用任何 Bank 函数**：Bank 切换底层会访问 DGUS 变量存储器接口（`RAMMODE` 等），在 ISR 中切 Bank 会破坏主程序总线/变量访问并导致崩溃。
3. **Bank 切换耗时约 30μs**：Bank 内部调用、Bank 调用 Common 很快；跨 Bank 调用慢，合理划分模块减少跨 Bank 跳转。
4. **避免 Bank 间多层嵌套调用**：T5L 硬件栈空间有限，尽量让 Common 调度各 Bank，减少 Bank 相互嵌套。
5. **大小限制**：每个 Bank 按 16KB 划分，**编译后必须检查每个 Bank 回显大小 ≤ 16KB**；任意单个 C 程序模块不允许超过 32KB。
6. **禁止占用的系统保留区**：上电后 `L51_BANK.A51` 会把 `0_bank51.lib` 复制到芯片内置双向 RAM 的**后 128KB 区域**——**严禁使用内部 NOR Flash 的前 128KB 空间，严禁使用内部双向 RAM 的后 128KB 空间**。
7. **Common 溢出行为**：若 Common 区 ROM 容不下全部 Common 代码，链接器会把剩余公共代码复制到每个 Bank 代码库开头（会迅速消耗各 Bank 空间）。
8. **汇编跨区**：Keil 仅自动为 C 语言跨 Bank 调用插入 `bankswitch(n)`；**汇编代码若跨 Bank 必须手动添加切换**。
