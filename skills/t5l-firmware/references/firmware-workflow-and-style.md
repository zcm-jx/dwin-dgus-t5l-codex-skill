# T5L 固件工程工作流与编码规范

## 1. 架构选择

- **修改既有工程**：沿用原项目目录与编码（常见 GBK/GB18030 或 UTF-8），如 `main.c → pagectl.c → page/pNN.c → service/ → vp.h`，保持最小改动；页面层不阻塞等待串口/网络。
- **新建轻量工程**：保持清晰模块拆分（如 `main.c` + `vp.h` + `config.h` + 业务模块），不必强套重型模板。

## 2. Keil C51 / ANSI C90 基线

- **局部变量置顶声明**：函数或 `{ ... }` 块开头声明全部局部变量，禁止 `for (u16 i = 0; ...)`。
- **静态内存与非阻塞**：使用 `u8/u16/u32/s8/s16/s32` 与静态/定长 `xdata`/`code` 缓冲，不用 `malloc`；计数/遍历/分页用 `for` 循环，主循环基于 `SysTick` 非阻塞轮询。
- **分页列表**：先算总页数并夹逼当前页，填充有效行后同步清空剩余空槽，防止上一页内容残留。
- **异步请求**：先把上下文与 VP 状态写好再入队；常规请求放队尾，需抢占后台轮询的即时交互可走队首，关联操作保持顺序。

## 3. 片内 NOR 与文本写回

- **片内 NOR（512KB 用户库）**：通过 `driver/sys.h` 的 `MNORFLASH Nor_Flash` + `NorFlash_Action()` 经 VP 搬运；`FLAddr`、`VPAddr` 和 Word 长度 `Len` 均须为**偶数**。
- **文本显示写 VP**：写入 `TextShow` / `TextShowII` 时，正文外全部字节清 `0x00` 并整段写回 VP（见 [契约排障与 NOR 接口](./contracts-and-ota-debugging.md)）。
