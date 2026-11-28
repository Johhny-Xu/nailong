"""Windows 11 Virtual Desktop manager for isolating Ultimate Chicken Horse.

Uses official public IVirtualDesktopManager (CLSID {AA509086-5CA9-4C25-8F95-589D3C07B48A})
plus Win11 24H2/25H2/26H2 IVirtualDesktopManagerInternal ({53F5CA0B-158F-4124-900C-057158060B27})
and IApplicationViewCollection ({1841C6D7-4F9D-42C0-AF41-874710DEC3A1}) so the game can be
placed on a dedicated named virtual desktop ("超级鸡马") completely silently without stealing
focus or switching away from the user's active desktop.
"""

from __future__ import annotations

import ctypes
import json
import os
import sys
import urllib.request
import uuid

DEFAULT_GAME_DESKTOP_NAME = "超级鸡马"

if os.name == "nt":
    from ctypes import wintypes
    import winreg

    class _GUID(ctypes.Structure):
        _fields_ = [
            ("Data1", wintypes.DWORD),
            ("Data2", wintypes.WORD),
            ("Data3", wintypes.WORD),
            ("Data4", ctypes.c_ubyte * 8),
        ]

        @classmethod
        def from_uuid(cls, u: uuid.UUID) -> "_GUID":
            return cls.from_buffer_copy(u.bytes_le)

        def to_uuid(self) -> uuid.UUID:
            return uuid.UUID(bytes_le=bytes(self))
else:
    wintypes = None
    _GUID = None


_CLSID_VDM = uuid.UUID("{AA509086-5CA9-4C25-8F95-589D3C07B48A}")
_IID_VDM = uuid.UUID("{A5CD92FF-29BE-454C-8D04-D82879FB3F1B}")
_CLSID_IMMERSIVE_SHELL = uuid.UUID("{C2F03A33-21F5-47FA-B4BB-156362A2F239}")
_IID_SERVICE_PROVIDER = uuid.UUID("{6D5140C1-7436-11CE-8034-00AA006009FA}")
_CLSID_VDMI = uuid.UUID("{C5E0CDCA-7B6E-41B2-9FC4-D93975CC467B}")
_IID_VDMI_24H2 = uuid.UUID("{53F5CA0B-158F-4124-900C-057158060B27}")
_IID_IVD_24H2 = uuid.UUID("{3F07F4BE-B107-441A-AF0F-39D82529072C}")
_IID_APP_VIEW_COLL = uuid.UUID("{1841C6D7-4F9D-42C0-AF41-874710DEC3A1}")
_IID_OBJECT_ARRAY = uuid.UUID("{92CA9DCD-5622-4BBA-A805-5E9F541BD8C9}")

_VD_REG_PATH = r"Software\Microsoft\Windows\CurrentVersion\Explorer\VirtualDesktops"


def _vtbl(ptr: ctypes.c_void_p):
    return ctypes.cast(
        ctypes.cast(ptr, ctypes.POINTER(ctypes.c_void_p)).contents,
        ctypes.POINTER(ctypes.c_void_p),
    )


def _com_release(ptr: ctypes.c_void_p) -> None:
    if ptr and ptr.value:
        try:
            vt = _vtbl(ptr)
            rel = ctypes.WINFUNCTYPE(ctypes.c_ulong, ctypes.c_void_p)(vt[2])
            rel(ptr)
        except Exception:
            pass


def _hstring_to_str(hstr: ctypes.c_void_p) -> str:
    if not hstr or not hstr.value:
        return ""
    combase = ctypes.windll.combase
    combase.WindowsGetStringRawBuffer.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint32)]
    combase.WindowsGetStringRawBuffer.restype = ctypes.c_wchar_p
    combase.WindowsDeleteString.argtypes = [ctypes.c_void_p]
    combase.WindowsDeleteString.restype = ctypes.c_long
    ln = ctypes.c_uint32(0)
    raw = combase.WindowsGetStringRawBuffer(hstr, ctypes.byref(ln))
    result = raw or ""
    combase.WindowsDeleteString(hstr)
    return result


