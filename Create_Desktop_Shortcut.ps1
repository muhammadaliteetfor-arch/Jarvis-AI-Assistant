$baseDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$desktop = [Environment]::GetFolderPath("Desktop")
$lnkPath = Join-Path $desktop "JARVIS Command Center.lnk"
$target = Join-Path $baseDir "Launch_JARVIS.vbs"
$icon = Join-Path $baseDir "jarvis.ico"

$wsh = New-Object -ComObject WScript.Shell
$sc = $wsh.CreateShortcut($lnkPath)
$sc.TargetPath = "wscript.exe"
$sc.Arguments = "`"$target`""
$sc.WorkingDirectory = $baseDir
if (Test-Path $icon) { $sc.IconLocation = "$icon,0" }
$sc.Description = "Launch JARVIS Command Center"
$sc.Save()

Write-Host "Desktop shortcut created: $lnkPath"
