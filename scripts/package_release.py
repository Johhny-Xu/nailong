#!/usr/bin/env python3
"""Cross-platform release packager for Nailong (Ultimate Chicken Horse AI Arena).

Builds clean, zero-secret release archives for BOTH Windows and macOS:
  - dist/nailong-uch-windows.zip
  - dist/nailong-uch-macos.zip (bundles official BepInEx 5.4.23.2 macOS Doorstop loader + configured run_bepinex.sh)

Works identically on Windows, Linux (GitHub Codespaces), and macOS (GitHub Actions macos-latest).
"""
import argparse
import io
import os
from pathlib import Path
import stat
import sys
import urllib.request
import zipfile

ROOT = Path(__file__).resolve().parent.parent
DIST = ROOT / "dist"
BEPINEX_MAC_URL = "https://github.com/BepInEx/BepInEx/releases/download/v5.4.23.2/BepInEx_macos_x64_5.4.23.2.zip"

TOURNAMENT_EXCLUDE_NAMES = {
    ".mimo_key",
    "__pycache__",
    "voice_cache",
    ".DS_Store",
}
TOURNAMENT_EXCLUDE_EXTS = {".pyc", ".pyo", ".log"}


def iter_clean_tournament_files():
    tdir = ROOT / "tournament"
    for p in sorted(tdir.rglob("*")):
        if not p.is_file():
            continue
        rel = p.relative_to(tdir)
        if any(part in TOURNAMENT_EXCLUDE_NAMES for part in rel.parts):
            continue
        if p.suffix.lower() in TOURNAMENT_EXCLUDE_EXTS:
            continue
        if p.name.endswith("_raw.wav"):
            continue
        yield p, Path("tournament") / rel


def write_zip_file(zf: zipfile.ZipFile, src: Path, arcname: str, executable: bool = False):
    arc = str(arcname).replace("\\", "/")
    data = src.read_bytes()
    # Normalize CRLF -> LF for shell scripts so macOS/Linux bash never chokes on \r!
    if arc.endswith((".sh", ".command")):
        data = data.replace(b"\r\n", b"\n")
        executable = True
    zi = zipfile.ZipInfo(arc)
    zi.compress_type = zipfile.ZIP_DEFLATED
    mode = 0o100755 if executable else 0o100644
    zi.external_attr = (mode & 0xFFFF) << 16
    zf.writestr(zi, data)


def write_zip_bytes(zf: zipfile.ZipFile, data: bytes, arcname: str, executable: bool = False):
    arc = str(arcname).replace("\\", "/")
    zi = zipfile.ZipInfo(arc)
    zi.compress_type = zipfile.ZIP_DEFLATED
    mode = 0o100755 if executable else 0o100644
    zi.external_attr = (mode & 0xFFFF) << 16
    zf.writestr(zi, data)


def ensure_plugin_dll() -> Path:
    dll = ROOT / "BepInEx" / "plugins" / "AIArena.dll"
    if not dll.is_file():
        raise FileNotFoundError(f"Missing compiled plugin: {dll}")
    return dll


def fetch_bepinex_mac_zip(cache_dir: Path) -> Path:
    cache_dir.mkdir(parents=True, exist_ok=True)
    cached = cache_dir / "BepInEx_macos_x64_5.4.23.2.zip"
    if cached.is_file() and cached.stat().st_size > 100_000:
        return cached
    print(f"Downloading official BepInEx macOS loader: {BEPINEX_MAC_URL}")
    req = urllib.request.Request(BEPINEX_MAC_URL, headers={"User-Agent": "nailong-release-packager"})
    with urllib.request.urlopen(req, timeout=60) as resp:
        cached.write_bytes(resp.read())
    return cached


