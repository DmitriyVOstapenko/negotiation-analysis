@echo off
setlocal DisableDelayedExpansion
chcp 65001 >nul
set "NA_REPO=%~dp0"
set "NA_ARCH=%PROCESSOR_ARCHITECTURE%"
if defined PROCESSOR_ARCHITEW6432 set "NA_ARCH=%PROCESSOR_ARCHITEW6432%"
set "NA_CPU="
if /i "%NA_ARCH%"=="AMD64" (
    set "NA_CPU=x64"
    set "NA_HASH=901d82d083c706783583199a5f470700e3784f082e52a4d444b0ac070309bb56"
)
if /i "%NA_ARCH%"=="ARM64" (
    set "NA_CPU=arm64"
    set "NA_HASH=19581ca764cb336c021695630a2ae04a25ea31309b3ae4ae10d2714ee1251b26"
)
if not defined NA_CPU (
    echo Windows x64 or ARM64 is required.
    pause
    exit /b 1
)
if not exist "%NA_REPO%tools\build_windows.py" (
    echo Extract the entire GitHub ZIP before building.
    pause
    exit /b 1
)
echo Building the Windows installer...
"%SystemRoot%\System32\WindowsPowerShell\v1.0\powershell.exe" -NoLogo -NoProfile -NonInteractive -Command ^
  "$ErrorActionPreference = 'Stop';" ^
  "$vendor = Join-Path $env:NA_REPO 'vendor\cpython-3.14.9';" ^
  "foreach ($cpu in 'x64','arm64') { if (-not (Test-Path -LiteralPath (Join-Path $vendor ($cpu + '.zip')) -PathType Leaf)) { throw 'Extract the entire GitHub ZIP first.' } };" ^
  "$zip = Join-Path $vendor ($env:NA_CPU + '.zip');" ^
  "$sha = [Security.Cryptography.SHA256]::Create();" ^
  "try { $hash = [BitConverter]::ToString($sha.ComputeHash([IO.File]::ReadAllBytes($zip))).Replace('-', '') } finally { $sha.Dispose() };" ^
  "if ($hash -ne $env:NA_HASH) { throw 'CPython archive failed verification.' };" ^
  "$tempRoot = (Get-Item -LiteralPath ([IO.Path]::GetTempPath())).FullName;" ^
  "$tmp = Join-Path $tempRoot ('na-' + [Guid]::NewGuid().ToString('N'));" ^
  "$folder = New-Item -Path $tmp -ItemType Directory;" ^
  "try {" ^
  " Add-Type -AssemblyName System.IO.Compression.FileSystem;" ^
  " [IO.Compression.ZipFile]::ExtractToDirectory($zip, $tmp);" ^
  " & (Join-Path $tmp 'python.exe') -B -X utf8 (Join-Path $env:NA_REPO 'tools\build_windows.py');" ^
  " if ($LASTEXITCODE -ne 0) { throw 'Build failed.' }" ^
  "} finally {" ^
  " $item = Get-Item -LiteralPath $tmp;" ^
  " if ($item.FullName -eq $folder.FullName -and $item.Parent.FullName -eq $tempRoot.TrimEnd('\') -and !($item.Attributes -band [IO.FileAttributes]::ReparsePoint)) { Remove-Item -LiteralPath $item.FullName -Recurse -Force }" ^
  "}"
set "NA_RESULT=%ERRORLEVEL%"
if "%NA_RESULT%"=="0" echo Done. Open the dist folder and extract the Windows ZIP.
pause
exit /b %NA_RESULT%
