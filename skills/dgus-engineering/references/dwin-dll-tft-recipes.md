# 使用 `DwinTerminal.dll` 离线读写 `.tft` 速查模板

在已安装 DGUS V7.647 的 Windows 机器上（如 `D:\DGUS_V7647\DwinTerminal.dll`），**优先直接用 C# + `DwinTerminal.dll` 读写 `.tft`**，严禁在有现成 DLL 时用 Python 手工逆向拼装 NRBF 二进制字节流。

## 1. 两个必避的 PowerShell/.NET 坑

1. **禁止直接在 PowerShell 脚本里访问 `$drawRect.ConfigObject` / `$drawRect.Rectangle`**：
   `BizDraw.Objects.DrawRectangle` 同时存在大小写仅差一字母的 `rectangle` 字段和 `Rectangle` 属性，PowerShell 会直接报 `NotACLSComplaintField`。**必须把读写逻辑写在 `Add-Type -TypeDefinition` 的 C# 代码块里**。
2. **反序列化前必须注册 `AssemblyResolve`**：
   先 `[System.Reflection.Assembly]::LoadFrom($DllPath)` 并挂接 `AppDomain.CurrentDomain.add_AssemblyResolve` 返回该程序集，再调用 `Add-Type` 与 `BinaryFormatter.Deserialize`。

## 2. 最小可运行骨架（PowerShell + C#）

```powershell
$DllPath = 'D:\DGUS_V7647\DwinTerminal.dll'
$script:asm = [System.Reflection.Assembly]::LoadFrom($DllPath)
[System.AppDomain]::CurrentDomain.add_AssemblyResolve([System.ResolveEventHandler]{
    param($s, $e)
    if ($e.Name -like 'DwinTerminal*') { return $script:asm }
    return $null
})

$cs = @'
using System;
using System.Drawing;
using System.IO;
using System.Reflection;
using System.Runtime.Serialization.Formatters.Binary;
using BizDraw.ConfigInput;
using BizDraw.ConfigShow;
using BizDraw.Core;
using BizDraw.Objects;

public static class TftHelper {
    public static void InitGlobal(int w, int h) {
        var flags = BindingFlags.Static | BindingFlags.Public | BindingFlags.NonPublic;
        var g = typeof(Document).Assembly.GetType("BizDraw.Globel", true);
        g.GetProperty("Width", flags).SetValue(null, w, null);
        g.GetProperty("Height", flags).SetValue(null, h, null);
    }
    public static Document Load(string p) {
        using (var fs = File.OpenRead(p)) return (Document)(new BinaryFormatter()).Deserialize(fs);
    }
    public static void Save(Document d, string p) {
        using (var fs = File.Create(p)) (new BinaryFormatter()).Serialize(fs, d);
    }
}
'@
Add-Type -TypeDefinition $cs -ReferencedAssemblies @($DllPath, 'System.Drawing.dll')
```

## 3. 控件 `f13Type` 与关键字段速查（V7.647 / 7.3.6.0）

> 图层顺序注意：`Document.Items.Add(...)` 实际头插，DGUS 导出 `14ShowFile.bin` 按逆序输出，因此**先 `Add` 的控件在底层，后 `Add` 的控件在上层**。

| 控件类 | `f13Type` | 关键属性 |
| --- | ---: | --- |
| `KeyCodeReturn`（基础触控） | `6` | `BaseTouch=true`, `Pic_Next`, `Pic_On=-1`（须同时调 `ib.SetPosition(rect)` 及 `AreaStart/AreaEnd`） |
| `KeyCodeReturn`（按键返回） | `7` | `BaseTouch=false`, `FEorFD=false`, `Var_Point`, `Key_Code`, `Pic_Next=-1` |
| `TextInput`（文本录入） | `8` | **`VarPoint`**（注意无下划线！）, `VP_Len_Max`(字数), `DISPLAY_EN`(0明文/1掩码), `Scan_Mode`, `Scan_Area_Start/End`, `Lib_Id`, `Font_Hor/Ver`, `KB_Source`, `PIC_KB`, `Area_KB_Start/End/Positon` |
| `VarInput`（数值录入） | `0` | **`VarPoint`**（无下划线）, `Var_Type`(0:i16, 1:i32, 5:float!), `N_Int`, `N_Dot`, `Hide_En`(0明文/1掩码), `Limits_En`(开启=**255**), `V_min/V_max`, `Lib_Id`, `Font_Hor`, `Pic_KB`, `Area_KB_Start/End/Positon` |
| `IconShow` | `100` | `Var_Point`, `Sp_Mode`, `Desc_Point`, `Icon_lib`, `ICOFileName`（如 `"34.icl"`，**绝不能撞 `T5LCFG 0x08` 背景库号**）, `V_Min/V_Max`（固件写此范围值）, `Icon_Min/Icon_Max`, `BackMode=0` 透明 / `1` 覆盖 |
| `AnimateShow` | `101` | `Var_Point`, `V_Stop`, `V_Start`, `Icon_Stop`, `Icon_Start`, `Icon_End`, `Icon_lib`, `ICOFileName`, `BackMode` |
| `DataTextShow` | `106` | `Var_Point`, `Lib_Id`（0–63 优先）, `FontSize`, `Align`(0左/1右/2中), `Modify=1`(自动字距开), `VarType`(0:i16, 1:i32, 5:u16, 6:u32), `N_Int`, `N_Dot`, `zeroDisplay` |
| `TextShow` | `107` | `Var_Point`, `Text_Length`(字节数), `Encode_Mode`(`0x00`=8bit, `0x01`=GB2312, `0x02`=GBK, `0x03`=BIG5, `0x04`=SJIS, `0x05`=UNICODE), `Font0_Id`(ASCII), `Font1_Id`(非ASCII/0x00/0x05), `FontX_Dot`, `FontY_Dot`, `IsAdjust=true`(自动字距开), `Align`(0左/1右/2中), `verticalDuiqi=0`(上对齐) |
| `BaseGraphs` | `112` | `Var_Point`, `Start_xy`, `End_xy`, `DrawRect` |
| `TextShowII`（4bit 灰度专属） | `122` | `Var_Point`, `Text_Length`(字节数), `Font_ID`(4bit库号), `FontX_Dot`, `FontY_Dot`, `Encode_Mode`, `DisAdjust=0`(自动字距开), `FontHeight=100`, `Align`(0左/1右/2中) |

修改 `.tft` 后，立即跑一遍只读校验与回读：
```powershell
python -B %USERPROFILE%\.codex\skills\dgus-engineering\scripts\check_tft_editor_types.py <DWprj.hmi> --profile v7647
powershell.exe -NoProfile -ExecutionPolicy Bypass -File %USERPROFILE%\.codex\skills\dgus-engineering\scripts\inspect_tft.ps1 <工程目录>
```
