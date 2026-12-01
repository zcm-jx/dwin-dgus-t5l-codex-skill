# 按键按下效果示例

历史示例：这里已存在的13/14与图包是当时产物，不代表新Demo都应自动生成。新工程按当前用户规则预留黑page0、只交付可编辑源工程；仅明确要求代生成时才使用下方可选命令，输出到新目录。

这个示例是一个最小的按键效果 demo，用三个页面演示 `Pic_On` 和 `Pic_Next` 的区别，页面分辨率为 800×480，与目录中的 `DWprj.hmi` 工程设置一致：

| 页面 ID | 文件 | 作用 |
|---:|---|---|
| `0x0000` | `normal-page.svg` | 正常态，按键未按下 |
| `0x0001` | `pressed-page.svg` | 按压期间显示，按键变为按下态 |
| `0x0002` | `next-page.svg` | 动作完成后的目标页面 |

完整 demo 按 DGUS 工程职责分目录：

```text
button-press-effect/
├─ DWprj.hmi     # DGUS 工程文件（保留原工程文件）
├─ DWprj.tft     # DGUS 工程文件（保留原工程文件）
├─ DWIN_SET/     # 图片和最终烧录文件
│  ├─ 000.jpg、001.jpg、002.jpg
│  ├─ 13TouchFile.bin、14ShowFile.bin、32.icl
├─ ICON/         # DGUS 工程目录
├─ image/        # DGUS 工程目录
├─ TFT/          # DGUS 工程目录
├─ source/       # 不直接烧录的 SVG 源稿
├─ config/       # button-effect.json、empty-show.json
├─ preview/      # PNG 预览图
└─ docs/         # 本说明
```

按工程约定，实际 JPEG 图片也放在 `DWIN_SET` 中，并从 `000.jpg` 开始编号；源图和 JSON 修改后，只有获准代生成时才生成相应资源，或由用户在DGUS中点击生成。

说明：本目录是为了直观看到 `Pic_On`/`Pic_Next` 的独立按键效果示例，因此页面 `0x0000` 直接作为正常态页面。真实项目如果没有开机动画，应另行预留 `000.jpg` 全黑 page0，并将本示例的功能页面顺延为 `001/002/003`。

触控区域是 `(260,205)-(540,285)`，对应正常态和按下态页面中的同一个按钮位置。

## 触控关系

`button-effect.json` 中的核心配置是：

```json
{
  "pic_on": "0x0001",
  "pic_next": "0x0002"
}
```

运行时效果：按下页面 `0x0000` 的按钮后，屏幕显示页面 `0x0001` 的按下态；动作完成后切换到页面 `0x0002`。

## 可选：明确要求时生成到新目录

```powershell
python -B <skill>/scripts/dgus_13_14_json.py generate 13 <skill>/examples/button-press-effect/config/button-effect.json <新目录>/13TouchFile.bin
python -B <skill>/scripts/dgus_13_14_json.py check 13 <新目录>/13TouchFile.bin

# 将 DWIN_SET 中从 000.jpg 开始编号的图片打包为 32 号 ICL 图片库
python -B <skill>/scripts/icl_tool.py pack <skill>/examples/button-press-effect/DWIN_SET <新目录>/32.icl
python -B <skill>/scripts/icl_tool.py check <新目录>/32.icl

# 生成无显示变量的最小 14 号文件
python -B <skill>/scripts/dgus_13_14_json.py generate 14 <skill>/examples/button-press-effect/config/empty-show.json <新目录>/14ShowFile.bin
python -B <skill>/scripts/dgus_13_14_json.py check 14 <新目录>/14ShowFile.bin
```

SVG 页面图用于编辑和查看，PNG/JPEG 是随 demo 生成的预览/资源。实际项目可替换为相同页面 ID 的正式图片，但正常态和按下态的坐标、文字及其他按键应保持一致。
