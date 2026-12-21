#Requires -Version 7.2
<#
.SYNOPSIS
  將本倉庫的技能以目錄連接點（junction）安裝到目標技能庫（預設 ~\.agents\skills）。

.DESCRIPTION
  語意與 install.sh 對齊。Windows 以 junction 實作：對檔案系統 API 透明、
  不需要管理員權限；.lnk 捷徑不是檔案系統連結，agent 掃描不到，因此不採用。

  需求：PowerShell 7.2 以上（pwsh）。Windows PowerShell 5.1 不支援；直接以
  5.1 執行時，#Requires 會立刻給出版本需求訊息。以 install.cmd 執行會先
  檢查 pwsh 是否存在，缺少時只顯示安裝指引，不做任何修改。

.EXAMPLE
  pwsh -NoProfile -ExecutionPolicy Bypass -File .\install.ps1 -DryRun
.EXAMPLE
  pwsh -NoProfile -ExecutionPolicy Bypass -File .\install.ps1 -Skills who-is-loren
#>
[CmdletBinding()]
param(
  [string]$Target,
  [Alias('Names')]
  [string[]]$Skills = @(),
  [switch]$Uninstall,
  [switch]$Force,
  [switch]$DryRun
)

$ErrorActionPreference = 'Stop'

# 輸出編碼：被 pipe／agent harness 捕捉時輸出 UTF-8；互動式主控台維持原代碼頁。
$OutputEncoding = [System.Text.UTF8Encoding]::new($false)
if ([Console]::IsOutputRedirected) {
  try { [Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false) } catch { }
}

