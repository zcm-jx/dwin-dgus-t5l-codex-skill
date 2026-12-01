param(
    [Parameter(Mandatory = $true)]
    [string]$Target,
    [string]$Pages = "",
    [switch]$Summary,
    [string]$DllPath = ""
)

$ErrorActionPreference = 'Stop'

if (-not $DllPath) {
    $candidates = @()
    if ($env:DGUS_TOOL_DIR) {
        $candidates += (Join-Path $env:DGUS_TOOL_DIR 'DwinTerminal.dll')
    }
    $candidates += @(
        'D:\DGUS_V7647\DwinTerminal.dll',
        'C:\DGUS_V7647\DwinTerminal.dll'
    )
    foreach ($c in $candidates) {
        if (Test-Path $c) { $DllPath = $c; break }
    }
}
if (-not $DllPath -or -not (Test-Path $DllPath)) {
    throw "DwinTerminal.dll not found. Set DGUS_TOOL_DIR or pass -DllPath <path>."
}

$code = @'
using System;
using System.Collections.Generic;
using System.IO;
using System.Reflection;
using System.Runtime.Serialization.Formatters.Binary;
using BizDraw.Core;
using BizDraw.Objects;

public static class TftInspector
{
    private static string GetProp(object obj, params string[] names)
    {
        var t = obj.GetType();
        var flags = BindingFlags.Instance | BindingFlags.Public | BindingFlags.NonPublic;
        foreach (var n in names)
        {
            var p = t.GetProperty(n, flags);
            if (p != null)
            {
                var v = p.GetValue(obj, null);
                if (v != null) return v.ToString();
            }
            var f = t.GetField(n, flags);
            if (f != null)
            {
                var v = f.GetValue(obj);
                if (v != null) return v.ToString();
            }
        }
        return "";
    }

    private static bool TryGetUShort(object obj, out ushort val, params string[] names)
    {
        val = 0;
        var s = GetProp(obj, names);
        long tmp;
        if (long.TryParse(s, out tmp) && tmp >= 0 && tmp <= 65535)
        {
            val = (ushort)tmp;
            return true;
        }
        return false;
    }

    private static string FormatRanges(SortedSet<ushort> vals)
    {
        if (vals.Count == 0) return "(none)";
        var list = new List<ushort>(vals);
        var parts = new List<string>();
        int start = list[0], prev = list[0];
        for (int i = 1; i < list.Count; i++)
        {
            if (list[i] == prev + 1)
            {
                prev = list[i];
            }
            else
            {
                parts.Add(start == prev ? string.Format("0x{0:X4}", start) : string.Format("0x{0:X4}..0x{1:X4}", start, prev));
                start = prev = list[i];
            }
        }
        parts.Add(start == prev ? string.Format("0x{0:X4}", start) : string.Format("0x{0:X4}..0x{1:X4}", start, prev));
        return string.Join(", ", parts);
    }

    private static HashSet<int> ParsePages(string spec)
    {
        if (string.IsNullOrWhiteSpace(spec)) return null;
        var set = new HashSet<int>();
        foreach (var raw in spec.Split(new[] { ',', ';', ' ' }, StringSplitOptions.RemoveEmptyEntries))
        {
            var part = raw.Trim();
            int dash = part.IndexOf('-');
            if (dash > 0)
            {
                int a, b;
                if (int.TryParse(part.Substring(0, dash), out a) && int.TryParse(part.Substring(dash + 1), out b))
                {
                    for (int k = Math.Min(a, b); k <= Math.Max(a, b); k++) set.Add(k);
                }
            }
            else
            {
                int v;
                if (int.TryParse(part, out v)) set.Add(v);
            }
        }
        return set;
    }

    private static int ExtractLeadingInt(string fileName)
    {
        int i = 0;
        while (i < fileName.Length && char.IsDigit(fileName[i])) i++;
        if (i == 0) return -1;
        int v;
        return int.TryParse(fileName.Substring(0, i), out v) ? v : -1;
    }

