"""Windows window-management helpers; safe no-op responses on other platforms."""
import os

def list_windows():
    if os.name != "nt":
        return "Window listing is currently supported on Windows only."
    try:
        import ctypes
        from ctypes import wintypes
        user32 = ctypes.windll.user32
        titles = []
        EnumWindows = user32.EnumWindows
        EnumWindowsProc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        def callback(hwnd, _):
            if user32.IsWindowVisible(hwnd):
                length = user32.GetWindowTextLengthW(hwnd)
                if length:
                    buffer = ctypes.create_unicode_buffer(length + 1)
                    user32.GetWindowTextW(hwnd, buffer, length + 1)
                    title = buffer.value.strip()
                    if title:
                        titles.append(title)
            return True
        EnumWindows(EnumWindowsProc(callback), 0)
        return "Open windows:\n" + "\n".join(f"- {t}" for t in titles[:40]) if titles else "No titled windows found."
    except Exception as exc:
        return f"Could not list windows: {exc}"

def minimize_all_windows():
    if os.name != "nt":
        return "Minimise-all is currently supported on Windows only."
    try:
        import ctypes
        # SW_MINIMIZE = 6; skip invisible and already-minimized windows.
        user32 = ctypes.windll.user32
        count = 0
        EnumWindowsProc = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_long)
        def callback(hwnd, _):
            nonlocal count
            if user32.IsWindowVisible(hwnd) and not user32.IsIconic(hwnd):
                user32.ShowWindow(hwnd, 6)
                count += 1
            return True
        user32.EnumWindows(EnumWindowsProc(callback), 0)
        return f"Minimised {count} window(s)."
    except Exception as exc:
        return f"Could not minimise windows: {exc}"
