param(
    [Parameter(Mandatory = $true)][string]$DgusDir,
    [Parameter(Mandatory = $true)][string]$JobJson
)

$ErrorActionPreference = 'Stop'
if ([IntPtr]::Size -ne 4) {
    throw "build_13_14_worker.ps1 must run under 32-bit (x86) PowerShell because DWINDLL.dll is x86."
}

$dllPath = Join-Path $DgusDir 'DwinTerminal.dll'
if (-not (Test-Path -LiteralPath $dllPath)) {
    throw "DwinTerminal.dll not found in: $DgusDir"
}

$script:loadedAsms = @{}
$script:inResolve = $false
[System.AppDomain]::CurrentDomain.add_AssemblyResolve([System.ResolveEventHandler]{
    param($s, $e)
    if ($script:inResolve) { return $null }
    $name = ($e.Name -split ',')[0]
    if ($script:loadedAsms.ContainsKey($name)) { return $script:loadedAsms[$name] }
    $script:inResolve = $true
    try {
        foreach ($ext in @('.dll', '.exe')) {
            $cand = Join-Path $DgusDir ($name + $ext)
            if (Test-Path -LiteralPath $cand) {
                $a = [System.Reflection.Assembly]::LoadFrom($cand)
                $script:loadedAsms[$name] = $a
                return $a
            }
        }
    } finally {
        $script:inResolve = $false
    }
    return $null
})
$script:loadedAsms['DwinTerminal'] = [System.Reflection.Assembly]::LoadFrom($dllPath)

$cs = @'
using System;
using System.Collections.Generic;
using System.IO;
using System.Reflection;
using System.Runtime.InteropServices;
using System.Runtime.Serialization;
using System.Runtime.Serialization.Formatters.Binary;
using System.Windows.Forms;
using BizDraw;
using BizDraw.Controls;
using BizDraw.Core;
using BizDraw.Objects;

public class DgusPageSpec {
    public int PicId;
    public string Name;
    public string TftPath;
}

public class DgusBuildSummary {
    public bool Ok13;
    public int Rc14;
    public int Mode;
    public int Width;
    public int Height;
    public int VarCount;
    public int VersionBh;
    public int PagesLoaded;
    public int MaxPicId;
    public int TouchCount;
    public int ShowCount;
    public Dictionary<string, int> ControlTypes = new Dictionary<string, int>();
    public List<string> Warnings = new List<string>();
}

public static class Dgus1314Worker {
    private const BindingFlags Flags = BindingFlags.Public | BindingFlags.NonPublic |
                                       BindingFlags.Static | BindingFlags.Instance;

