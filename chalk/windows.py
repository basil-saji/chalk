import ctypes
from ctypes import wintypes
import os


user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
dwmapi = ctypes.WinDLL("dwmapi")
kernel32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
kernel32.OpenProcess.restype = wintypes.HANDLE
kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
kernel32.QueryFullProcessImageNameW.argtypes = (wintypes.HANDLE, wintypes.DWORD,
                                               wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD))
user32.GetForegroundWindow.restype = wintypes.HWND
user32.GetWindowThreadProcessId.argtypes = (wintypes.HWND, ctypes.POINTER(wintypes.DWORD))
user32.MonitorFromWindow.argtypes = (wintypes.HWND, wintypes.DWORD)
user32.MonitorFromWindow.restype = wintypes.HANDLE
user32.GetMonitorInfoW.argtypes = (wintypes.HANDLE, ctypes.c_void_p)
user32.SetWindowDisplayAffinity.argtypes = (wintypes.HWND, wintypes.DWORD)
user32.GetWindowLongPtrW.argtypes = (wintypes.HWND, ctypes.c_int)
user32.GetWindowLongPtrW.restype = ctypes.c_ssize_t
user32.SetWindowLongPtrW.argtypes = (wintypes.HWND, ctypes.c_int, ctypes.c_ssize_t)
user32.SetWindowLongPtrW.restype = ctypes.c_ssize_t
user32.SetWindowPos.argtypes = (wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int,
                               ctypes.c_int, ctypes.c_int, wintypes.UINT)
GWL_EXSTYLE = -20
WS_EX_TRANSPARENT = 0x20


class MonitorInfo(ctypes.Structure):
    _fields_ = [("size", wintypes.DWORD), ("monitor", wintypes.RECT),
                ("work", wintypes.RECT), ("flags", wintypes.DWORD),
                ("device", wintypes.WCHAR*32)]


def monitor_pixels(hwnd):
    handle = user32.MonitorFromWindow(hwnd, 2)
    info = MonitorInfo()
    info.size = ctypes.sizeof(info)
    if not user32.GetMonitorInfoW(handle, ctypes.byref(info)):
        raise OSError("Unable to identify the physical monitor")
    r = info.monitor
    return r.left, r.top, r.right-r.left, r.bottom-r.top


def set_capture_affinity(hwnd, *, excluded):
    # WDA_EXCLUDEFROMCAPTURE in normal sessions, WDA_NONE for demo screenshots.
    return bool(user32.SetWindowDisplayAffinity(hwnd, 0x11 if excluded else 0))


def exclude(hwnd, *, enabled=True):
    applied = set_capture_affinity(hwnd, excluded=enabled)
    return enabled and applied


def flush_compositor():
    dwmapi.DwmFlush()


def raise_overlay(hwnd):
    # Keep the mark above the source window without switching keyboard focus.
    return bool(user32.SetWindowPos(hwnd, wintypes.HWND(-1), 0, 0, 0, 0, 0x13))


def click_through(hwnd, enabled=None):
    style = user32.GetWindowLongPtrW(hwnd, GWL_EXSTYLE)
    if enabled is None:
        return bool(style & WS_EX_TRANSPARENT)
    updated = style | WS_EX_TRANSPARENT if enabled else style & ~WS_EX_TRANSPARENT
    if updated != style:
        user32.SetWindowLongPtrW(hwnd, GWL_EXSTYLE, updated)
        # Reapply the window style without moving, sizing, activating or reordering it.
        user32.SetWindowPos(hwnd, None, 0, 0, 0, 0, 0x37)


def foreground():
    hwnd = user32.GetForegroundWindow()
    if not hwnd:
        return None
    pid = wintypes.DWORD()
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    return None if pid.value == os.getpid() else int(hwnd)


def is_snipping_tool(hwnd):
    if not hwnd:
        return False
    pid = wintypes.DWORD()
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    process = kernel32.OpenProcess(0x1000, False, pid.value)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not process:
        return False
    try:
        path = ctypes.create_unicode_buffer(1024)
        size = wintypes.DWORD(len(path))
        if not kernel32.QueryFullProcessImageNameW(process, 0, path, ctypes.byref(size)):
            return False
        return os.path.basename(path.value).casefold() in {
            "snippingtool.exe", "screenclippinghost.exe", "screensketch.exe"
        }
    finally:
        kernel32.CloseHandle(process)


KEY_STORES = {
    "subq": ("Chalk/SubQ", "SUBQ_API_KEY"),
    "gemini": ("Chalk/Gemini", "GEMINI_API_KEY"),
}


def read_key(provider="subq"):
    import pywintypes
    import win32cred

    target, env_var = KEY_STORES[provider]
    try:
        item = win32cred.CredRead(target, win32cred.CRED_TYPE_GENERIC)
    except pywintypes.error as exc:
        if exc.winerror != 1168:
            raise
        return os.getenv(env_var, "").strip()
    blob = item["CredentialBlob"]
    return (blob.decode("utf-16-le") if isinstance(blob, bytes) else blob).rstrip("\0")


def save_key(key, provider="subq"):
    import pywintypes
    import win32cred

    target, _ = KEY_STORES[provider]
    if key:
        win32cred.CredWrite({"Type": win32cred.CRED_TYPE_GENERIC, "TargetName": target,
                            "CredentialBlob": key,
                            "Persist": win32cred.CRED_PERSIST_LOCAL_MACHINE,
                            "UserName": "Chalk"})
    else:
        try:
            win32cred.CredDelete(target, win32cred.CRED_TYPE_GENERIC)
        except pywintypes.error as exc:
            if exc.winerror != 1168:
                raise
