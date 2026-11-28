param(
    [string]$GameManagedDir = ""
)

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
$modDir = Join-Path $PSScriptRoot "AIArena"
$bepCore = Join-Path $root "BepInEx\core"
$outDll = Join-Path $root "BepInEx\plugins\AIArena.dll"

if (-not $GameManagedDir) {
    $candidates = @(
        (Join-Path $root "UltimateChickenHorse_Data\Managed"),
        "C:\Program Files (x86)\Steam\steamapps\common\Ultimate Chicken Horse\UltimateChickenHorse_Data\Managed",
        "C:\Program Files\Steam\steamapps\common\Ultimate Chicken Horse\UltimateChickenHorse_Data\Managed"
    )
    foreach ($c in $candidates) {
        if (Test-Path (Join-Path $c "Assembly-CSharp.dll")) {
            $GameManagedDir = $c
            break
        }
    }
}
if (-not $GameManagedDir -or -not (Test-Path (Join-Path $GameManagedDir "Assembly-CSharp.dll"))) {
    throw "Could not find UltimateChickenHorse_Data\Managed\Assembly-CSharp.dll. Pass -GameManagedDir <path>."
}

$roslynCandidates = @(
    "C:\Program Files (x86)\Microsoft Visual Studio\2022\BuildTools\MSBuild\Current\Bin\Roslyn\csc.exe",
    "C:\Program Files\Microsoft Visual Studio\2022\Community\MSBuild\Current\Bin\Roslyn\csc.exe",
    "C:\Program Files\Microsoft Visual Studio\2022\Professional\MSBuild\Current\Bin\Roslyn\csc.exe",
    "C:\Program Files\Microsoft Visual Studio\2022\Enterprise\MSBuild\Current\Bin\Roslyn\csc.exe"
)
$csc = $roslynCandidates | Where-Object { Test-Path $_ } | Select-Object -First 1
if (-not $csc) {
    throw "Roslyn csc.exe not found. Install Visual Studio 2022 Build Tools or .NET SDK."
}

$refs = @(
    "$GameManagedDir\netstandard.dll",
    "$GameManagedDir\mscorlib.dll",
    "$GameManagedDir\System.dll",
    "$GameManagedDir\System.Core.dll",
    "$bepCore\BepInEx.dll",
    "$bepCore\0Harmony.dll",
    "$GameManagedDir\Assembly-CSharp.dll",
    "$GameManagedDir\UnityEngine.dll",
    "$GameManagedDir\UnityEngine.CoreModule.dll",
    "$GameManagedDir\UnityEngine.AnimationModule.dll",
    "$GameManagedDir\UnityEngine.VideoModule.dll",
    "$GameManagedDir\UnityEngine.UNETModule.dll",
    "$GameManagedDir\com.unity.multiplayer-hlapi.Runtime.dll",
    "$GameManagedDir\UnityEngine.ScreenCaptureModule.dll",
    "$GameManagedDir\UnityEngine.ImageConversionModule.dll",
    "$GameManagedDir\UnityEngine.UIModule.dll",
    "$GameManagedDir\UnityEngine.UI.dll",
    "$GameManagedDir\UnityEngine.Physics2DModule.dll",
    "$GameManagedDir\UnityEngine.JSONSerializeModule.dll",
    "$GameManagedDir\UnityEngine.IMGUIModule.dll",
    "$GameManagedDir\UnityEngine.InputLegacyModule.dll",
    "$GameManagedDir\UnityEngine.TextRenderingModule.dll"
)

$assetsRoot = Join-Path $root "素材"
$resources = @()
foreach ($f in (Get-ChildItem -Path $assetsRoot -Filter *.png -File)) {
    $resources += ,@($f.FullName, "AIArena.Reactions.$($f.Name)")
}
foreach ($f in (Get-ChildItem -Path (Join-Path $assetsRoot "ai-logos") -Filter *.png -File)) {
    if ($f.Name -eq "doubao-mascot-cut.png") { continue }
    $resources += ,@($f.FullName, "AIArena.Logos.$($f.Name)")
}
foreach ($dir in (Get-ChildItem -Path (Join-Path $assetsRoot "人物素材\Q版_表情包") -Directory)) {
    $avatar = Join-Path $dir.FullName "avatar.png"
    if (Test-Path $avatar) {
        $resources += ,@($avatar, "AIArena.Chibi.$($dir.Name)\avatar.png")
    }
}

$rsp = Join-Path $env:TEMP "aiarena_build.rsp"
$lines = @(
    "/nologo",
    "/target:library",
    "/optimize+",
    "/unsafe+",
    "/nostdlib+",
    "/langversion:latest",
    "/out:`"$outDll`""
)
foreach ($r in $refs) { $lines += "/r:`"$r`"" }
foreach ($res in $resources) { $lines += "/resource:`"$($res[0])`",`"$($res[1])`"" }
foreach ($src in (Get-ChildItem -Path $modDir -Filter *.cs -File | Sort-Object Name)) {
    $lines += "`"$($src.FullName)`""
}

[System.IO.File]::WriteAllLines($rsp, $lines, [System.Text.UTF8Encoding]::new($false))
Write-Host "Building AIArena.dll using $csc ($($resources.Count) embedded resources)..."
& $csc "@$rsp"
if ($LASTEXITCODE -ne 0) {
    throw "csc.exe failed with exit code $LASTEXITCODE"
}
$info = Get-Item $outDll
Write-Host "Built $($info.FullName) ($($info.Length) bytes)"
