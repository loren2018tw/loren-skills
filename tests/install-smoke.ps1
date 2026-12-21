#Requires -Version 7.2
# Windows（pwsh 7.2+）生命週期 smoke：技能 junction 全量安裝 → 冪等 → 清除陳舊
# → 名稱選取 → 衝突保護（實體目錄／外來 junction）→ dry-run → 卸載 → 目標乾淨。
# 可本機執行；CI 亦會呼叫。
[CmdletBinding()]
param()

$ErrorActionPreference = 'Stop'
$root = [System.IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..'))
$tempRoot = [System.IO.Path]::GetTempPath()
$stamp = [guid]::NewGuid().ToString('N')
$base = Join-Path $tempRoot "loren-skills-smoke-$stamp"
$target = Join-Path $base 'skills'
$outside = Join-Path $base 'outside'
$script:fail = 0

function Ok([string]$Message) { Write-Host "[OK]   $Message" }
function Bad([string]$Message) { Write-Host "[FAIL] $Message" -ForegroundColor Red; $script:fail++ }

function Remove-TempTree([string]$Path) {
  $item = Get-Item -LiteralPath $Path -Force -ErrorAction SilentlyContinue
  if (-not $item) { return }
  if ($item.Attributes -band [System.IO.FileAttributes]::ReparsePoint) {
    if ($item.Attributes -band [System.IO.FileAttributes]::Directory) {
      & cmd.exe /c rmdir "$Path" | Out-Null
    } else {
      Remove-Item -LiteralPath $Path -Force -ErrorAction SilentlyContinue
    }
    return
  }
  if ($item.Attributes -band [System.IO.FileAttributes]::Directory) {
    Get-ChildItem -LiteralPath $Path -Force | ForEach-Object { Remove-TempTree $_.FullName }
    Remove-Item -LiteralPath $Path -Force -ErrorAction SilentlyContinue
  } else {
    Remove-Item -LiteralPath $Path -Force -ErrorAction SilentlyContinue
  }
}

function Invoke-Installer([hashtable]$Arguments) {
  $global:LASTEXITCODE = 0
  $output = & $installPs1 @Arguments 6>&1 | Out-String
  return [pscustomobject]@{ Code = $LASTEXITCODE; Output = $output }
}

function Test-LinkTarget([string]$Link, [string]$Src) {
  $item = Get-Item -LiteralPath $Link -Force -ErrorAction SilentlyContinue
  if (-not $item -or -not ($item.Attributes -band [System.IO.FileAttributes]::ReparsePoint)) {
    return $false
  }
  try {
    $resolved = [System.IO.Directory]::ResolveLinkTarget($Link, $false)
  } catch {
    return $false
  }
  return ($resolved -and ($resolved.FullName.TrimEnd('\', '/') -ieq $Src.TrimEnd('\', '/')))
}

function Check-Link([string]$Link, [string]$Src, [string]$Label) {
  if (Test-LinkTarget $Link $Src) { Ok "$Label 連結指向正確" }
  else { Bad "$Label 未建立連結或指向錯誤" }
}

function Check-NoLink([string]$Link, [string]$Label) {
  $item = Get-Item -LiteralPath $Link -Force -ErrorAction SilentlyContinue
  if (-not $item) { Ok "$Label 已移除"; return }
  if ($item.Attributes -band [System.IO.FileAttributes]::ReparsePoint) { Bad "$Label 仍存在" }
  else { Bad "$Label 變成實體項目" }
}

function Count-LinksIn([string]$Dir) {
  if (-not (Test-Path -LiteralPath $Dir -PathType Container)) { return 0 }
  $links = @(Get-ChildItem -LiteralPath $Dir -Force -ErrorAction SilentlyContinue |
    Where-Object { $_.Attributes -band [System.IO.FileAttributes]::ReparsePoint })
  return $links.Count
}

try {
  # ---- 0) install.ps1 具 UTF-8 BOM ----
  $bytes = [System.IO.File]::ReadAllBytes((Join-Path $root 'install.ps1'))
  if ($bytes.Length -ge 3 -and $bytes[0] -eq 0xEF -and $bytes[1] -eq 0xBB -and $bytes[2] -eq 0xBF) {
    Ok 'install.ps1 具 UTF-8 BOM'
  } else {
    Bad 'install.ps1 缺 UTF-8 BOM'
  }

  $installPs1 = Join-Path $root 'install.ps1'

  # ---- 1) 偵測技能與外來素材 ----
  $skills = @(Get-ChildItem -LiteralPath $root -Directory |
    Where-Object { Test-Path -LiteralPath (Join-Path $_.FullName 'SKILL.md') } |
    ForEach-Object { $_.Name })
  if ($skills.Count -gt 0) { Ok "偵測到 $($skills.Count) 個技能" } else { Bad '找不到任何技能'; throw '無法繼續' }

  New-Item -ItemType Directory -Path $target -Force | Out-Null
  New-Item -ItemType Directory -Path (Join-Path $target 'foreign-copy') -Force | Out-Null
  New-Item -ItemType Directory -Path $outside -Force | Out-Null
  Set-Content -LiteralPath (Join-Path $outside 'keep.txt') -Value 'outside'

  $foreignLink = Join-Path $target 'foreign-link'
  New-Item -ItemType Junction -Path $foreignLink -Target $outside | Out-Null

  # ---- 2) 全量安裝 ----
  $r = Invoke-Installer @{ Target = $target }
  if ($r.Code -ne 0) { Bad "全量安裝失敗：$($r.Output)"; throw '無法繼續' }

  foreach ($s in $skills) {
    Check-Link (Join-Path $target $s) (Join-Path $root $s) "技能 $s"
  }
  if ((Test-Path -LiteralPath (Join-Path $target 'foreign-copy')) -and (Test-LinkTarget $foreignLink $outside)) {
    Ok '外來項目未被動到'
  } else {
    Bad '外來項目被動到'
  }

  # ---- 3) 冪等 ----
  $r = Invoke-Installer @{ Target = $target }
  if ($r.Code -eq 0 -and $r.Output -match '新增 0' -and $r.Output -match '已最新') {
    Ok '第二次安裝冪等（新增 0、已最新）'
  } else {
    Bad "第二次安裝非冪等：$($r.Output)"
  }

  # ---- 4) 清除陳舊連結 ----
  $staleLink = Join-Path $target 'gone-skill'
  $staleTarget = Join-Path $root 'gone-skill'
  & cmd.exe /c mklink /J "$staleLink" "$staleTarget" | Out-Null
  if ($LASTEXITCODE -ne 0) { Bad '無法建立測試用陳舊 junction'; throw '無法繼續' }
  $r = Invoke-Installer @{ Target = $target }
  if ($r.Code -eq 0) { Ok '清除陳舊安裝成功' } else { Bad "清除陳舊安裝失敗：$($r.Output)" }
  Check-NoLink $staleLink '陳舊技能連結'
  Check-Link $foreignLink $outside '清除陳舊後的外來連結'

  # ---- 5) 指定名稱安裝與卸載 ----
  $targetNamed = Join-Path $base 'skills-named'
  $other = $skills | Where-Object { $_ -ne 'who-is-loren' } | Select-Object -First 1
  $r = Invoke-Installer @{ Target = $targetNamed; Skills = @('who-is-loren') }
  if ($r.Code -eq 0) { Ok '指定名稱安裝 who-is-loren 成功' } else { Bad "指定名稱安裝失敗：$($r.Output)" }
  Check-Link (Join-Path $targetNamed 'who-is-loren') (Join-Path $root 'who-is-loren') '指定名稱安裝 who-is-loren'
  if ($other) { Check-NoLink (Join-Path $targetNamed $other) "未指定的技能 $other" }
  $r = Invoke-Installer @{ Uninstall = $true; Target = $targetNamed; Skills = @('who-is-loren') }
  if ($r.Code -eq 0) { Ok '指定名稱卸載 who-is-loren 成功' } else { Bad "指定名稱卸載失敗：$($r.Output)" }
  Check-NoLink (Join-Path $targetNamed 'who-is-loren') '指定名稱卸載 who-is-loren'

  # ---- 6) 衝突保護：實體目錄與外來同名 junction ----
  $targetDir = Join-Path $base 'skills-conflict-dir'
  $dirItem = Join-Path $targetDir 'who-is-loren'
  New-Item -ItemType Directory -Path $dirItem -Force | Out-Null
  Set-Content -LiteralPath (Join-Path $dirItem 'keep.txt') -Value 'keep'
  $r = Invoke-Installer @{ Target = $targetDir; Skills = @('who-is-loren') }
  if ($r.Code -ne 0) { Ok '實體目錄被擋下' } else { Bad '實體目錄未被擋下' }
  $g = Get-Item -LiteralPath $dirItem -Force
  if ((-not ($g.Attributes -band [System.IO.FileAttributes]::ReparsePoint)) -and
      (Test-Path -LiteralPath (Join-Path $dirItem 'keep.txt'))) {
    Ok '無 -Force 時實體目錄內容保留'
  } else {
    Bad '無 -Force 時實體目錄被改動'
  }
  $r = Invoke-Installer @{ Target = $targetDir; Skills = @('who-is-loren'); Force = $true }
  if ($r.Code -eq 0) { Ok '-Force 安裝（實體目錄衝突）成功' } else { Bad "-Force 安裝失敗：$($r.Output)" }
  Check-Link $dirItem (Join-Path $root 'who-is-loren') '-Force 後技能連結（實體目錄衝突）'
  $bakDir = Get-ChildItem -LiteralPath $targetDir -Force -Filter 'who-is-loren.bak-*' | Select-Object -First 1
  if ($bakDir -and (-not ($bakDir.Attributes -band [System.IO.FileAttributes]::ReparsePoint)) -and
      (Test-Path -LiteralPath (Join-Path $bakDir.FullName 'keep.txt'))) {
    Ok '-Force 備份了原實體目錄'
  } else {
    Bad '-Force 未正確備份原實體目錄'
  }
  $null = Invoke-Installer @{ Uninstall = $true; Target = $targetDir }

  $targetLink = Join-Path $base 'skills-conflict-link'
  New-Item -ItemType Directory -Path $targetLink -Force | Out-Null
  $conflictLink = Join-Path $targetLink 'who-is-loren'
  New-Item -ItemType Junction -Path $conflictLink -Target $outside | Out-Null
  $r = Invoke-Installer @{ Target = $targetLink; Skills = @('who-is-loren') }
  if ($r.Code -ne 0) { Ok '外來同名 junction 被擋下' } else { Bad '外來同名 junction 未被擋下' }
  Check-Link $conflictLink $outside '無 -Force 時外來同名 junction 不變'
  $r = Invoke-Installer @{ Target = $targetLink; Skills = @('who-is-loren'); Force = $true }
  if ($r.Code -eq 0) { Ok '-Force 安裝（外來 junction 衝突）成功' } else { Bad "-Force 安裝失敗：$($r.Output)" }
  Check-Link $conflictLink (Join-Path $root 'who-is-loren') '-Force 後技能連結（外來 junction 衝突）'
  $bakLink = Get-ChildItem -LiteralPath $targetLink -Force -Filter 'who-is-loren.bak-*' | Select-Object -First 1
  if ($bakLink -and (Test-LinkTarget $bakLink.FullName $outside)) {
    Ok '-Force 備份了原外來 junction'
  } else {
    Bad '-Force 未正確備份原外來 junction'
  }
  $null = Invoke-Installer @{ Uninstall = $true; Target = $targetLink }

  # ---- 7) dry-run：只預覽，不建立目標目錄 ----
  $targetDry = Join-Path $base 'skills-dry'
  $r = Invoke-Installer @{ DryRun = $true; Target = $targetDry }
  if ($r.Code -eq 0 -and $r.Output -match '\[預覽\]') { Ok 'dry-run 有預覽輸出' } else { Bad "dry-run 輸出不符：$($r.Output)" }
  if (Test-Path -LiteralPath $targetDry) { Bad 'dry-run 建立了目標目錄' } else { Ok 'dry-run 未建立目標目錄' }

  # ---- 8) 全量卸載 ----
  $r = Invoke-Installer @{ Uninstall = $true; Target = $target }
  if ($r.Code -eq 0) { Ok '全量卸載成功' } else { Bad "全量卸載失敗：$($r.Output)" }
  foreach ($s in $skills) {
    Check-NoLink (Join-Path $target $s) "卸載後 $s"
  }
  if (Test-Path -LiteralPath (Join-Path $target 'foreign-copy')) { Ok '外來複本未被動到' } else { Bad '外來複本被刪' }
  Check-Link $foreignLink $outside '卸載後外來連結'
  $n = Count-LinksIn $target
  if ($n -eq 1) { Ok '卸載後目標僅剩 1 個外來連結' } else { Bad "卸載後連結數為 $n（預期 1）" }
}
finally {
  Remove-TempTree $base
}

if ($script:fail -eq 0) {
  Write-Host 'Windows smoke 全部通過'
} else {
  Write-Host "Windows smoke 失敗：$($script:fail) 項" -ForegroundColor Red
  exit 1
}