def package_windows(out_zip: Path):
    dll = ensure_plugin_dll()
    out_zip.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(out_zip, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        # Doorstop & launcher
        for f in ("winhttp.dll", "doorstop_config.ini", "启动赛场.bat", "README.md"):
            fp = ROOT / f
            if fp.is_file():
                write_zip_file(zf, fp, f)
        # BepInEx core + config + plugin
        for sub in ("core", "config"):
            sdir = ROOT / "BepInEx" / sub
            if sdir.is_dir():
                for p in sorted(sdir.rglob("*")):
                    if p.is_file():
                        write_zip_file(zf, p, str(Path("BepInEx") / sub / p.relative_to(sdir)))
        write_zip_file(zf, dll, "BepInEx/plugins/AIArena.dll")
        # Clean tournament backend
        for p, rel in iter_clean_tournament_files():
            write_zip_file(zf, p, str(rel))
    print(f"[PACK] Windows release ready: {out_zip} ({out_zip.stat().st_size / (1024*1024):.2f} MB)")


def package_macos(out_zip: Path, cache_dir: Path):
    dll = ensure_plugin_dll()
    mac_bep_zip = fetch_bepinex_mac_zip(cache_dir)
    out_zip.parent.mkdir(parents=True, exist_ok=True)

    with zipfile.ZipFile(out_zip, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        # 1. Embed official BepInEx 5.4.23.2 macOS core + libdoorstop.dylib + pre-configured run_bepinex.sh!
        with zipfile.ZipFile(mac_bep_zip, "r") as bzf:
            for info in bzf.infolist():
                if info.is_dir():
                    continue
                arc = info.filename.lstrip("./")
                raw = bzf.read(info.filename)
                exe = False
                if arc == "run_bepinex.sh":
                    txt = raw.decode("utf-8", errors="replace").replace("\r\n", "\n")
                    lines = []
                    for line in txt.splitlines():
                        if line.startswith("executable_name="):
                            lines.append('executable_name="UltimateChickenHorse.app"')
                        else:
                            lines.append(line)
                    raw = ("\n".join(lines) + "\n").encode("utf-8")
                    exe = True
                elif arc.endswith(".dylib") or arc.endswith(".sh"):
                    exe = True
                write_zip_bytes(zf, raw, arc, executable=exe)

        # 2. BepInEx config + compiled cross-platform AIArena.dll
        cfg = ROOT / "BepInEx" / "config" / "BepInEx.cfg"
        if cfg.is_file():
            write_zip_file(zf, cfg, "BepInEx/config/BepInEx.cfg")
        write_zip_file(zf, dll, "BepInEx/plugins/AIArena.dll")

        # 3. macOS one-click installer & launchers + README
        for script_name in ("install_mac.sh", "start_arena_mac.sh", "start_arena_mac.command"):
            sp = ROOT / "scripts" / script_name
            write_zip_file(zf, sp, script_name, executable=True)
        readme = ROOT / "README.md"
        if readme.is_file():
            write_zip_file(zf, readme, "README.md")

        # 4. Clean macOS-compatible tournament backend
        for p, rel in iter_clean_tournament_files():
            write_zip_file(zf, p, str(rel))

    # Sanity-verify the macOS archive right after building!
    with zipfile.ZipFile(out_zip, "r") as check:
        names = set(check.namelist())
        required = {
            "run_bepinex.sh",
            "BepInEx/plugins/AIArena.dll",
            "install_mac.sh",
            "start_arena_mac.sh",
            "start_arena_mac.command",
            "tournament/orchestrator.py",
            "tournament/config.json",
        }
        missing = required - names
        if missing:
            raise RuntimeError(f"macOS archive missing required files: {sorted(missing)}")
        if not any(n.endswith(".dylib") for n in names):
            raise RuntimeError("macOS archive missing Doorstop .dylib!")
        if any(".mimo_key" in n or "voice_cache/" in n for n in names):
            raise RuntimeError("SECURITY FAIL: sensitive or cache file leaked into archive!")
        rb = check.read("run_bepinex.sh").decode("utf-8")
        if 'executable_name="UltimateChickenHorse.app"' not in rb:
            raise RuntimeError("run_bepinex.sh was not configured for UltimateChickenHorse.app!")
        if "\r" in rb or "\r" in check.read("install_mac.sh").decode("utf-8"):
            raise RuntimeError("CRLF detected in macOS shell script!")
    print(f"[PACK] macOS release ready & verified: {out_zip} ({out_zip.stat().st_size / (1024*1024):.2f} MB)")


def main():
    ap = argparse.ArgumentParser(description="Package Nailong UCH AI Arena for Windows and macOS")
    ap.add_argument("--platform", choices=["all", "windows", "macos"], default="all")
    ap.add_argument("--out-dir", default=str(DIST))
    args = ap.parse_args()

    out_dir = Path(args.out_dir)
    cache_dir = out_dir / "_cache"
    if args.platform in ("all", "windows"):
        package_windows(out_dir / "nailong-uch-windows.zip")
    if args.platform in ("all", "macos"):
        package_macos(out_dir / "nailong-uch-macos.zip", cache_dir)


if __name__ == "__main__":
    main()