    public static void InspectPath(string target, string pagesSpec, bool summaryOnly)
    {
        var pageFilter = ParsePages(pagesSpec);
        var files = new List<string>();
        if (Directory.Exists(target))
        {
            var tftSub = Path.Combine(target, "TFT");
            string dir = Directory.Exists(tftSub) ? tftSub : target;
            files.AddRange(Directory.GetFiles(dir, "*.tft"));
            files.Sort(StringComparer.OrdinalIgnoreCase);
        }
        else if (File.Exists(target))
        {
            files.Add(target);
        }
        else
        {
            throw new FileNotFoundException("Target not found: " + target);
        }

        var bf = new BinaryFormatter();
        var usedVps = new SortedSet<ushort>();
        var usedSps = new SortedSet<ushort>();
        var iconLibs = new SortedDictionary<int, int>();
        var fontLibs = new SortedDictionary<int, int>();
        var controlCounts = new SortedDictionary<string, int>();
        int totalControls = 0;
        int nonEmptyPages = 0;
        int matchedPages = 0;

        foreach (var file in files)
        {
            string fname = Path.GetFileName(file);
            int filePageNum = ExtractLeadingInt(fname);
            if (pageFilter != null && filePageNum >= 0 && !pageFilter.Contains(filePageNum))
            {
                continue;
            }
            Document doc;
            using (var fs = File.OpenRead(file))
            {
                doc = (Document)bf.Deserialize(fs);
            }
            if (pageFilter != null && filePageNum < 0 && !pageFilter.Contains(doc.ImageIndex))
            {
                continue;
            }
            matchedPages++;
            if (doc.Items.Count > 0) nonEmptyPages++;
            totalControls += doc.Items.Count;

            if (!summaryOnly)
            {
                Console.WriteLine(string.Format("=== {0} (Page={1}, {2}x{3}, Items={4}) ===",
                    Path.GetFileName(file), doc.ImageIndex, doc.Width, doc.Height, doc.Items.Count));
            }

            int idx = 0;
            foreach (DrawRectangle item in doc.Items)
            {
                var cfg = item.ConfigObject;
                string typeName = cfg != null ? cfg.GetType().Name : "null";
                if (!controlCounts.ContainsKey(typeName)) controlCounts[typeName] = 0;
                controlCounts[typeName]++;

                ushort vpNum = 0, spNum = 0;
                bool hasVp = cfg != null && TryGetUShort(cfg, out vpNum, "Var_Point", "VarPoint");
                bool hasSp = cfg != null && TryGetUShort(cfg, out spNum, "Desc_Point");
                if (hasVp && vpNum != 0 && vpNum != 0xFFFF) usedVps.Add(vpNum);
                if (hasSp && spNum != 0 && spNum != 0xFFFF) usedSps.Add(spNum);

                if (cfg != null)
                {
                    ushort libVal;
                    if (TryGetUShort(cfg, out libVal, "Icon_lib"))
                    {
                        if (!iconLibs.ContainsKey(libVal)) iconLibs[libVal] = 0;
                        iconLibs[libVal]++;
                    }
                    foreach (var fk in new[] { "Lib_Id", "Font_ID", "Font0_Id", "Font1_Id" })
                    {
                        if (TryGetUShort(cfg, out libVal, fk))
                        {
                            if (!fontLibs.ContainsKey(libVal)) fontLibs[libVal] = 0;
                            fontLibs[libVal]++;
                        }
                    }
                }

                if (!summaryOnly)
                {
                    string vp = hasVp ? string.Format("0x{0:X4}", vpNum) : "";
                    string sp = hasSp ? string.Format("0x{0:X4}", spNum) : "";
                    var r = item.Rectangle;
                    var extras = new List<string>();
                    if (cfg != null)
                    {
                        foreach (var k in new[] { "Icon_lib", "ICOFileName", "V_Min", "V_Max", "Icon_Min", "Icon_Max",
                                                  "Lib_Id", "Font_ID", "Font0_Id", "Font1_Id", "FontSize", "FontX_Dot", "FontY_Dot",
                                                  "Encode_Mode", "VarType", "Var_Type", "Align", "verticalDuiqi",
                                                  "BaseTouch", "Pic_Next", "Key_Code", "Text_Length",
                                                  "VP_Len_Max", "DISPLAY_EN", "Hide_En", "Limits_En", "PIC_KB", "Pic_KB" })
                        {
                            var val = GetProp(cfg, k);
                            if (!string.IsNullOrEmpty(val)) extras.Add(k + "=" + val);
                        }
                    }
                    Console.WriteLine(string.Format("  [{0:D2}] {1,-14} f13={2,-3} VP={3,-6} SP={4,-6} ({5},{6},{7}x{8}) {9}",
                        idx, typeName, item.f13Type, vp, sp, r.X, r.Y, r.Width, r.Height, string.Join(" ", extras)));
                }
                idx++;
            }
        }

        if (summaryOnly)
        {
            Console.WriteLine(string.Format("Pages={0} (non-empty={1}), TotalControls={2}", matchedPages, nonEmptyPages, totalControls));
            var cList = new List<string>();
            foreach (var kv in controlCounts) cList.Add(kv.Key + "=" + kv.Value);
            Console.WriteLine("Controls:  " + string.Join(", ", cList));
            var iList = new List<string>();
            foreach (var kv in iconLibs) iList.Add(kv.Key + "(" + kv.Value + ")");
            Console.WriteLine("Icon_libs: " + (iList.Count > 0 ? string.Join(", ", iList) : "(none)"));
            var fList = new List<string>();
            foreach (var kv in fontLibs) fList.Add(kv.Key + "(" + kv.Value + ")");
            Console.WriteLine("Font_ids:  " + (fList.Count > 0 ? string.Join(", ", fList) : "(none)"));
            Console.WriteLine("Used VPs:  " + FormatRanges(usedVps));
            Console.WriteLine("Used SPs:  " + FormatRanges(usedSps));
        }
    }
}
'@

$script:loadedDwinAsm = [System.Reflection.Assembly]::LoadFrom($DllPath)
$resolver = [System.ResolveEventHandler]{
    param($s, $e)
    if ($e.Name -like 'DwinTerminal*') { return $script:loadedDwinAsm }
    return $null
}
[System.AppDomain]::CurrentDomain.add_AssemblyResolve($resolver)
Add-Type -TypeDefinition $code -ReferencedAssemblies @($DllPath, 'System.Drawing.dll')
[TftInspector]::InspectPath($Target, $Pages, [bool]$Summary)