def _create_hstring(text: str) -> ctypes.c_void_p:
    combase = ctypes.windll.combase
    combase.WindowsCreateString.argtypes = [ctypes.c_wchar_p, ctypes.c_uint32, ctypes.POINTER(ctypes.c_void_p)]
    combase.WindowsCreateString.restype = ctypes.c_long
    hstr = ctypes.c_void_p()
    hr = combase.WindowsCreateString(text, len(text), ctypes.byref(hstr))
    if hr != 0:
        raise OSError(f"WindowsCreateString failed: 0x{hr & 0xFFFFFFFF:08X}")
    return hstr


def _delete_hstring(hstr: ctypes.c_void_p) -> None:
    if hstr and hstr.value:
        combase = ctypes.windll.combase
        combase.WindowsDeleteString.argtypes = [ctypes.c_void_p]
        combase.WindowsDeleteString.restype = ctypes.c_long
        combase.WindowsDeleteString(hstr)


class _ComContext:
    def __init__(self) -> None:
        self.ole32 = ctypes.windll.ole32
        self.ole32.CoInitialize(None)
        self.p_vdm = ctypes.c_void_p()
        self.p_sp = ctypes.c_void_p()
        self.p_vdmi = ctypes.c_void_p()
        self.p_avc = ctypes.c_void_p()

        self.ole32.CoCreateInstance(
            ctypes.byref(_GUID.from_uuid(_CLSID_VDM)),
            None,
            1,  # CLSCTX_INPROC_SERVER
            ctypes.byref(_GUID.from_uuid(_IID_VDM)),
            ctypes.byref(self.p_vdm),
        )
        hr_sp = self.ole32.CoCreateInstance(
            ctypes.byref(_GUID.from_uuid(_CLSID_IMMERSIVE_SHELL)),
            None,
            4,  # CLSCTX_LOCAL_SERVER
            ctypes.byref(_GUID.from_uuid(_IID_SERVICE_PROVIDER)),
            ctypes.byref(self.p_sp),
        )
        if hr_sp == 0 and self.p_sp.value:
            sp_vt = _vtbl(self.p_sp)
            query_service = ctypes.WINFUNCTYPE(
                ctypes.c_long,
                ctypes.c_void_p,
                ctypes.POINTER(_GUID),
                ctypes.POINTER(_GUID),
                ctypes.POINTER(ctypes.c_void_p),
            )(sp_vt[3])
            query_service(
                self.p_sp,
                ctypes.byref(_GUID.from_uuid(_CLSID_VDMI)),
                ctypes.byref(_GUID.from_uuid(_IID_VDMI_24H2)),
                ctypes.byref(self.p_vdmi),
            )
            query_service(
                self.p_sp,
                ctypes.byref(_GUID.from_uuid(_IID_APP_VIEW_COLL)),
                ctypes.byref(_GUID.from_uuid(_IID_APP_VIEW_COLL)),
                ctypes.byref(self.p_avc),
            )

    def close(self) -> None:
        _com_release(self.p_avc)
        _com_release(self.p_vdmi)
        _com_release(self.p_sp)
        _com_release(self.p_vdm)

    def __enter__(self) -> "_ComContext":
        return self

    def __exit__(self, *args) -> None:
        self.close()


def _ivd_get_id(p_ivd: ctypes.c_void_p) -> uuid.UUID:
    vt = _vtbl(p_ivd)
    fn = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, ctypes.POINTER(_GUID))(vt[4])
    g = _GUID()
    hr = fn(p_ivd, ctypes.byref(g))
    if hr != 0:
        raise OSError(f"IVirtualDesktop::GetID failed: 0x{hr & 0xFFFFFFFF:08X}")
    return g.to_uuid()


def _ivd_get_name(p_ivd: ctypes.c_void_p) -> str:
    vt = _vtbl(p_ivd)
    fn = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p))(vt[5])
    hstr = ctypes.c_void_p()
    hr = fn(p_ivd, ctypes.byref(hstr))
    if hr != 0:
        return ""
    return _hstring_to_str(hstr)


