@echo off
cd /d "%~dp0"
set "ARENA_ROOT=%~dp0"
set "ARENA_VIDEO_CODEC=auto"
set "SHIM_MCCOMPAT=0x800000001"
powershell -NoProfile -WindowStyle Hidden -Command "$exe=Join-Path $env:ARENA_ROOT 'UltimateChickenHorse.exe'; $reg='HKCU:\Software\Microsoft\DirectX\UserGpuPreferences'; try { New-Item -Path $reg -Force | Out-Null; if (Test-Path $exe) { Set-ItemProperty -Path $reg -Name $exe -Value 'GpuPreference=2;' } } catch {}; $arenaReady=$false; try { $null=Invoke-RestMethod -Uri 'http://127.0.0.1:28900/api/state' -TimeoutSec 2; $arenaReady=$true } catch {}; if (-not $arenaReady) { Start-Process -FilePath 'python' -ArgumentList 'tournament/orchestrator.py' -WorkingDirectory $env:ARENA_ROOT -WindowStyle Hidden }"
tasklist /FI "IMAGENAME eq UltimateChickenHorse.exe" | find /I "UltimateChickenHorse.exe" >nul
if errorlevel 1 (
    if exist "%~dp0BepInEx\plugins\AIArena.dll.new" move /Y "%~dp0BepInEx\plugins\AIArena.dll.new" "%~dp0BepInEx\plugins\AIArena.dll" >nul
    start "" "%~dp0UltimateChickenHorse.exe" -force-d3d11 -screen-fullscreen 0 -screen-width 1920 -screen-height 1080
)
ping -n 4 127.0.0.1 >nul
if /I "%~1"=="dashboard" start "" http://127.0.0.1:28900/
if /I "%~1"=="watch" start "" http://127.0.0.1:28900/watch
