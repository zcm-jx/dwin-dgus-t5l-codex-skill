param(
    [ValidateSet('codex', 'antigravity', 'both')]
    [string]$Target = 'codex',
    [string]$CustomDir = ''
)

$ErrorActionPreference = 'Stop'
$repoSkills = Join-Path $PSScriptRoot 'skills'
if (-not (Test-Path -LiteralPath $repoSkills)) {
    throw "skills directory not found: $repoSkills"
}

$destList = @()
if ($CustomDir) {
    $destList += $CustomDir
} else {
    if ($Target -eq 'codex' -or $Target -eq 'both') {
        $destList += (Join-Path $env:USERPROFILE '.codex\skills')
    }
    if ($Target -eq 'antigravity' -or $Target -eq 'both') {
        $destList += (Join-Path $env:USERPROFILE '.gemini\config\skills')
    }
}

$skillNames = @('dgus-engineering', 't5l-firmware', 'dwin-migration', 'ui-locator')
$utf8NoBom = New-Object System.Text.UTF8Encoding($false)

foreach ($destRoot in $destList) {
    New-Item -ItemType Directory -Force -Path $destRoot | Out-Null
    $resolvedRoot = (Resolve-Path -LiteralPath $destRoot).Path
    foreach ($name in $skillNames) {
        $src = Join-Path $repoSkills $name
        $dst = Join-Path $resolvedRoot $name
        if (Test-Path -LiteralPath $dst) {
            Remove-Item -Recurse -Force -LiteralPath $dst
        }
        Copy-Item -Recurse -Force -LiteralPath $src -Destination $dst

        # Rewrite placeholder path to the actual installed directory
        Get-ChildItem -LiteralPath $dst -Recurse -File | Where-Object {
            $_.Extension -in @('.md', '.ps1', '.py', '.yaml', '.yml')
        } | ForEach-Object {
            $txt = [System.IO.File]::ReadAllText($_.FullName, [System.Text.Encoding]::UTF8)
            $newTxt = $txt.Replace('%USERPROFILE%\.codex\skills', $resolvedRoot)
            $newTxt = $newTxt.Replace('%USERPROFILE%/.codex/skills', ($resolvedRoot -replace '\\', '/'))
            if ($newTxt -ne $txt) {
                [System.IO.File]::WriteAllText($_.FullName, $newTxt, $utf8NoBom)
            }
        }
        Write-Host "[OK] Installed $name -> $dst"
    }
}
Write-Host "`nDone. Restart Codex / Antigravity to load the installed skills."