def _reg_read_desktops() -> tuple[list[dict], str]:
    desktops: list[dict] = []
    cur_str = ""
    if os.name != "nt":
        return desktops, cur_str
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _VD_REG_PATH) as k:
            ids_raw, _ = winreg.QueryValueEx(k, "VirtualDesktopIDs")
            try:
                cur_raw, _ = winreg.QueryValueEx(k, "CurrentVirtualDesktop")
                cur_str = str(uuid.UUID(bytes_le=cur_raw))
            except OSError:
                pass
            for idx, off in enumerate(range(0, len(ids_raw), 16)):
                g = uuid.UUID(bytes_le=ids_raw[off : off + 16])
                name = ""
                try:
                    with winreg.OpenKey(k, f"Desktops\\{{{str(g).upper()}}}") as dk:
                        name, _ = winreg.QueryValueEx(dk, "Name")
                except OSError:
                    pass
                desktops.append(
                    {
                        "index": idx + 1,
                        "guid": str(g),
                        "name": name or "",
                        "current": str(g).lower() == cur_str.lower(),
                    }
                )
    except OSError:
        pass
    return desktops, cur_str


def _reg_write_desktop_name(desk_guid: uuid.UUID, name: str) -> None:
    if os.name != "nt":
        return
    try:
        sub = f"{_VD_REG_PATH}\\Desktops\\{{{str(desk_guid).upper()}}}"
        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, sub) as dk:
            winreg.SetValueEx(dk, "Name", 0, winreg.REG_SZ, name)
    except OSError:
        pass


def list_desktops() -> list[dict]:
    """List all Win11 virtual desktops with index (1-based), guid, name, and current flag."""
    if os.name != "nt":
        return []
    reg_list, reg_cur = _reg_read_desktops()
    try:
        with _ComContext() as ctx:
            if not ctx.p_vdmi.value:
                return reg_list
            vt = _vtbl(ctx.p_vdmi)
            get_cur = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p))(vt[6])
            p_cur = ctypes.c_void_p()
            cur_guid = ""
            if get_cur(ctx.p_vdmi, ctypes.byref(p_cur)) == 0 and p_cur.value:
                try:
                    cur_guid = str(_ivd_get_id(p_cur))
                finally:
                    _com_release(p_cur)

            get_desks = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p))(vt[7])
            p_arr = ctypes.c_void_p()
            if get_desks(ctx.p_vdmi, ctypes.byref(p_arr)) != 0 or not p_arr.value:
                return reg_list
            try:
                arr_vt = _vtbl(p_arr)
                get_count = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint32))(arr_vt[3])
                get_at = ctypes.WINFUNCTYPE(
                    ctypes.c_long,
                    ctypes.c_void_p,
                    ctypes.c_uint32,
                    ctypes.POINTER(_GUID),
                    ctypes.POINTER(ctypes.c_void_p),
                )(arr_vt[4])
                cnt = ctypes.c_uint32(0)
                if get_count(p_arr, ctypes.byref(cnt)) != 0:
                    return reg_list
                reg_names = {d["guid"].lower(): d["name"] for d in reg_list}
                out: list[dict] = []
                iid_ivd = _GUID.from_uuid(_IID_IVD_24H2)
                for i in range(cnt.value):
                    p_d = ctypes.c_void_p()
                    if get_at(p_arr, i, ctypes.byref(iid_ivd), ctypes.byref(p_d)) == 0 and p_d.value:
                        try:
                            gid = str(_ivd_get_id(p_d))
                            nm = _ivd_get_name(p_d) or reg_names.get(gid.lower(), "")
                            out.append(
                                {
                                    "index": i + 1,
                                    "guid": gid,
                                    "name": nm,
                                    "current": gid.lower() == (cur_guid or reg_cur).lower(),
                                }
                            )
                        finally:
                            _com_release(p_d)
                return out or reg_list
            finally:
                _com_release(p_arr)
    except Exception:
        return reg_list