$Root     = [System.IO.Path]::GetFullPath($PSScriptRoot)
$RootFull = $Root.TrimEnd('\', '/')

$script:created = 0; $script:updated = 0; $script:unchanged = 0
$script:backed = 0; $script:pruned = 0; $script:removed = 0; $script:failed = 0

function Fail([string]$Message) {
  Write-Host "[錯誤] $Message" -ForegroundColor Red
  exit 1
}

function Expand-HomePath([string]$Path) {
  if (-not $Path) { return $Path }
  if ($Path -eq '~') { return $HOME }
  if ($Path.StartsWith('~/') -or $Path.StartsWith('~\')) {
    return Join-Path $HOME $Path.Substring(2)
  }
  return $Path
}

function Get-NormalizedPath([string]$Path) {
  $full = [System.IO.Path]::GetFullPath((Expand-HomePath $Path))
  $root = [System.IO.Path]::GetPathRoot($full)
  if ($full -ne $root) { $full = $full.TrimEnd('\', '/') }
  return $full
}

function Test-PathUnder([string]$Path, [string]$Base) {
  $p = Get-NormalizedPath $Path
  $b = Get-NormalizedPath $Base
  if ($p -ieq $b) { return $true }
  $sep = [System.IO.Path]::DirectorySeparatorChar
  $prefix = $b
  if (-not ($prefix.EndsWith('\') -or $prefix.EndsWith('/'))) { $prefix += $sep }
  return $p.StartsWith($prefix, [System.StringComparison]::OrdinalIgnoreCase)
}

function Get-LinkTarget($Path) {
  try {
    $item = Get-Item -LiteralPath $Path -Force -ErrorAction Stop
  } catch {
    return $null
  }
  $target = $null
  if ($item.PSObject.Properties['Target'] -and $item.Target) {
    $target = [string]$item.Target
  }
  if (-not $target) {
    try {
      $resolved = [System.IO.Directory]::ResolveLinkTarget($Path, $false)
      if ($resolved) { $target = $resolved.FullName }
    } catch { }
  }
  if (-not $target) {
    try {
      $resolved = [System.IO.File]::ResolveLinkTarget($Path, $false)
      if ($resolved) { $target = $resolved.FullName }
    } catch { }
  }
  if (-not $target) { return $null }
  if (-not [System.IO.Path]::IsPathRooted($target)) {
    $target = Join-Path (Split-Path -Parent $Path) $target
  }
  return Get-NormalizedPath $target
}

function Remove-Link($Path) {
  $item = Get-Item -LiteralPath $Path -Force -ErrorAction SilentlyContinue
  if ($item -and ($item.Attributes -band [System.IO.FileAttributes]::Directory)) {
    & cmd.exe /c rmdir "$Path" | Out-Null
    if ($LASTEXITCODE -ne 0) { throw "移除連結失敗：$Path" }
  } else {
    Remove-Item -LiteralPath $Path -Force -ErrorAction Stop
  }
}

function New-Junction([string]$Link, [string]$Src) {
  try {
    New-Item -ItemType Junction -Path $Link -Target $Src -ErrorAction Stop | Out-Null
  } catch {
    & cmd.exe /c mklink /J "$Link" "$Src" | Out-Null
    if ($LASTEXITCODE -ne 0) { throw "建立連結失敗：$Link" }
  }
}

function Backup-AndInstall([string]$Label, [string]$Src, [string]$Link) {
  $bak = "$Link.bak-" + (Get-Date -Format 'yyyyMMdd-HHmmss')
  while ($null -ne (Get-Item -LiteralPath $bak -Force -ErrorAction SilentlyContinue)) {
    $bak += '-x'
  }
  if ($DryRun) {
    Write-Host "[預覽] 備份 $Label 後安裝（備份名：$(Split-Path -Leaf $bak)）"
    $script:backed++
    return
  }
  try {
    $item = Get-Item -LiteralPath $Link -Force -ErrorAction Stop
    if ($item.Attributes -band [System.IO.FileAttributes]::Directory) {
      if ($item.Attributes -band [System.IO.FileAttributes]::ReparsePoint) {
        & cmd.exe /c move /Y "$Link" "$bak" | Out-Null
        if ($LASTEXITCODE -ne 0) { throw "移動目錄連結失敗：$Link" }
      } else {
        [System.IO.Directory]::Move($Link, $bak)
      }
    } else {
      [System.IO.File]::Move($Link, $bak)
    }
    New-Junction $Link $Src
  } catch {
    Write-Host "[失敗] 無法備份後安裝 ${Label}：$_" -ForegroundColor Red
    $script:failed++
    return
  }
  Write-Host "[備份後安裝] $Label（原項目 -> $(Split-Path -Leaf $bak)）"
  $script:backed++
}

function Install-OneSkill([string]$Name) {
  $src  = Join-Path $Root $Name
  $link = Join-Path $Target $Name
  $item = $null
  try { $item = Get-Item -LiteralPath $link -Force -ErrorAction Stop } catch { $item = $null }

  if ($item -and ($item.Attributes -band [System.IO.FileAttributes]::ReparsePoint)) {
    $cur = Get-LinkTarget $link
    if ($cur -and ((Get-NormalizedPath $cur) -ieq (Get-NormalizedPath $src))) {
      Write-Host "[已最新] $Name"
      $script:unchanged++
      return
    }
    if ($cur -and (Test-PathUnder $cur $RootFull)) {
      if ($DryRun) { Write-Host "[預覽] 重指 $Name -> $src"; $script:updated++; return }
      try {
        Remove-Link $link
        New-Junction $link $src
      } catch {
        Write-Host "[失敗] 無法重指 ${Name}：$_" -ForegroundColor Red
        $script:failed++
        return
      }
      Write-Host "[重指] $Name -> $src"
      $script:updated++
      return
    }
    if (-not $Force) {
      Write-Host "[跳過] ${Name}：目標已有非本倉庫的連結，未覆蓋（可加 -Force 先備份再安裝）" -ForegroundColor Yellow
      $script:failed++
      return
    }
    Backup-AndInstall $Name $src $link
    return
  }

  if ($item) {
    if (-not $Force) {
      Write-Host "[跳過] ${Name}：目標已有實體項目，未覆蓋（可加 -Force 先備份再安裝）" -ForegroundColor Yellow
      $script:failed++
      return
    }
    Backup-AndInstall $Name $src $link
    return
  }

  if ($DryRun) { Write-Host "[預覽] 新增 $Name -> $src"; $script:created++; return }
  try { New-Junction $link $src } catch {
    Write-Host "[失敗] 無法建立連結 ${Name}：$_" -ForegroundColor Red
    $script:failed++
    return
  }
  Write-Host "[安裝] $Name -> $src"
  $script:created++
}

function Ensure-Dir([string]$Dir, [string]$Label) {
  if (Test-Path -LiteralPath $Dir -PathType Container) { return }
  if (Test-Path -LiteralPath $Dir) { Fail "${Label} 不是目錄：$Dir" }
  if ($DryRun) {
    Write-Host "[預覽] 建立 $Label $Dir"
    return
  }
  try {
    New-Item -ItemType Directory -Path $Dir -Force -ErrorAction Stop | Out-Null
  } catch {
    Fail "無法建立 ${Label}：$Dir"
  }
}

function Get-TargetLinks([string]$Dir) {
  if (-not (Test-Path -LiteralPath $Dir -PathType Container)) { return @() }
  return @(Get-ChildItem -LiteralPath $Dir -Force -ErrorAction Stop |
    Where-Object { $_.Attributes -band [System.IO.FileAttributes]::ReparsePoint })
}

function Invoke-Prune([string]$Dir, [string]$Base, [string[]]$Expected) {
  foreach ($l in Get-TargetLinks $Dir) {
    if ($Expected -contains $l.Name) { continue }
    $cur = Get-LinkTarget $l.FullName
    if (-not $cur) { continue }
    if (-not (Test-PathUnder $cur $Base)) { continue }
    if ($DryRun) { Write-Host "[預覽] 清除陳舊連結 $($l.Name)"; $script:pruned++; continue }
    try {
      Remove-Link $l.FullName
      Write-Host "[清除陳舊] $($l.Name)"
      $script:pruned++
    } catch {
      Write-Host "[失敗] 無法清除陳舊連結 $($l.Name)：$_" -ForegroundColor Red
      $script:failed++
    }
  }
}

function Remove-OwnedLink([string]$Link, [string]$Label) {
  if ($DryRun) { Write-Host "[預覽] 移除連結 $Label"; $script:removed++; return }
  try {
    Remove-Link $Link
    Write-Host "[移除] $Label"
    $script:removed++
  } catch {
    Write-Host "[失敗] 無法移除連結 ${Label}：$_" -ForegroundColor Red
    $script:failed++
  }
}

function Invoke-UninstallAll([string]$Dir, [string]$Base) {
  foreach ($l in Get-TargetLinks $Dir) {
    $cur = Get-LinkTarget $l.FullName
    if (-not $cur) { continue }
    if (-not (Test-PathUnder $cur $Base)) { continue }
    Remove-OwnedLink $l.FullName $l.Name
  }
}

function Remove-Named([string]$Link, [string]$Base, [string]$Label) {
  $item = Get-Item -LiteralPath $Link -Force -ErrorAction SilentlyContinue
  if (-not $item) { return }
  if (-not ($item.Attributes -band [System.IO.FileAttributes]::ReparsePoint)) {
    Write-Host "[跳過] ${Label}：目標是實體項目，未移除" -ForegroundColor Yellow
    return
  }
  $cur = Get-LinkTarget $Link
  if (-not $cur -or -not (Test-PathUnder $cur $Base)) {
    Write-Host "[跳過] ${Label}：不是本倉庫的連結，未移除" -ForegroundColor Yellow
    return
  }
  Remove-OwnedLink $Link $Label
}

# ---- 目標路徑 ---------------------------------------------------------------
if (-not $Target) { $Target = Join-Path $HOME '.agents' 'skills' }
$Target = Get-NormalizedPath $Target

if (Test-PathUnder $Target $RootFull) { Fail "目標技能庫不能位於本倉庫內：$Target" }
if ((Test-Path -LiteralPath $Target) -and -not (Test-Path -LiteralPath $Target -PathType Container)) {
  Fail "目標技能庫不是目錄：$Target"
}

# ---- 技能偵測 ---------------------------------------------------------------
$skillNames = @(Get-ChildItem -LiteralPath $Root -Directory -ErrorAction Stop |
  Where-Object { Test-Path -LiteralPath (Join-Path $_.FullName 'SKILL.md') } |
  ForEach-Object { $_.Name })
if ($skillNames.Count -eq 0) { Fail '根目錄下找不到任何含 SKILL.md 的技能目錄' }

# ---- 選取項目 ---------------------------------------------------------------
$names = @($Skills)
if ($names.Count -gt 0) {
  foreach ($n in $names) {
    if ($skillNames -notcontains $n) {
      Fail "不是可安裝的技能：$n（可安裝：$($skillNames -join '、')）"
    }
  }
  $selected = @($skillNames | Where-Object { $names -contains $_ })
} else {
  $selected = @($skillNames)
}

# ---- 主流程 -----------------------------------------------------------------
Write-Host "[資訊] 本倉庫：$Root"
Write-Host "[資訊] 目標技能庫：$Target"
if ($DryRun) { Write-Host '[資訊] dry-run：只預覽，不做任何修改' }

if ($Uninstall) {
  if ($names.Count -eq 0) {
    Invoke-UninstallAll $Target $RootFull
  } else {
    foreach ($s in $selected) {
      Remove-Named (Join-Path $Target $s) $RootFull $s
    }
  }
  Write-Host ("完成：移除 {0}、失敗 {1}" -f $script:removed, $script:failed)
  if ($script:failed -gt 0) { exit 1 }
  exit 0
}

Ensure-Dir $Target '目標技能庫'

if ($names.Count -eq 0) { Invoke-Prune $Target $RootFull $skillNames }

foreach ($s in $selected) {
  Install-OneSkill $s
}

Write-Host ("完成：新增 {0}、重指 {1}、已最新 {2}、備份 {3}、清除陳舊 {4}、失敗 {5}" -f `
  $script:created, $script:updated, $script:unchanged, $script:backed, $script:pruned, $script:failed)

if (-not $DryRun -and ($script:created + $script:updated + $script:backed) -gt 0) {
  Write-Host '提示：連結即時生效；若 agent 端有技能清單快取，重開 session 即可看到。'
}

if ($script:failed -gt 0) { exit 1 }
