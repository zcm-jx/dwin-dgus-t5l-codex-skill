param(
    [Parameter(Mandatory=$true)][string]$SourcePath,
    [Parameter(Mandatory=$true)][string]$DgusDll,
    [Parameter(Mandatory=$true)][ValidateRange(0,65535)][int]$X,
    [Parameter(Mandatory=$true)][ValidateRange(0,65535)][int]$Y,
    [Parameter(Mandatory=$true)][ValidatePattern('^(0[xX])?[0-9a-fA-F]{1,4}$')][string]$OldVp,
    [Parameter(Mandatory=$true)][ValidatePattern('^(0[xX])?[0-9a-fA-F]{1,4}$')][string]$NewVp,
    [switch]$Apply
)
$ErrorActionPreference='Stop'
$taskSource=(Resolve-Path -LiteralPath $SourcePath).ProviderPath
$taskDll=(Resolve-Path -LiteralPath $DgusDll).ProviderPath
if([IO.Path]::GetExtension($taskSource) -ine '.tft'){throw 'SourcePath must be a trusted TFT source file.'}
$taskFramework=Join-Path ([Environment]::GetFolderPath('Windows')) 'Microsoft.NET\Framework\v2.0.50727'
$taskCsc=Join-Path $taskFramework 'csc.exe'
if(!(Test-Path -LiteralPath $taskCsc) -or !(Test-Path -LiteralPath (Join-Path $taskFramework 'mscorwks.dll'))){
    throw 'The matching CLR 2.0 compiler/runtime is unavailable. Use DGUS or a matching environment; no source was changed.'
}
$taskWork=New-Item -ItemType Directory -Path (Join-Path ([IO.Path]::GetTempPath()) ('dgus-icon-vp-'+[guid]::NewGuid().ToString('N')))
$taskExe=Join-Path $taskWork.FullName 'edit_tft_icon_vp.exe'
$taskHelper=Join-Path $PSScriptRoot 'edit_tft_icon_vp.cs'
& $taskCsc /nologo /target:exe /platform:x86 ('/out:'+$taskExe) ('/reference:'+$taskDll) /reference:System.Drawing.dll /reference:System.Windows.Forms.dll $taskHelper
if($LASTEXITCODE -ne 0){throw 'CLR 2.0 helper compilation failed; no source was changed.'}
$taskMode=if($Apply){'apply'}else{'preview'}
& $taskExe $taskSource $taskWork.FullName $taskDll $X $Y $OldVp $NewVp $taskMode
if($LASTEXITCODE -ne 0){throw ('TFT edit failed. Inspect diagnostics in '+$taskWork.FullName)}