def ensure_desktop(name: str = DEFAULT_GAME_DESKTOP_NAME) -> dict:
    """Return existing virtual desktop matching `name`, or silently create and name one.

    Never switches away from the user's current active desktop.
    """
    if os.name != "nt":
        return {"ok": False, "error": "Windows only"}
    existing = list_desktops()
    cur_before = next((d for d in existing if d["current"]), None)
    for d in existing:
        if d["name"] == name:
            return {
                "ok": True,
                "created": False,
                "desktop": d,
                "currentDesktop": cur_before,
            }
    with _ComContext() as ctx:
        if not ctx.p_vdmi.value:
            return {"ok": False, "error": "IVirtualDesktopManagerInternal unavailable on this Windows build"}
        vt = _vtbl(ctx.p_vdmi)
        # Remember user's current desktop pointer so we guarantee we never steal focus.
        get_cur = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p))(vt[6])
        p_orig = ctypes.c_void_p()
        orig_guid = None
        if get_cur(ctx.p_vdmi, ctypes.byref(p_orig)) == 0 and p_orig.value:
            orig_guid = _ivd_get_id(p_orig)
        try:
            create_fn = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p))(vt[11])
            p_new = ctypes.c_void_p()
            hr = create_fn(ctx.p_vdmi, ctypes.byref(p_new))
            if hr != 0 or not p_new.value:
                return {"ok": False, "error": f"CreateDesktop failed: 0x{hr & 0xFFFFFFFF:08X}"}
            try:
                new_guid = _ivd_get_id(p_new)
                # Set name via COM (immediate Win+Tab UI reflection) and persist in registry.
                set_name_fn = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p)(vt[16])
                hstr = _create_hstring(name)
                try:
                    set_name_fn(ctx.p_vdmi, p_new, hstr)
                finally:
                    _delete_hstring(hstr)
                _reg_write_desktop_name(new_guid, name)

                # Guard: if Windows ever switched active desktop, restore user's original immediately.
                p_after = ctypes.c_void_p()
                if get_cur(ctx.p_vdmi, ctypes.byref(p_after)) == 0 and p_after.value:
                    try:
                        after_guid = _ivd_get_id(p_after)
                        if orig_guid and after_guid != orig_guid and p_orig.value:
                            switch_fn = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, ctypes.c_void_p)(vt[9])
                            switch_fn(ctx.p_vdmi, p_orig)
                    finally:
                        _com_release(p_after)
            finally:
                _com_release(p_new)
        finally:
            _com_release(p_orig)

    updated = list_desktops()
    target = next((d for d in updated if d["name"] == name), None)
    cur_after = next((d for d in updated if d["current"]), None)
    return {
        "ok": target is not None,
        "created": True,
        "desktop": target,
        "currentDesktop": cur_after,
    }


def get_window_desktop_id(hwnd: int) -> str | None:
    """Return the GUID string of the virtual desktop hosting `hwnd`, via official IVirtualDesktopManager."""
    if os.name != "nt" or not hwnd:
        return None
    with _ComContext() as ctx:
        if not ctx.p_vdm.value:
            return None
        vt = _vtbl(ctx.p_vdm)
        fn = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, wintypes.HWND, ctypes.POINTER(_GUID))(vt[4])
        g = _GUID()
        hr = fn(ctx.p_vdm, wintypes.HWND(hwnd), ctypes.byref(g))
        if hr != 0:
            return None
        return str(g.to_uuid())


def is_window_on_current_desktop(hwnd: int) -> bool | None:
    if os.name != "nt" or not hwnd:
        return None
    with _ComContext() as ctx:
        if not ctx.p_vdm.value:
            return None
        vt = _vtbl(ctx.p_vdm)
        fn = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, wintypes.HWND, ctypes.POINTER(wintypes.BOOL))(vt[3])
        res = wintypes.BOOL(0)
        hr = fn(ctx.p_vdm, wintypes.HWND(hwnd), ctypes.byref(res))
        if hr != 0:
            return None
        return bool(res.value)