    [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
    private static extern bool SetDllDirectory(string lpPathName);

    public static DgusBuildSummary Run(
        string dgusDir, string projectDir, string sandboxDir,
        int width, int height, int varCount, int versionBh,
        int modeOverride, string file13, string file14,
        bool run13, bool run14, DgusPageSpec[] pages)
    {
        if (!SetDllDirectory(dgusDir))
            throw new InvalidOperationException("SetDllDirectory failed for " + dgusDir);
        Globel.Init();

        Directory.CreateDirectory(Path.Combine(sandboxDir, "DWIN_SET"));
        Directory.CreateDirectory(Path.Combine(sandboxDir, "TFT"));
        string fakeHmi = Path.Combine(sandboxDir, "DWprj.hmi");

        var summary = new DgusBuildSummary();
        summary.VarCount = (varCount == 64 || varCount == 128 || varCount == 256) ? varCount : 64;
        summary.VersionBh = versionBh;

        var bf = new BinaryFormatter();
        using (var grid = new DataGridView()) {
            grid.AllowUserToAddRows = false;
            grid.Columns.Add("Page", "Page");
            grid.Columns.Add("File", "File");
            grid.Columns.Add("Document", "Document");

            int inferredW = width, inferredH = height;
            int maxPic = 0;
            foreach (var p in pages) {
                if (!File.Exists(p.TftPath))
                    throw new FileNotFoundException("Missing .tft file for page " + p.PicId + ": " + p.TftPath);
                Document doc;
                using (var fs = File.OpenRead(p.TftPath)) {
                    doc = (Document)bf.Deserialize(fs);
                }
                if (inferredW <= 0 && doc.Width > 0) inferredW = doc.Width;
                if (inferredH <= 0 && doc.Height > 0) inferredH = doc.Height;

                int pageShow = 0;
                for (int i = 0; i < doc.Items.Count; i++) {
                    var dr = doc.Items[i] as DrawRectangle;
                    if (dr == null) continue;
                    string cname = (dr.ConfigObject != null) ? dr.ConfigObject.GetType().Name : "NullConfig";
                    int prev;
                    summary.ControlTypes.TryGetValue(cname, out prev);
                    summary.ControlTypes[cname] = prev + 1;
                    if (dr.f13Type >= 100) {
                        pageShow++;
                        summary.ShowCount++;
                    } else {
                        summary.TouchCount++;
                    }
                }
                if (pageShow > 255)
                    throw new InvalidDataException("Page " + p.PicId + " (" + p.Name + ") has " + pageShow + " display controls (>255 limit).");
                if (p.PicId > maxPic) maxPic = p.PicId;
                grid.Rows.Add(p.PicId, p.Name, doc);
            }
            if (grid.Rows.Count == 0)
                throw new InvalidDataException("No pages loaded.");

            if (inferredW <= 0) inferredW = 600;
            if (inferredH <= 0) inferredH = 480;
            for (int r = 0; r < grid.Rows.Count; r++) {
                var d = (Document)grid.Rows[r].Cells[2].Value;
                d.Width = inferredW;
                d.Height = inferredH;
            }
            summary.Width = inferredW;
            summary.Height = inferredH;
            summary.PagesLoaded = grid.Rows.Count;
            summary.MaxPicId = maxPic;

            var asm = typeof(TDocumentSpace).Assembly;
            var globalsType = typeof(Globel);
            var pageListType = asm.GetType("BizDraw.Controls.DummyTaskList", true);
            var listObj = FormatterServices.GetUninitializedObject(pageListType);
            pageListType.GetField("dgvPictureList", Flags).SetValue(listObj, grid);

            var spaceType = typeof(TDocumentSpace);
            var compiler = FormatterServices.GetUninitializedObject(spaceType);
            spaceType.GetField("m_taskList", Flags).SetValue(compiler, listObj);
            spaceType.GetField("iniData_Touch", Flags).SetValue(compiler, new Dictionary<ushort, string>());

            Globel.ProjectPath = projectDir;
            Globel.VarCount = summary.VarCount;
            Globel.VersionBh = versionBh;
            Globel.Width = inferredW;
            Globel.Height = inferredH;
            globalsType.GetField("FileName_13", Flags).SetValue(null, "\\" + file13);
            globalsType.GetField("FileName_14", Flags).SetValue(null, "\\" + file14);

            int mode = (modeOverride >= 0) ? modeOverride : Globel.Project_Custom;
            summary.Mode = mode;

            if (run13) {
                summary.Ok13 = (bool)spaceType.GetMethod("BuildInputBinFile", Flags)
                    .Invoke(compiler, new object[] { fakeHmi, mode });
                if (!summary.Ok13)
                    throw new InvalidOperationException("DwinTerminal.BuildInputBinFile returned false.");
            }
            if (run14) {
                summary.Rc14 = (int)spaceType.GetMethod("BuildShowBinFile", Flags)
                    .Invoke(compiler, new object[] { fakeHmi, mode });
                if (summary.Rc14 != 0)
                    throw new InvalidOperationException("DwinTerminal.BuildShowBinFile returned non-zero code: " + summary.Rc14);
            }
        }
        return summary;
    }
}
'@

Add-Type -TypeDefinition $cs -ReferencedAssemblies @($dllPath, 'System.Windows.Forms.dll', 'System.Drawing.dll')

$jobRaw = [System.IO.File]::ReadAllText($JobJson, [System.Text.Encoding]::UTF8)
$job = $jobRaw | ConvertFrom-Json

$pageSpecs = New-Object 'System.Collections.Generic.List[DgusPageSpec]'
foreach ($p in $job.pages) {
    $spec = New-Object DgusPageSpec
    $spec.PicId = [int]$p.pic_id
    $spec.Name = [string]$p.name
    $spec.TftPath = [string]$p.tft_path
    $pageSpecs.Add($spec)
}

$res = [Dgus1314Worker]::Run(
    $DgusDir,
    [string]$job.project_dir,
    [string]$job.sandbox_dir,
    [int]$job.width,
    [int]$job.height,
    [int]$job.var_count,
    [int]$job.version_bh,
    [int]$job.mode_override,
    [string]$job.file_13,
    [string]$job.file_14,
    [bool]$job.run_13,
    [bool]$job.run_14,
    $pageSpecs.ToArray()
)

$outPath = [string]$job.result_json
$jsonOut = $res | ConvertTo-Json -Depth 6
[System.IO.File]::WriteAllText($outPath, $jsonOut, (New-Object System.Text.UTF8Encoding($false)))