def move_window_to_desktop(hwnd: int, desktop_guid: str) -> dict:
    """Move `hwnd` to `desktop_guid`.

    Tries official IVirtualDesktopManager::MoveWindowToDesktop first (succeeds for
    same-process windows), then falls back to IApplicationViewCollection::GetViewForHwnd
    + IVirtualDesktopManagerInternal::MoveViewToDesktop for cross-process windows.
    """
    if os.name != "nt" or not hwnd:
        return {"ok": False, "error": "invalid hwnd or non-Windows"}
    target_u = uuid.UUID(desktop_guid)
    with _ComContext() as ctx:
        if ctx.p_vdm.value:
            vt = _vtbl(ctx.p_vdm)
            move_pub = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, wintypes.HWND, ctypes.POINTER(_GUID))(vt[5])
            g = _GUID.from_uuid(target_u)
            hr = move_pub(ctx.p_vdm, wintypes.HWND(hwnd), ctypes.byref(g))
            if hr == 0:
                return {"ok": True, "method": "IVirtualDesktopManager"}
        if ctx.p_vdmi.value and ctx.p_avc.value:
            vdmi_vt = _vtbl(ctx.p_vdmi)
            avc_vt = _vtbl(ctx.p_avc)
            find_fn = ctypes.WINFUNCTYPE(
                ctypes.c_long, ctypes.c_void_p, ctypes.POINTER(_GUID), ctypes.POINTER(ctypes.c_void_p)
            )(vdmi_vt[14])
            p_desk = ctypes.c_void_p()
            g = _GUID.from_uuid(target_u)
            hr_f = find_fn(ctx.p_vdmi, ctypes.byref(g), ctypes.byref(p_desk))
            if hr_f != 0 or not p_desk.value:
                return {"ok": False, "error": f"FindDesktop failed: 0x{hr_f & 0xFFFFFFFF:08X}"}
            try:
                # IApplicationViewCollection::GetViewForHwnd is vtable slot 6
                get_view = ctypes.WINFUNCTYPE(
                    ctypes.c_long, ctypes.c_void_p, wintypes.HWND, ctypes.POINTER(ctypes.c_void_p)
                )(avc_vt[6])
                p_view = ctypes.c_void_p()
                hr_v = get_view(ctx.p_avc, wintypes.HWND(hwnd), ctypes.byref(p_view))
                if hr_v != 0 or not p_view.value:
                    return {"ok": False, "error": f"GetViewForHwnd failed: 0x{hr_v & 0xFFFFFFFF:08X}"}
                try:
                    move_int = ctypes.WINFUNCTYPE(
                        ctypes.c_long, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p
                    )(vdmi_vt[4])
                    hr_m = move_int(ctx.p_vdmi, p_view, p_desk)
                    if hr_m == 0:
                        return {"ok": True, "method": "IVirtualDesktopManagerInternal"}
                    return {"ok": False, "error": f"MoveViewToDesktop failed: 0x{hr_m & 0xFFFFFFFF:08X}"}
                finally:
                    _com_release(p_view)
            finally:
                _com_release(p_desk)
    return {"ok": False, "error": "VirtualDesktop COM interfaces unavailable"}


def find_game_hwnd(game_api: str = "http://127.0.0.1:28850") -> int:
    """Locate Ultimate Chicken Horse HWND via mod /window API or FindWindowW fallback."""
    if game_api:
        try:
            with urllib.request.urlopen(game_api.rstrip("/") + "/window", timeout=2) as resp:
                data = json.load(resp)
                dec = int(data.get("hwndDec") or 0)
                if dec:
                    return dec
        except Exception:
            pass
    if os.name == "nt":
        user32 = ctypes.windll.user32
        hwnd = user32.FindWindowW("UnityWndClass", "Ultimate Chicken Horse")
        if hwnd:
            return int(hwnd)
        hwnd = user32.FindWindowW(None, "Ultimate Chicken Horse")
        if hwnd:
            return int(hwnd)
    return 0


def ensure_game_on_desktop(
    name: str = DEFAULT_GAME_DESKTOP_NAME,
    hwnd: int | None = None,
    game_api: str = "http://127.0.0.1:28850",
) -> dict:
    """Ensure the dedicated virtual desktop exists and UCH lives on it without touching user's active desktop."""
    if os.name != "nt":
        return {"ok": False, "error": "Windows only"}
    ensured = ensure_desktop(name)
    if not ensured.get("ok") or not ensured.get("desktop"):
        return {"ok": False, "error": ensured.get("error") or "failed to ensure desktop"}
    target_desk = ensured["desktop"]
    target_guid = target_desk["guid"]
    cur_before = ensured.get("currentDesktop") or {}
    game_hwnd = int(hwnd) if hwnd else find_game_hwnd(game_api=game_api)
    if not game_hwnd:
        return {
            "ok": False,
            "error": "game window not found",
            "desktop": target_desk,
            "currentDesktop": cur_before,
        }

    before_win_guid = get_window_desktop_id(game_hwnd)
    moved = False
    move_method = "already_on_target"
    if not before_win_guid or before_win_guid.lower() != target_guid.lower():
        # Prefer in-process official IVirtualDesktopManager via mod endpoint if supported
        moved_via_mod = False
        if game_api:
            try:
                req = urllib.request.Request(
                    game_api.rstrip("/") + "/window?desktop=" + target_guid,
                    method="GET",
                )
                with urllib.request.urlopen(req, timeout=3) as resp:
                    res = json.load(resp)
                    if res.get("movedDesktop") and str(res.get("virtualDesktopGuid") or "").lower() == target_guid.lower():
                        moved_via_mod = True
                        moved = True
                        move_method = "mod_IVirtualDesktopManager"
            except Exception:
                pass
        if not moved_via_mod:
            res = move_window_to_desktop(game_hwnd, target_guid)
            if not res.get("ok"):
                return {
                    "ok": False,
                    "error": res.get("error") or "move failed",
                    "hwnd": game_hwnd,
                    "desktop": target_desk,
                    "currentDesktop": cur_before,
                }
            moved = True
            move_method = res.get("method", "com")

    after_win_guid = get_window_desktop_id(game_hwnd)
    desktops_after = list_desktops()
    cur_after = next((d for d in desktops_after if d["current"]), {})
    return {
        "ok": bool(after_win_guid and after_win_guid.lower() == target_guid.lower()),
        "desktopName": name,
        "desktopGuid": target_guid,
        "desktopIndex": target_desk["index"],
        "created": bool(ensured.get("created")),
        "hwnd": game_hwnd,
        "moved": moved,
        "moveMethod": move_method,
        "windowDesktopGuid": after_win_guid,
        "currentDesktopGuid": cur_after.get("guid"),
        "currentDesktopIndex": cur_after.get("index"),
        "userDesktopUnchanged": cur_before.get("guid") == cur_after.get("guid"),
        "onCurrentDesktop": is_window_on_current_desktop(game_hwnd),
    }


def ensure_game_on_current_desktop(
    hwnd: int | None = None,
    game_api: str = "http://127.0.0.1:28850",
    focus: bool = True,
) -> dict:
    """Bring UCH onto the user's current active desktop (used when a human joins co-play)."""
    if os.name != "nt":
        return {"ok": False, "error": "Windows only"}
    desks = list_desktops()
    cur = next((d for d in desks if d.get("current")), None)
    if not cur:
        return {"ok": False, "error": "current desktop not found"}
    target_guid = cur["guid"]
    game_hwnd = int(hwnd) if hwnd else find_game_hwnd(game_api=game_api)
    if not game_hwnd:
        return {"ok": False, "error": "game window not found", "currentDesktop": cur}

    before_guid = get_window_desktop_id(game_hwnd)
    moved = False
    if not before_guid or before_guid.lower() != target_guid.lower():
        if game_api:
            try:
                q = f"/window?desktop={target_guid}&restore=1" + ("&focus=1" if focus else "")
                with urllib.request.urlopen(game_api.rstrip("/") + q, timeout=3) as resp:
                    res = json.load(resp)
                    moved = bool(res.get("movedDesktop"))
            except Exception:
                pass
        if not moved:
            res = move_window_to_desktop(game_hwnd, target_guid)
            moved = bool(res.get("ok"))
    elif focus and game_api:
        try:
            with urllib.request.urlopen(game_api.rstrip("/") + "/window?restore=1&focus=1", timeout=3):
                pass
        except Exception:
            pass

    after_guid = get_window_desktop_id(game_hwnd)
    return {
        "ok": bool(after_guid and after_guid.lower() == target_guid.lower()),
        "hwnd": game_hwnd,
        "moved": moved,
        "windowDesktopGuid": after_guid,
        "currentDesktopGuid": target_guid,
        "currentDesktopIndex": cur.get("index"),
        "onCurrentDesktop": is_window_on_current_desktop(game_hwnd),
    }


def _cli() -> int:
    cmd = sys.argv[1] if len(sys.argv) > 1 else "status"
    name = sys.argv[2] if len(sys.argv) > 2 else DEFAULT_GAME_DESKTOP_NAME
    if cmd == "list":
        print(json.dumps(list_desktops(), ensure_ascii=False, indent=2))
        return 0
    if cmd == "ensure":
        print(json.dumps(ensure_game_on_desktop(name=name), ensure_ascii=False, indent=2))
        return 0
    hwnd = find_game_hwnd()
    desks = list_desktops()
    win_guid = get_window_desktop_id(hwnd) if hwnd else None
    win_desk = next((d for d in desks if win_guid and d["guid"].lower() == win_guid.lower()), None)
    print(
        json.dumps(
            {
                "desktops": desks,
                "gameHwnd": hwnd,
                "gameDesktop": win_desk,
                "gameOnCurrentDesktop": is_window_on_current_desktop(hwnd) if hwnd else None,
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(_cli())
