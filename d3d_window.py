"""Empty Direct3D 11 window that Discord can detect as a game.

Run:
    python d3d_window.py

On startup the panel downloads Discord's detectable application list.
Choosing an application fills its ID, name, and Windows executable.
Discord's game detection matches that process name while the window is
presenting with Direct3D, and the application ID publishes activity
details and state to the Discord desktop app.
"""

from __future__ import annotations

import ctypes
import json
import os
import shutil
import struct
import subprocess
import sys
import threading
import time
import uuid
from ctypes import (
    POINTER,
    Structure,
    WINFUNCTYPE,
    WinDLL,
    byref,
    c_char_p,
    c_float,
    c_int,
    c_long,
    c_size_t,
    c_ssize_t,
    c_ubyte,
    c_uint,
    c_ulong,
    c_void_p,
    c_wchar_p,
    cast,
    create_string_buffer,
    create_unicode_buffer,
    sizeof,
)

def _resolve_app_dir():
    """Use the real folder path.

    Store Python redirects AppData writes. A copied executable is not part of
    that package, so it cannot see the redirected folder and Windows reports
    that the path does not exist.
    """
    visible = os.path.join(os.environ.get("LOCALAPPDATA") or os.path.expanduser("~"), "D3DDiscordWindow")
    os.makedirs(visible, exist_ok=True)
    return os.path.realpath(visible)


APP_DIR = _resolve_app_dir()
RUNTIME_DIR = os.path.join(APP_DIR, "runtime")
_shutting_down = threading.Event()
SETTINGS_PATH = os.path.join(APP_DIR, "settings.json")
CATALOG_PATH = os.path.join(APP_DIR, "detectable-apps.json")
DETECTABLE_URL = "https://discord.com/api/v10/applications/detectable"
CLASS_NAME = "D3DDiscordWindow"
SCRIPT_PATH = os.path.abspath(__file__)

# Direct3D / DXGI
D3D_DRIVER_TYPE_HARDWARE = 1
D3D_DRIVER_TYPE_WARP = 5
D3D11_SDK_VERSION = 7
D3D11_CREATE_DEVICE_BGRA_SUPPORT = 0x20
DXGI_FORMAT_R8G8B8A8_UNORM = 28
DXGI_USAGE_RENDER_TARGET_OUTPUT = 32
DXGI_SWAP_EFFECT_DISCARD = 0
DXGI_SWAP_EFFECT_FLIP_DISCARD = 4
IID_ID3D11TEXTURE2D = uuid.UUID("6f15aaf2-d208-4e89-9ab4-489535d34f9c")

# Window messages
WM_DESTROY = 0x0002
WM_SIZE = 0x0005
WM_CLOSE = 0x0010
WM_QUIT = 0x0012
WM_ERASEBKGND = 0x0014
SIZE_MINIMIZED = 1
WS_OVERLAPPEDWINDOW = 0x00CF0000
WS_VISIBLE = 0x10000000
CW_USEDEFAULT = -2147483648
PM_REMOVE = 1
IDC_ARROW = 32512

# Discord IPC opcodes
OP_HANDSHAKE = 0
OP_FRAME = 1
OP_CLOSE = 2
OP_PING = 3
OP_PONG = 4

user32 = None
kernel32 = None
d3d11 = None
_VCALL = {}
_TEXTURE_IID = (c_ubyte * 16).from_buffer_copy(IID_ID3D11TEXTURE2D.bytes_le)


WNDPROC = WINFUNCTYPE(c_ssize_t, c_void_p, c_uint, c_size_t, c_ssize_t)


class RECT(Structure):
    _fields_ = [("left", c_long), ("top", c_long), ("right", c_long), ("bottom", c_long)]


class POINT(Structure):
    _fields_ = [("x", c_long), ("y", c_long)]


class MSG(Structure):
    _fields_ = [
        ("hwnd", c_void_p),
        ("message", c_uint),
        ("wParam", c_size_t),
        ("lParam", c_ssize_t),
        ("time", c_ulong),
        ("pt", POINT),
        ("lPrivate", c_ulong),
    ]


class WNDCLASSW(Structure):
    _fields_ = [
        ("style", c_uint),
        ("lpfnWndProc", WNDPROC),
        ("cbClsExtra", c_int),
        ("cbWndExtra", c_int),
        ("hInstance", c_void_p),
        ("hIcon", c_void_p),
        ("hCursor", c_void_p),
        ("hbrBackground", c_void_p),
        ("lpszMenuName", c_wchar_p),
        ("lpszClassName", c_wchar_p),
    ]


class DXGI_RATIONAL(Structure):
    _fields_ = [("Numerator", c_uint), ("Denominator", c_uint)]


class DXGI_MODE_DESC(Structure):
    _fields_ = [
        ("Width", c_uint),
        ("Height", c_uint),
        ("RefreshRate", DXGI_RATIONAL),
        ("Format", c_uint),
        ("ScanlineOrdering", c_uint),
        ("Scaling", c_uint),
    ]


class DXGI_SAMPLE_DESC(Structure):
    _fields_ = [("Count", c_uint), ("Quality", c_uint)]


class DXGI_SWAP_CHAIN_DESC(Structure):
    _fields_ = [
        ("BufferDesc", DXGI_MODE_DESC),
        ("SampleDesc", DXGI_SAMPLE_DESC),
        ("BufferUsage", c_uint),
        ("BufferCount", c_uint),
        ("OutputWindow", c_void_p),
        ("Windowed", c_int),
        ("SwapEffect", c_uint),
        ("Flags", c_uint),
    ]


def bind_apis():
    global user32, kernel32, d3d11
    if user32 is not None:
        return
    user32 = WinDLL("user32", use_last_error=True)
    kernel32 = WinDLL("kernel32", use_last_error=True)
    d3d11 = WinDLL("d3d11", use_last_error=True)

    user32.DefWindowProcW.argtypes = [c_void_p, c_uint, c_size_t, c_ssize_t]
    user32.DefWindowProcW.restype = c_ssize_t
    user32.RegisterClassW.argtypes = [POINTER(WNDCLASSW)]
    user32.RegisterClassW.restype = c_uint
    user32.CreateWindowExW.argtypes = [
        c_ulong, c_wchar_p, c_wchar_p, c_ulong,
        c_int, c_int, c_int, c_int,
        c_void_p, c_void_p, c_void_p, c_void_p,
    ]
    user32.CreateWindowExW.restype = c_void_p
    user32.DestroyWindow.argtypes = [c_void_p]
    user32.DestroyWindow.restype = c_int
    user32.PostQuitMessage.argtypes = [c_int]
    user32.PostQuitMessage.restype = None
    user32.PostMessageW.argtypes = [c_void_p, c_uint, c_size_t, c_ssize_t]
    user32.PostMessageW.restype = c_int
    user32.PeekMessageW.argtypes = [POINTER(MSG), c_void_p, c_uint, c_uint, c_uint]
    user32.PeekMessageW.restype = c_int
    user32.TranslateMessage.argtypes = [POINTER(MSG)]
    user32.TranslateMessage.restype = c_int
    user32.DispatchMessageW.argtypes = [POINTER(MSG)]
    user32.DispatchMessageW.restype = c_ssize_t
    user32.SetWindowTextW.argtypes = [c_void_p, c_wchar_p]
    user32.SetWindowTextW.restype = c_int
    user32.GetClientRect.argtypes = [c_void_p, POINTER(RECT)]
    user32.GetClientRect.restype = c_int
    user32.LoadCursorW.argtypes = [c_void_p, c_void_p]
    user32.LoadCursorW.restype = c_void_p
    user32.IsWindow.argtypes = [c_void_p]
    user32.IsWindow.restype = c_int
    user32.ShowWindow.argtypes = [c_void_p, c_int]
    user32.ShowWindow.restype = c_int

    kernel32.GetModuleHandleW.argtypes = [c_wchar_p]
    kernel32.GetModuleHandleW.restype = c_void_p
    kernel32.CreateFileW.argtypes = [c_wchar_p, c_ulong, c_ulong, c_void_p, c_ulong, c_ulong, c_void_p]
    kernel32.CreateFileW.restype = c_void_p
    kernel32.ReadFile.argtypes = [c_void_p, c_void_p, c_ulong, POINTER(c_ulong), c_void_p]
    kernel32.ReadFile.restype = c_int
    kernel32.WriteFile.argtypes = [c_void_p, c_char_p, c_ulong, POINTER(c_ulong), c_void_p]
    kernel32.WriteFile.restype = c_int
    kernel32.PeekNamedPipe.argtypes = [c_void_p, c_void_p, c_ulong, c_void_p, POINTER(c_ulong), c_void_p]
    kernel32.PeekNamedPipe.restype = c_int
    kernel32.WaitNamedPipeW.argtypes = [c_wchar_p, c_ulong]
    kernel32.WaitNamedPipeW.restype = c_int
    kernel32.CloseHandle.argtypes = [c_void_p]
    kernel32.CloseHandle.restype = c_int
    kernel32.OpenProcess.argtypes = [c_ulong, c_int, c_ulong]
    kernel32.OpenProcess.restype = c_void_p
    kernel32.WaitForSingleObject.argtypes = [c_void_p, c_ulong]
    kernel32.WaitForSingleObject.restype = c_ulong
    kernel32.GetCurrentProcess.argtypes = []
    kernel32.GetCurrentProcess.restype = c_void_p
    kernel32.QueryFullProcessImageNameW.argtypes = [c_void_p, c_ulong, c_wchar_p, POINTER(c_ulong)]
    kernel32.QueryFullProcessImageNameW.restype = c_int

    d3d11.D3D11CreateDeviceAndSwapChain.argtypes = [
        c_void_p, c_int, c_void_p, c_uint, c_void_p, c_uint, c_uint,
        POINTER(DXGI_SWAP_CHAIN_DESC),
        POINTER(c_void_p), POINTER(c_void_p), POINTER(c_uint), POINTER(c_void_p),
    ]
    d3d11.D3D11CreateDeviceAndSwapChain.restype = c_long


def check_layouts():
    if struct.calcsize("P") != 8:
        raise RuntimeError("This script needs 64-bit Python.")
    if sizeof(DXGI_SWAP_CHAIN_DESC) != 72:
        raise RuntimeError(f"Unexpected Direct3D description size {sizeof(DXGI_SWAP_CHAIN_DESC)}")
    if sizeof(MSG) != 48:
        raise RuntimeError(f"Unexpected window message size {sizeof(MSG)}")


def enable_dpi():
    try:
        shcore = WinDLL("shcore")
        shcore.SetProcessDpiAwareness.argtypes = [c_int]
        shcore.SetProcessDpiAwareness.restype = c_long
        shcore.SetProcessDpiAwareness(1)
    except Exception:
        try:
            WinDLL("user32").SetProcessDPIAware()
        except Exception:
            pass


def hr_text(hr):
    return f"0x{hr & 0xFFFFFFFF:08X}"


def emit(obj):
    stream = getattr(sys.stdout, "buffer", None)
    if stream is None:
        return
    stream.write((json.dumps(obj, ensure_ascii=False) + "\n").encode("utf-8"))
    stream.flush()


def image_path():
    bind_apis()
    buf = create_unicode_buffer(32768)
    size = c_ulong(len(buf))
    if not kernel32.QueryFullProcessImageNameW(kernel32.GetCurrentProcess(), 0, buf, byref(size)):
        return sys.executable
    return buf.value


def vcall(this, index, restype, argtypes):
    vtbl = cast(c_void_p(this), POINTER(c_void_p))[0]
    fnptr = cast(c_void_p(vtbl), POINTER(c_void_p))[index]
    key = (fnptr, restype, argtypes)
    fn = _VCALL.get(key)
    if fn is None:
        fn = WINFUNCTYPE(restype, c_void_p, *argtypes)(fnptr)
        _VCALL[key] = fn
    return fn


def com_release(ptr):
    if not ptr:
        return
    try:
        vcall(ptr, 2, c_ulong, ())(ptr)
    except Exception:
        pass


def invalid_handle(value):
    return not value or value == c_void_p(-1).value


_RESERVED = {"CON", "PRN", "AUX", "NUL"}
_RESERVED.update({f"COM{i}" for i in range(1, 10)})
_RESERVED.update({f"LPT{i}" for i in range(1, 10)})
_INVALID_CHARS = set('<>:"/\\|?*')


def sanitize_process_name(name):
    base = (name or "").strip()
    if base.lower().endswith(".exe"):
        base = base[:-4].strip()
    base = base.rstrip(" .")
    if not base:
        raise ValueError("Enter a process name.")
    if any(ch in _INVALID_CHARS or ord(ch) < 32 for ch in base):
        raise ValueError('The process name cannot include \\ / : * ? " < > |.')
    if base.upper() in _RESERVED:
        raise ValueError("That process name is reserved by Windows.")
    if len(base) > 80:
        raise ValueError("Use a process name of 80 characters or fewer.")
    return base + ".exe"


def real_python():
    candidate = os.path.join(sys.base_prefix, "python.exe")
    if os.path.isfile(candidate):
        return candidate
    return sys.executable


def copy_file(src, dst):
    if (
        os.path.isfile(dst)
        and os.path.getsize(dst) == os.path.getsize(src)
        and os.path.getmtime(dst) >= os.path.getmtime(src)
    ):
        return
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    shutil.copy2(src, dst)


def _same_directory(left, right):
    def normalize(path):
        path = os.path.abspath(path)
        if path.startswith("\\\\?\\"):
            path = path[4:]
        return os.path.normcase(path)

    return normalize(left) == normalize(right)


def _create_junction(link, target):
    """Create a directory junction without cmd.exe, which splits Program Files."""
    os.mkdir(link)
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateFileW.argtypes = [
        ctypes.c_wchar_p, ctypes.c_uint, ctypes.c_uint, ctypes.c_void_p,
        ctypes.c_uint, ctypes.c_uint, ctypes.c_void_p,
    ]
    kernel.CreateFileW.restype = ctypes.c_void_p
    kernel.DeviceIoControl.argtypes = [
        ctypes.c_void_p, ctypes.c_uint, ctypes.c_void_p, ctypes.c_uint,
        ctypes.c_void_p, ctypes.c_uint, ctypes.POINTER(ctypes.c_uint), ctypes.c_void_p,
    ]
    kernel.DeviceIoControl.restype = ctypes.c_int
    kernel.CloseHandle.argtypes = [ctypes.c_void_p]
    handle = kernel.CreateFileW(link, 0x40000000, 0, None, 3, 0x02200000, None)
    invalid = ctypes.c_void_p(-1).value
    if not handle or handle == invalid:
        err = ctypes.get_last_error()
        os.rmdir(link)
        raise OSError(err, f"Could not open the library link ({err})")
    target_abs = os.path.abspath(target)
    substitute = "\\??\\" + target_abs
    substitute_bytes = substitute.encode("utf-16le")
    print_bytes = target_abs.encode("utf-16le")
    path_buf = substitute_bytes + b"\x00\x00" + print_bytes + b"\x00\x00"
    data = struct.pack("<IHH", 0xA0000003, 8 + len(path_buf), 0)
    data += struct.pack("<HHHH", 0, len(substitute_bytes), len(substitute_bytes) + 2, len(print_bytes))
    data += path_buf
    buffer = ctypes.create_string_buffer(data)
    returned = ctypes.c_uint(0)
    ok = kernel.DeviceIoControl(
        handle, 0x000900A4, buffer, len(data), None, 0, ctypes.byref(returned), None
    )
    err = ctypes.get_last_error()
    kernel.CloseHandle(handle)
    if not ok:
        os.rmdir(link)
        raise OSError(err, f"Could not link the Python standard library ({err})")


def link_library(link, target):
    if not os.path.isdir(target):
        raise RuntimeError(f"Python's standard library was not found at {target}")
    if os.path.isjunction(link) or os.path.islink(link):
        try:
            current = os.readlink(link)
        except OSError:
            current = ""
        if current and _same_directory(current, target):
            return
        os.rmdir(link)
    elif os.path.lexists(link):
        raise RuntimeError(f"{link} is in the way of the Python library link.")
    _create_junction(link, target)


def stage_runtime():
    """Build a private folder of renamed Python executables.

    Discord reads the executable file name of the Direct3D process. The name
    is chosen when the process starts, so each process name is a copy of
    python.exe. A python312._pth file next to those copies makes them use
    this folder's DLLs and a link to the installed standard library.
    """
    source = real_python()
    home = os.path.dirname(source)
    os.makedirs(RUNTIME_DIR, exist_ok=True)
    stamp = f"{source}|{os.path.getmtime(source)}|{os.path.getsize(source)}"
    stamp_path = os.path.join(RUNTIME_DIR, "runtime-stamp.txt")
    current = ""
    if os.path.isfile(stamp_path):
        with open(stamp_path, "r", encoding="utf-8") as handle:
            current = handle.read().strip()
    if current != stamp:
        for name in os.listdir(home):
            low = name.lower()
            if low.endswith(".dll") and (low.startswith("python") or low.startswith("vcruntime")):
                copy_file(os.path.join(home, name), os.path.join(RUNTIME_DIR, name))
        dll_src = os.path.join(home, "DLLs")
        if os.path.isdir(dll_src):
            for name in os.listdir(dll_src):
                src = os.path.join(dll_src, name)
                if os.path.isfile(src):
                    copy_file(src, os.path.join(RUNTIME_DIR, "DLLs", name))
        dll_stem = "python312"
        for name in os.listdir(RUNTIME_DIR):
            low = name.lower()
            if low.startswith("python3") and low.endswith(".dll") and low != "python3.dll":
                dll_stem = os.path.splitext(name)[0]
                break
        pth_path = os.path.join(RUNTIME_DIR, dll_stem + "._pth")
        with open(pth_path, "w", encoding="ascii", newline="\n") as handle:
            handle.write("Lib\nDLLs\n.\n")
        with open(stamp_path, "w", encoding="utf-8") as handle:
            handle.write(stamp)
        for name in os.listdir(RUNTIME_DIR):
            if not name.lower().endswith(".exe"):
                continue
            destination = os.path.join(RUNTIME_DIR, name)
            try:
                copy_file(source, destination)
            except PermissionError:
                if not os.path.isfile(destination):
                    raise
    link_library(os.path.join(RUNTIME_DIR, "Lib"), os.path.join(home, "Lib"))
    return source


def frozen_app():
    return bool(getattr(sys, "frozen", False))


def _support_nested_python(target_dir):
    """A renamed Python build only finds its DLLs and library next to the executable."""
    if frozen_app():
        return
    if os.path.normcase(os.path.abspath(target_dir)) == os.path.normcase(os.path.abspath(RUNTIME_DIR)):
        return
    pth_name = ""
    for name in os.listdir(RUNTIME_DIR):
        source = os.path.join(RUNTIME_DIR, name)
        if not os.path.isfile(source):
            continue
        low = name.lower()
        if low.endswith(".dll") and (low.startswith("python") or low.startswith("vcruntime")):
            copy_file(source, os.path.join(target_dir, name))
        elif low.endswith("._pth"):
            pth_name = name
    if pth_name:
        relative_root = os.path.relpath(RUNTIME_DIR, target_dir)
        with open(os.path.join(target_dir, pth_name), "w", encoding="ascii", newline="\n") as handle:
            handle.write(
                f"{relative_root}\\Lib\n{relative_root}\\DLLs\n{relative_root}\n.\n"
            )


def named_exe(relative):
    source = sys.executable if frozen_app() else stage_runtime()
    os.makedirs(RUNTIME_DIR, exist_ok=True)
    target = os.path.abspath(os.path.join(RUNTIME_DIR, relative))
    if not inside_runtime(target):
        raise RuntimeError("Refusing to create an executable outside the app folder.")
    copy_file(source, target)
    _support_nested_python(os.path.dirname(target))
    return target


def start_window(process_filename, title, client_id, details, state, app_name="", icon_hash="", cover_hash=""):
    check_layouts()
    exe = named_exe(process_filename)
    env = os.environ.copy()
    env.pop("PYTHONHOME", None)
    env.pop("PYTHONPATH", None)
    # A packaged build records its unpack directory in these variables.
    # A renamed copy must unpack on its own, or both processes share one folder.
    for key in list(env):
        if key.startswith("_MEI"):
            env.pop(key, None)
    env["D3D_TITLE"] = title
    env["D3D_CLIENT_ID"] = client_id
    env["D3D_DETAILS"] = details
    env["D3D_STATE"] = state
    env["D3D_APP_NAME"] = app_name
    env["D3D_ICON_HASH"] = icon_hash
    env["D3D_COVER_HASH"] = cover_hash
    env["D3D_PARENT_PID"] = str(os.getpid())
    command = [exe, "--window"] if frozen_app() else [exe, SCRIPT_PATH, "--window"]
    return subprocess.Popen(
        command,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=env,
        cwd=os.path.dirname(exe) if frozen_app() else os.path.dirname(SCRIPT_PATH),
        creationflags=subprocess.CREATE_NO_WINDOW,
    )


def write_all(handle, data):
    total = 0
    while total < len(data):
        wrote = c_ulong(0)
        ok = kernel32.WriteFile(handle, data[total:], len(data) - total, byref(wrote), None)
        if not ok or wrote.value == 0:
            raise EOFError("Discord closed the connection")
        total += wrote.value


def read_exact(handle, size):
    data = bytearray()
    while len(data) < size:
        want = size - len(data)
        chunk = create_string_buffer(want)
        got = c_ulong(0)
        ok = kernel32.ReadFile(handle, cast(chunk, c_void_p), want, byref(got), None)
        if not ok or got.value == 0:
            raise EOFError("Discord closed the connection")
        data += chunk.raw[: got.value]
    return bytes(data)


def write_frame(handle, opcode, payload):
    body = json.dumps(payload).encode("utf-8")
    write_all(handle, struct.pack("<II", opcode, len(body)) + body)


def read_frame(handle):
    opcode, length = struct.unpack("<II", read_exact(handle, 8))
    if length > 1_000_000:
        raise RuntimeError("Discord sent an unexpectedly large message")
    if length == 0:
        return opcode, {}
    payload = json.loads(read_exact(handle, length).decode("utf-8"))
    return opcode, payload if isinstance(payload, dict) else {"data": payload}


def pipe_available(handle):
    avail = c_ulong(0)
    if not kernel32.PeekNamedPipe(handle, None, 0, None, byref(avail), None):
        raise EOFError("Discord closed the connection")
    return avail.value


def open_discord_pipe():
    access = 0x80000000 | 0x40000000  # GENERIC_READ | GENERIC_WRITE
    last_error = 0
    for index in range(10):
        name = rf"\\.\pipe\discord-ipc-{index}"
        handle = kernel32.CreateFileW(name, access, 0, None, 3, 0, None)
        if not invalid_handle(handle):
            return handle
        last_error = ctypes.get_last_error()
        if last_error == 231:
            kernel32.WaitNamedPipeW(name, 1000)
            handle = kernel32.CreateFileW(name, access, 0, None, 3, 0, None)
            if not invalid_handle(handle):
                return handle
            last_error = ctypes.get_last_error()
    if last_error == 2:
        raise RuntimeError("Discord isn't running")
    raise RuntimeError(f"Couldn't open Discord's activity pipe (error {last_error})")


class DiscordClient:
    def __init__(self):
        self._lock = threading.Lock()
        self._client_id = ""
        self._details = ""
        self._state = ""
        self._app_name = ""
        self._icon_hash = ""
        self._cover_hash = ""
        self._dirty = False
        self._stop = threading.Event()
        self._handle = None
        self._connected_id = None
        self._started = int(time.time())
        self._missing_noted = False
        self._thread = None

    def configure(self, client_id, details, state, app_name="", icon_hash_value="", cover_hash_value=""):
        with self._lock:
            self._client_id = (client_id or "").strip()
            self._details = (details or "").strip()[:128]
            self._state = (state or "").strip()[:128]
            self._app_name = (app_name or "").strip()[:128]
            self._icon_hash = image_hash(icon_hash_value)
            self._cover_hash = image_hash(cover_hash_value)
            self._dirty = True

    def start(self):
        self._thread = threading.Thread(target=self._run, name="discord-ipc", daemon=True)
        self._thread.start()

    def close(self):
        self._stop.set()
        self._close_handle()

    def _close_handle(self):
        with self._lock:
            handle = self._handle
            self._handle = None
            self._connected_id = None
        if handle:
            kernel32.CloseHandle(handle)

    def _snapshot(self):
        with self._lock:
            if not self._dirty:
                return None
            self._dirty = False
            return (
                self._client_id,
                self._details,
                self._state,
                self._app_name,
                self._icon_hash,
                self._cover_hash,
            )

    def _mark_dirty(self):
        with self._lock:
            self._dirty = True

    def _run(self):
        while not self._stop.wait(0.2):
            handle = self._handle
            if handle:
                try:
                    self._drain(handle)
                except Exception as exc:
                    self._close_handle()
                    emit({"event": "discord", "ok": False, "error": str(exc)})
                    self._mark_dirty()
                    self._stop.wait(1.5)
                    continue
            pending = self._snapshot()
            if pending is None:
                continue
            client_id, details, state, app_name, icon_hash_value, cover_hash_value = pending
            if not client_id:
                self._close_handle()
                if not self._missing_noted:
                    emit({
                        "event": "discord",
                        "ok": False,
                        "error": "Not advertising yet. Paste a Discord application ID to publish details and state.",
                    })
                    self._missing_noted = True
                continue
            self._missing_noted = False
            try:
                self._ensure(client_id)
                self._set_activity(details, state, app_name, icon_hash_value, cover_hash_value)
            except Exception as exc:
                self._close_handle()
                emit({"event": "discord", "ok": False, "error": str(exc)})
                text = str(exc).lower()
                retry = (
                    "isn't running" in text
                    or "didn't answer" in text
                    or "closed" in text
                    or "couldn't open" in text
                )
                if retry:
                    self._stop.wait(1.5)
                    self._mark_dirty()

    def _ensure(self, client_id):
        if self._handle and self._connected_id == client_id:
            return
        self._close_handle()
        handle = open_discord_pipe()
        try:
            write_frame(handle, OP_HANDSHAKE, {"v": 1, "client_id": client_id})
            opcode, payload = self._read_wait(handle, 3)
            if opcode == OP_CLOSE:
                message = payload.get("message") or "Discord rejected the application ID"
                raise RuntimeError(message)
        except Exception:
            kernel32.CloseHandle(handle)
            raise
        with self._lock:
            self._handle = handle
            self._connected_id = client_id
            self._started = int(time.time())

    def _set_activity(self, details, state, app_name, icon_hash_value, cover_hash_value):
        name = app_name or os.path.splitext(os.path.basename(image_path()))[0]
        activity = {
            "type": 0,
            "name": name[:128],
            "instance": False,
            "timestamps": {"start": self._started},
        }
        assets = presence_assets(self._connected_id, name, icon_hash_value, cover_hash_value)
        if assets:
            activity["assets"] = assets
        if details:
            activity["details"] = details
        if state:
            activity["state"] = state
        write_frame(self._handle, OP_FRAME, {
            "cmd": "SET_ACTIVITY",
            "args": {"pid": os.getpid(), "activity": activity},
            "nonce": str(uuid.uuid4()),
        })
        opcode, payload = self._read_wait(self._handle, 3)
        if opcode == OP_CLOSE or payload.get("evt") == "ERROR":
            data = payload.get("data") if isinstance(payload.get("data"), dict) else payload
            message = (data or {}).get("message") or "Discord rejected the activity"
            raise RuntimeError(message)
        emit({"event": "discord", "ok": True})

    def _drain(self, handle):
        while pipe_available(handle) >= 8:
            opcode, payload = read_frame(handle)
            if opcode == OP_PING:
                write_frame(handle, OP_PONG, payload)
            elif opcode == OP_CLOSE:
                raise RuntimeError("Discord closed the activity connection")

    def _read_wait(self, handle, timeout):
        deadline = time.time() + timeout
        while time.time() < deadline:
            if self._stop.is_set():
                raise EOFError("Stopped")
            if pipe_available(handle) >= 8:
                return read_frame(handle)
            time.sleep(0.02)
        raise TimeoutError("Discord didn't answer")


class D3DWindow:
    def __init__(self):
        self.hwnd = None
        self.device = None
        self.ctx = None
        self.swap = None
        self.rtv = None
        self.feature_level = 0
        self.present_hr = 0
        self.alive = True
        self._size = (0, 0)
        self._resizing = False
        self._wndproc = None
        self._wc = None
        self._color = (c_float * 4)(0.12, 0.22, 0.42, 1.0)
        self.discord = DiscordClient()
        self.discord.configure(
            os.environ.get("D3D_CLIENT_ID", ""),
            os.environ.get("D3D_DETAILS", ""),
            os.environ.get("D3D_STATE", ""),
            os.environ.get("D3D_APP_NAME", ""),
            os.environ.get("D3D_ICON_HASH", ""),
            os.environ.get("D3D_COVER_HASH", ""),
        )

    def open(self):
        bind_apis()
        check_layouts()
        title = (os.environ.get("D3D_TITLE") or "Direct3D").strip()[:300] or "Direct3D"
        self._wndproc = WNDPROC(self._on_message)
        instance = kernel32.GetModuleHandleW(None)
        wc = WNDCLASSW()
        wc.style = 3
        wc.lpfnWndProc = self._wndproc
        wc.hInstance = instance
        wc.hCursor = user32.LoadCursorW(None, IDC_ARROW)
        wc.lpszClassName = CLASS_NAME
        self._wc = wc
        if not user32.RegisterClassW(byref(wc)):
            err = ctypes.get_last_error()
            # 1410 is ERROR_CLASS_ALREADY_EXISTS, which is fine on a restarted process.
            if err not in (0, 1410):
                raise RuntimeError(f"Could not register the window class (error {err})")
        hwnd = user32.CreateWindowExW(
            0,
            CLASS_NAME,
            title,
            WS_OVERLAPPEDWINDOW | WS_VISIBLE,
            CW_USEDEFAULT,
            CW_USEDEFAULT,
            960,
            540,
            None,
            None,
            instance,
            None,
        )
        if not hwnd:
            raise RuntimeError(f"Could not create the window (error {ctypes.get_last_error()})")
        self.hwnd = hwnd
        user32.ShowWindow(hwnd, 5)
        self._init_device()

    def _client_size(self):
        rect = RECT()
        user32.GetClientRect(self.hwnd, byref(rect))
        return max(1, rect.right - rect.left), max(1, rect.bottom - rect.top)

    def _init_device(self):
        width, height = self._client_size()
        attempts = (
            (D3D_DRIVER_TYPE_HARDWARE, DXGI_SWAP_EFFECT_DISCARD, 1),
            (D3D_DRIVER_TYPE_HARDWARE, DXGI_SWAP_EFFECT_FLIP_DISCARD, 2),
            (D3D_DRIVER_TYPE_WARP, DXGI_SWAP_EFFECT_DISCARD, 1),
        )
        errors = []
        for driver, effect, buffers in attempts:
            hr = self._create_device(width, height, driver, effect, buffers)
            if hr >= 0 and self.swap and self.device and self.ctx:
                self._make_rtv()
                self._size = (width, height)
                return
            errors.append(hr_text(hr))
            self.release_d3d()
            self.alive = True
        raise RuntimeError("Direct3D 11 did not start (" + ", ".join(errors) + ")")

    def _create_device(self, width, height, driver, effect, buffers):
        desc = DXGI_SWAP_CHAIN_DESC()
        desc.BufferDesc.Width = width
        desc.BufferDesc.Height = height
        desc.BufferDesc.Format = DXGI_FORMAT_R8G8B8A8_UNORM
        desc.SampleDesc.Count = 1
        desc.BufferUsage = DXGI_USAGE_RENDER_TARGET_OUTPUT
        desc.BufferCount = buffers
        desc.OutputWindow = self.hwnd
        desc.Windowed = 1
        desc.SwapEffect = effect
        level = c_uint(0)
        swap = c_void_p()
        device = c_void_p()
        context = c_void_p()
        hr = d3d11.D3D11CreateDeviceAndSwapChain(
            None,
            driver,
            None,
            D3D11_CREATE_DEVICE_BGRA_SUPPORT,
            None,
            0,
            D3D11_SDK_VERSION,
            byref(desc),
            byref(swap),
            byref(device),
            byref(level),
            byref(context),
        )
        self.swap = swap.value
        self.device = device.value
        self.ctx = context.value
        self.feature_level = level.value
        return hr

    def _make_rtv(self):
        surface = c_void_p()
        hr = vcall(self.swap, 9, c_long, (c_uint, c_void_p, POINTER(c_void_p)))(
            self.swap, 0, cast(_TEXTURE_IID, c_void_p), byref(surface)
        )
        if hr < 0 or not surface.value:
            raise RuntimeError(f"Direct3D GetBuffer failed ({hr_text(hr)})")
        view = c_void_p()
        hr = vcall(self.device, 9, c_long, (c_void_p, c_void_p, POINTER(c_void_p)))(
            self.device, surface.value, None, byref(view)
        )
        com_release(surface.value)
        if hr < 0 or not view.value:
            raise RuntimeError(f"Direct3D render target failed ({hr_text(hr)})")
        self.rtv = view.value
        self._bind()

    def _bind(self):
        if not self.ctx or not self.rtv:
            return
        slot = c_void_p(self.rtv)
        vcall(self.ctx, 33, None, (c_uint, POINTER(c_void_p), c_void_p))(
            self.ctx, 1, byref(slot), None
        )

    def _resize(self):
        if not self.swap or not self.ctx:
            return
        vcall(self.ctx, 33, None, (c_uint, c_void_p, c_void_p))(self.ctx, 0, None, None)
        com_release(self.rtv)
        self.rtv = None
        # ResizeBuffers is IDXGISwapChain vtable index 13.
        hr = vcall(self.swap, 13, c_long, (c_uint, c_uint, c_uint, c_uint, c_uint))(
            self.swap, 0, 0, 0, 0, 0
        )
        if hr < 0:
            raise RuntimeError(f"Direct3D resize failed ({hr_text(hr)})")
        self._make_rtv()

    def on_size(self, lparam, wparam):
        if self._resizing or not self.swap or wparam == SIZE_MINIMIZED:
            return
        value = int(lparam) & 0xFFFFFFFF
        size = (value & 0xFFFF, (value >> 16) & 0xFFFF)
        if size[0] == 0 or size[1] == 0 or size == self._size:
            return
        self._resizing = True
        try:
            self._resize()
            self._size = size
        finally:
            self._resizing = False

    def present(self):
        if not self.alive or not self.ctx or not self.swap or not self.rtv:
            return False
        self._bind()
        # ClearRenderTargetView is ID3D11DeviceContext vtable index 50.
        vcall(self.ctx, 50, None, (c_void_p, c_void_p))(
            self.ctx, self.rtv, cast(self._color, c_void_p)
        )
        # Present is IDXGISwapChain vtable index 8.
        hr = vcall(self.swap, 8, c_long, (c_uint, c_uint))(self.swap, 1, 0)
        self.present_hr = hr
        return hr >= 0

    def release_d3d(self):
        ptrs = (self.rtv, self.ctx, self.swap, self.device)
        self.rtv = self.ctx = self.swap = self.device = None
        for ptr in ptrs:
            com_release(ptr)

    def close(self):
        self.alive = False
        self.discord.close()
        self.release_d3d()

    def loop(self):
        msg = MSG()
        while self.alive:
            while user32.PeekMessageW(byref(msg), None, 0, 0, PM_REMOVE):
                if msg.message == WM_QUIT:
                    self.alive = False
                    break
                user32.TranslateMessage(byref(msg))
                user32.DispatchMessageW(byref(msg))
            if not self.alive:
                break
            started = time.perf_counter()
            if not self.present():
                raise RuntimeError(f"Direct3D Present failed ({hr_text(self.present_hr)})")
            if time.perf_counter() - started < 0.005:
                time.sleep(0.016)

    def _on_message(self, hwnd, msg, wparam, lparam):
        try:
            if msg == WM_SIZE:
                self.on_size(lparam, wparam)
                return 0
            if msg == WM_ERASEBKGND:
                return 1
            if msg == WM_CLOSE:
                user32.DestroyWindow(hwnd)
                return 0
            if msg == WM_DESTROY:
                self.alive = False
                self.release_d3d()
                user32.PostQuitMessage(0)
                return 0
        except Exception as exc:
            emit({"event": "error", "message": str(exc)})
            return 0
        return user32.DefWindowProcW(hwnd, msg, wparam, lparam)

    def start_threads(self):
        self.discord.start()
        threading.Thread(target=self._read_stdin, name="window-commands", daemon=True).start()
        parent = os.environ.get("D3D_PARENT_PID", "").strip()
        if parent.isdigit():
            threading.Thread(
                target=self._watch_parent,
                args=(int(parent),),
                name="parent-watch",
                daemon=True,
            ).start()

    def _read_stdin(self):
        try:
            for raw in sys.stdin.buffer:
                line = raw.strip()
                if not line:
                    continue
                try:
                    cmd = json.loads(line.decode("utf-8"))
                except (UnicodeDecodeError, json.JSONDecodeError):
                    continue
                if not isinstance(cmd, dict):
                    continue
                title = cmd.get("title")
                if isinstance(title, str) and title.strip() and self.hwnd and user32.IsWindow(self.hwnd):
                    user32.SetWindowTextW(self.hwnd, title.strip()[:300])
                self.discord.configure(
                    str(cmd.get("client_id") or ""),
                    str(cmd.get("details") or ""),
                    str(cmd.get("state") or ""),
                    str(cmd.get("app_name") or ""),
                    str(cmd.get("icon_hash") or ""),
                    str(cmd.get("cover_hash") or ""),
                )
        except Exception:
            pass
        if self.hwnd and self.alive and user32.IsWindow(self.hwnd):
            user32.PostMessageW(self.hwnd, WM_CLOSE, 0, 0)

    def _watch_parent(self, pid):
        # SYNCHRONIZE. When the panel exits, this window exits with it.
        handle = kernel32.OpenProcess(0x00100000, 0, pid)
        if not handle:
            return
        try:
            kernel32.WaitForSingleObject(handle, 0xFFFFFFFF)
        finally:
            kernel32.CloseHandle(handle)
        if self.hwnd and self.alive and user32.IsWindow(self.hwnd):
            user32.PostMessageW(self.hwnd, WM_CLOSE, 0, 0)


def image_hash(value):
    text = str(value or "").strip().lower()
    if len(text) == 32 and all(ch in "0123456789abcdef" for ch in text):
        return text
    return ""


def discord_image_url(app_id, image_hash_value):
    digest = image_hash(image_hash_value)
    if not str(app_id or "").isdigit() or not digest:
        return ""
    return f"https://cdn.discordapp.com/app-icons/{app_id}/{digest}.png"


def presence_assets(app_id, name, icon_hash_value, cover_hash_value):
    """Cover and icon Discord uses for the activity card."""
    cover = discord_image_url(app_id, cover_hash_value)
    icon = discord_image_url(app_id, icon_hash_value)
    label = (name or "")[:128]
    assets = {}
    if cover:
        assets["large_image"] = cover
        assets["large_text"] = label
    if icon and icon != cover:
        if cover:
            assets["small_image"] = icon
            assets["small_text"] = label
        else:
            assets["large_image"] = icon
            assets["large_text"] = label
    return assets


def inside_runtime(path):
    if not path:
        return False
    try:
        root = os.path.normcase(os.path.abspath(RUNTIME_DIR))
        target = os.path.normcase(os.path.abspath(path))
        return os.path.commonpath([root, target]) == root and target != root
    except ValueError:
        return False


def delete_runtime_file(path):
    if not inside_runtime(path):
        return
    for _ in range(12):
        if not os.path.exists(path):
            break
        try:
            os.remove(path)
            break
        except OSError:
            time.sleep(0.25)
    folder = os.path.dirname(os.path.abspath(path))
    root = os.path.normcase(os.path.abspath(RUNTIME_DIR))
    if os.path.normcase(folder) != root and os.path.isdir(folder):
        for name in os.listdir(folder):
            low = name.lower()
            if low.endswith(".dll") or low.endswith("._pth"):
                try:
                    os.remove(os.path.join(folder, name))
                except OSError:
                    pass
    parent = folder
    while os.path.normcase(parent) != root:
        try:
            os.rmdir(parent)
        except OSError:
            break
        parent = os.path.dirname(parent)


def _remove_tree(path):
    """Delete a folder without following the library junction into the Python install."""
    if os.path.isjunction(path) or os.path.islink(path):
        os.rmdir(path)
        return
    for entry in os.scandir(path):
        if entry.is_dir(follow_symlinks=False):
            _remove_tree(entry.path)
        else:
            os.remove(entry.path)
    os.rmdir(path)


def remove_app_dir():
    for _ in range(12):
        if not os.path.isdir(APP_DIR):
            return
        try:
            _remove_tree(APP_DIR)
        except OSError:
            time.sleep(0.25)


def _exe_basename(name):
    text = str(name or "").replace("\\", "/").strip()
    base = text.rsplit("/", 1)[-1].strip()
    if not base or len(base) > 80 or any(ch in base for ch in '<>:"|?*'):
        return ""
    stem = os.path.splitext(base)[0].strip(" .")
    if not stem:
        return ""
    return base


def _detection_pattern(name):
    """Keep the path suffix Discord matches, including a leading '>' filename rule."""
    text = str(name or "").strip().replace("\\", "/")
    prefix = text.startswith(">")
    body = text[1:].strip() if prefix else text
    parts = [part for part in body.split("/") if part not in ("", ".")]
    if not parts or any(part == ".." or ":" in part for part in parts):
        return ""
    if any(any(ch in part for ch in '<>"|?*') or len(part) > 80 for part in parts):
        return ""
    normalized = "/".join(parts)
    return ">" + normalized if prefix else normalized


def resolve_launch_relative(text):
    """Turn a Discord detection pattern or a custom name into a path under the app folder."""
    pattern = _detection_pattern(text)
    if not pattern:
        return sanitize_process_name(text)
    body = pattern[1:] if pattern.startswith(">") else pattern
    parts = body.split("/")
    if not parts[-1].lower().endswith(".exe"):
        parts[-1] = sanitize_process_name(parts[-1])
    for part in parts:
        stem = os.path.splitext(part)[0]
        if stem.upper() in _RESERVED or part.upper() in _RESERVED:
            raise ValueError("That process name is reserved by Windows.")
    return os.path.join(*parts)


def _windows_exes(executables):
    games = []
    launchers = []
    for item in executables or []:
        if not isinstance(item, dict) or item.get("os") != "win32":
            continue
        pattern = _detection_pattern(item.get("name"))
        if not pattern:
            continue
        bucket = launchers if item.get("is_launcher") else games
        if pattern not in games and pattern not in launchers:
            bucket.append(pattern)
        if len(games) >= 12:
            break
    return (games or launchers)[:12]


def _string_list(values, limit):
    found = []
    for value in values or []:
        if not isinstance(value, str):
            continue
        text = value.strip()
        if text and text not in found:
            found.append(text)
        if len(found) >= limit:
            break
    return found


def normalize_apps(entries):
    """Turn Discord's detectable catalog into searchable application records."""
    collected = []
    seen_ids = set()
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        app_id = str(entry.get("id") or "").strip()
        name = str(entry.get("name") or "").strip()
        if not app_id.isdigit() or not name or app_id in seen_ids:
            continue
        seen_ids.add(app_id)
        if "executables" in entry and not isinstance(entry.get("exes"), list):
            exes = _windows_exes(entry.get("executables"))
        else:
            exes = [pattern for item in _string_list(entry.get("exes"), 12) if (pattern := _detection_pattern(item))]
        collected.append({
            "id": app_id,
            "name": name,
            "exes": exes,
            "aliases": _string_list(entry.get("aliases"), 12),
            "icon_hash": image_hash(entry.get("icon_hash")),
            "cover_hash": image_hash(entry.get("cover_hash") or entry.get("cover_image_hash")),
        })
    collected.sort(key=lambda item: item["name"].casefold())
    used_labels = set()
    apps = []
    for item in collected:
        label = item["name"]
        if label in used_labels:
            extra = item["exes"][0] if item["exes"] else item["id"]
            label = f"{item['name']} ({extra})"
        if label in used_labels:
            label = f"{item['name']} ({item['id']})"
        used_labels.add(label)
        search = " ".join([item["name"], item["id"], *item["aliases"], *item["exes"]]).casefold()
        apps.append({**item, "label": label, "search": search})
    return apps


def load_cached_apps():
    with open(CATALOG_PATH, "r", encoding="utf-8") as handle:
        payload = json.load(handle)
    if not isinstance(payload, list):
        raise ValueError("Saved application list is not a list.")
    return normalize_apps(payload)


def fetch_detectable_apps():
    """Download every application Discord knows how to detect."""
    import gzip
    import urllib.error
    import urllib.request

    request = urllib.request.Request(
        DETECTABLE_URL,
        headers={
            "User-Agent": "d3d-discord-window",
            "Accept": "application/json",
            "Accept-Encoding": "gzip",
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            raw = response.read(40_000_001)
            if len(raw) > 40_000_000:
                raise RuntimeError("Discord's application list was larger than expected.")
            if response.headers.get("Content-Encoding") == "gzip":
                raw = gzip.decompress(raw)
    except urllib.error.HTTPError as exc:
        raise RuntimeError(f"Discord returned HTTP {exc.code}.") from exc
    except urllib.error.URLError as exc:
        raise RuntimeError(f"Couldn't reach Discord ({exc.reason}).") from exc
    if len(raw) > 80_000_000:
        raise RuntimeError("Discord's application list was larger than expected.")
    payload = json.loads(raw)
    if not isinstance(payload, list):
        raise RuntimeError("Discord returned an unexpected application list.")
    apps = normalize_apps(payload)
    if _shutting_down.is_set():
        return apps
    os.makedirs(APP_DIR, exist_ok=True)
    slim = [
        {
            "id": app["id"],
            "name": app["name"],
            "exes": app["exes"],
            "aliases": app["aliases"],
            "icon_hash": app["icon_hash"],
            "cover_hash": app["cover_hash"],
        }
        for app in apps
    ]
    temporary = CATALOG_PATH + ".tmp"
    with open(temporary, "w", encoding="utf-8") as handle:
        json.dump(slim, handle, ensure_ascii=False, separators=(",", ":"))
    if _shutting_down.is_set():
        try:
            os.remove(temporary)
        except OSError:
            pass
        return apps
    os.replace(temporary, CATALOG_PATH)
    return apps


def run_window():
    import faulthandler

    faulthandler.enable()
    enable_dpi()
    window = D3DWindow()
    code = 0
    try:
        window.open()
        window.start_threads()
        if not window.present():
            raise RuntimeError(f"Direct3D Present failed ({hr_text(window.present_hr)})")
        emit({
            "event": "ready",
            "pid": os.getpid(),
            "exe": image_path(),
            "feature_level": window.feature_level,
        })
        window.loop()
    except Exception as exc:
        emit({"event": "error", "message": f"{type(exc).__name__}: {exc}"})
        code = 1
    finally:
        window.close()
    emit({"event": "closed"})
    return code


class Panel:
    def __init__(self):
        import tkinter as tk
        from tkinter import messagebox, ttk

        self.tk = tk
        self.messagebox = messagebox
        self.ttk = ttk
        self.root = tk.Tk()
        self.root.title("Direct3D Discord window")
        self.root.resizable(False, False)
        self.title = tk.StringVar()
        self.process = tk.StringVar()
        self.client_id = tk.StringVar()
        self.details = tk.StringVar()
        self.state = tk.StringVar()
        self.status = tk.StringVar(value="The Direct3D window is not open.")
        self.discord_status = tk.StringVar(value="Discord activity is idle.")
        self.path = tk.StringVar()
        self.app_choice = tk.StringVar()
        self.exe_choice = tk.StringVar()
        self.catalog_status = tk.StringVar(value="Loading Discord applications…")
        self.proc = None
        self.exe_name = ""
        self._busy = False
        self._error = False
        self._apps = []
        self._apps_by_label = {}
        self._apps_by_id = {}
        self.launched_path = ""
        self._shut_down = False
        self._load()
        self._build()
        self.root.protocol("WM_DELETE_WINDOW", self._on_close)
        self.root.bind("<Return>", self._on_return)
        self._start_catalog()

    def _build(self):
        tk = self.tk
        ttk = self.ttk
        frame = ttk.Frame(self.root, padding=14)
        frame.grid(sticky="nsew")
        row = 0
        ttk.Label(frame, text="Direct3D Discord window", font=("Segoe UI", 16)).grid(
            row=row, column=0, columnspan=2, sticky="w", pady=(0, 8)
        )
        row = 1
        ttk.Label(frame, text="Discord application").grid(row=row, column=0, columnspan=2, sticky="w")
        row = 2
        self.app_box = ttk.Combobox(frame, textvariable=self.app_choice, width=62)
        self.app_box.grid(row=row, column=0, columnspan=2, sticky="ew")
        self.app_box.bind("<KeyRelease>", self._on_app_type)
        self.app_box.bind("<<ComboboxSelected>>", self._on_app_selected)
        row = 3
        tk.Label(
            frame,
            textvariable=self.catalog_status,
            wraplength=460,
            justify="left",
            fg="#555555",
        ).grid(row=row, column=0, columnspan=2, sticky="w", pady=(2, 0))
        row = 4
        ttk.Label(frame, text="Executable").grid(row=row, column=0, columnspan=2, sticky="w", pady=(6, 0))
        row = 5
        self.exe_box = ttk.Combobox(frame, textvariable=self.exe_choice, width=62, state="disabled")
        self.exe_box.grid(row=row, column=0, columnspan=2, sticky="ew")
        self.exe_box.bind("<<ComboboxSelected>>", self._on_exe_selected)
        fields = (
            ("Window title", self.title),
            ("Process path", self.process),
            ("Discord application ID", self.client_id),
            ("Activity details", self.details),
            ("Activity state", self.state),
        )
        for label, variable in fields:
            row += 1
            ttk.Label(frame, text=label).grid(row=row, column=0, columnspan=2, sticky="w", pady=(6, 0))
            row += 1
            ttk.Entry(frame, textvariable=variable, width=62).grid(row=row, column=0, columnspan=2, sticky="ew")
        row += 1
        buttons = ttk.Frame(frame)
        buttons.grid(row=row, column=0, columnspan=2, sticky="w", pady=(12, 4))
        self.apply_button = ttk.Button(buttons, text="Apply", command=self.apply)
        self.apply_button.grid(row=0, column=0, padx=(0, 8))
        self.stop_button = ttk.Button(buttons, text="Stop", command=self.stop)
        self.stop_button.grid(row=0, column=1)
        self.stop_button.state(["disabled"])
        row += 1
        ttk.Label(frame, textvariable=self.status, wraplength=460).grid(row=row, column=0, columnspan=2, sticky="w", pady=(8, 0))
        row += 1
        ttk.Label(frame, textvariable=self.discord_status, wraplength=460).grid(row=row, column=0, columnspan=2, sticky="w")
        row += 1
        path_header = ttk.Frame(frame)
        path_header.grid(row=row, column=0, columnspan=2, sticky="ew", pady=(8, 0))
        ttk.Label(path_header, text="Executable Discord sees").grid(row=0, column=0, sticky="w")
        ttk.Button(path_header, text="Copy", command=self.copy_path).grid(row=0, column=1, padx=(12, 0))
        row += 1
        tk.Label(frame, textvariable=self.path, wraplength=460, justify="left", anchor="w").grid(
            row=row, column=0, columnspan=2, sticky="w"
        )
        hint = (
            "Type a game name to search Discord's detectable applications. "
            "Choosing one fills the application ID, window title, and the executable path Discord matches. "
            "A folder in that path is required. Discord does not add a game card when the game has no Windows executable."
        )
        row += 1
        tk.Label(frame, text=hint, wraplength=460, justify="left", fg="#555555").grid(
            row=row, column=0, columnspan=2, sticky="w", pady=(10, 0)
        )
        row += 1
        link = tk.Label(frame, text="Discord Developer Portal", fg="#1a5fb4", cursor="hand2")
        link.grid(row=row, column=0, columnspan=2, sticky="w", pady=(4, 0))
        link.bind("<Button-1>", lambda _event: __import__("webbrowser").open("https://discord.com/developers/applications"))

    def _start_catalog(self):
        threading.Thread(target=self._catalog_worker, name="discord-catalog", daemon=True).start()

    def _catalog_worker(self):
        cached = None
        try:
            cached = load_cached_apps()
        except (OSError, json.JSONDecodeError, ValueError):
            cached = None
        if cached and not _shutting_down.is_set():
            self._ui(lambda apps=cached: self._install_apps(apps))
        try:
            fresh = fetch_detectable_apps()
        except Exception as exc:
            if cached:
                self._ui(lambda count=len(cached): self.catalog_status.set(
                    f"{count} Discord applications from the saved list. A refresh didn't finish."
                ))
            else:
                message = str(exc)
                self._ui(lambda message=message: self.catalog_status.set(
                    f"Couldn't load Discord applications. {message}"
                ))
            return
        if _shutting_down.is_set():
            return
        self._ui(lambda apps=fresh: self._install_apps(apps))

    def _install_apps(self, apps):
        self._apps = apps
        self._apps_by_label = {app["label"]: app for app in apps}
        self._apps_by_id = {app["id"]: app for app in apps}
        self.catalog_status.set(
            f"{len(apps)} Discord applications. Type a name, executable, or application ID."
        )
        self._push_art()
        self._prefer_detection_path()
        current = self.client_id.get().strip()
        app = self._apps_by_id.get(current)
        if not app or self.app_choice.get().strip():
            return
        self.app_choice.set(app["label"])
        if not app["exes"]:
            return
        self.exe_box["values"] = app["exes"]
        self.exe_box.configure(state="readonly")
        saved = self.process.get().strip().casefold()
        chosen = app["exes"][0]
        for exe in app["exes"]:
            if exe.casefold() == saved or os.path.splitext(exe)[0].casefold() == saved:
                chosen = exe
                break
        self.exe_choice.set(chosen)

    def _on_return(self, _event):
        if self.root.focus_get() is self.app_box:
            self._commit_app_query()
            return "break"
        self.apply()
        return "break"

    def _on_app_type(self, event):
        if event.keysym in {"Up", "Down", "Return", "Escape", "Tab", "Left", "Right", "Shift_L", "Shift_R"}:
            return
        self._filter_apps()

    def _filter_apps(self):
        query = self.app_choice.get().strip().casefold()
        if len(query) < 2:
            self.app_box["values"] = ()
            return
        starts = []
        contains = []
        for app in self._apps:
            if app["name"].casefold().startswith(query) or app["label"].casefold().startswith(query):
                starts.append(app["label"])
                if len(starts) >= 60:
                    break
            elif len(contains) < 60 and query in app["search"]:
                contains.append(app["label"])
        matches = starts[:60]
        if len(matches) < 60:
            matches.extend(contains[: 60 - len(matches)])
        self.app_box["values"] = matches

    def _on_app_selected(self, _event=None):
        app = self._apps_by_label.get(self.app_choice.get())
        if app is not None:
            self._apply_app(app)

    def _commit_app_query(self):
        text = self.app_choice.get().strip()
        app = self._apps_by_label.get(text)
        if app is None and text.isdigit():
            app = self._apps_by_id.get(text)
        if app is None:
            self._filter_apps()
            values = list(self.app_box["values"])
            if len(values) == 1:
                app = self._apps_by_label.get(values[0])
                if app is not None:
                    self.app_choice.set(app["label"])
        if app is not None:
            self._apply_app(app)
            return
        if self.app_box["values"]:
            self.app_box.event_generate("<Down>")

    def _apply_app(self, app):
        self.client_id.set(app["id"])
        self.title.set(app["name"])
        exes = app["exes"]
        self.exe_box["values"] = exes
        if exes:
            self.exe_choice.set(exes[0])
            self.process.set(exes[0].lstrip(">"))
            self.exe_box.configure(state="readonly")
        else:
            self.exe_choice.set("")
            self.process.set(app["name"][:80].rstrip(" ."))
            self.exe_box.configure(state="disabled")
            if not self.proc or self.proc.poll() is not None:
                self.status.set(
                    f"{app['name']} has no Windows executable in Discord's list, so Discord will not show its game card for this process."
                )

    def _on_exe_selected(self, _event=None):
        exe = self.exe_choice.get().strip()
        if exe:
            self.process.set(exe)

    def _load(self):
        data = {}
        try:
            with open(SETTINGS_PATH, "r", encoding="utf-8") as handle:
                loaded = json.load(handle)
            if isinstance(loaded, dict):
                data = loaded
        except (OSError, json.JSONDecodeError):
            data = {}
        self.title.set(data.get("title") or "Direct3D")
        self.process.set(data.get("process") or "Direct3D Window")
        self.client_id.set(data.get("client_id") or "")
        self.details.set(data.get("details") or "Empty window")
        self.state.set(data.get("state") or "")

    def _save(self):
        os.makedirs(APP_DIR, exist_ok=True)
        payload = {
            "title": self.title.get(),
            "process": self.process.get(),
            "client_id": self.client_id.get().strip(),
            "details": self.details.get(),
            "state": self.state.get(),
        }
        with open(SETTINGS_PATH, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, indent=2)

    def _values(self):
        title = self.title.get().strip() or "Direct3D"
        details = self.details.get().strip()
        state = self.state.get().strip()
        client_id = self.client_id.get().strip()
        filename = resolve_launch_relative(self.process.get())
        return title, filename, client_id, details, state

    def _ui(self, fn):
        try:
            if self.root.winfo_exists():
                self.root.after(0, fn)
        except self.tk.TclError:
            pass

    def _prefer_detection_path(self):
        """Replace a bare file name with the folder path Discord actually matches."""
        app = self._apps_by_id.get(self.client_id.get().strip())
        if not app or not app["exes"]:
            return
        current = self.process.get().strip().replace("\\", "/").casefold().lstrip(">")
        for pattern in app["exes"]:
            shown = pattern.lstrip(">")
            base = shown.replace("\\", "/").rsplit("/", 1)[-1].casefold()
            stem = os.path.splitext(base)[0]
            if current not in {shown.replace("\\", "/").casefold(), base, stem}:
                continue
            full = shown.replace("/", "\\")
            if self.process.get().strip().replace("/", "\\").casefold() == full.casefold():
                return
            self.exe_box["values"] = app["exes"]
            self.exe_box.configure(state="readonly")
            self.exe_choice.set(pattern)
            self.process.set(shown)
            if self.proc and self.proc.poll() is None:
                self.status.set("Discord matches this game by its folder. Apply again to relaunch it there.")
            return

    def _art_for(self, client_id):
        app = self._apps_by_id.get((client_id or "").strip())
        if not app:
            return "", "", ""
        return app["name"], app.get("icon_hash") or "", app.get("cover_hash") or ""

    def _send(self, proc, title, client_id, details, state, app_name="", icon_hash_value="", cover_hash_value=""):
        if not proc.stdin:
            return
        payload = {
            "title": title,
            "client_id": client_id,
            "details": details,
            "state": state,
            "app_name": app_name,
            "icon_hash": icon_hash_value,
            "cover_hash": cover_hash_value,
        }
        proc.stdin.write((json.dumps(payload) + "\n").encode("utf-8"))
        proc.stdin.flush()

    def _push_art(self):
        if _shutting_down.is_set() or not self.proc or self.proc.poll() is not None:
            return
        client_id = self.client_id.get().strip()
        app_name, icon_hash_value, cover_hash_value = self._art_for(client_id)
        if not icon_hash_value and not cover_hash_value:
            return
        try:
            self._send(
                self.proc,
                self.title.get().strip() or "Direct3D",
                client_id,
                self.details.get().strip(),
                self.state.get().strip(),
                app_name,
                icon_hash_value,
                cover_hash_value,
            )
        except OSError:
            pass

    def _watch(self, proc):
        stderr_parts = []

        def read_stdout():
            for raw in proc.stdout:
                line = raw.decode("utf-8", "replace").strip()
                if not line:
                    continue
                try:
                    msg = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if isinstance(msg, dict):
                    self._ui(lambda m=msg: self._on_msg(m))

        def read_stderr():
            for raw in proc.stderr:
                stderr_parts.append(raw)

        threading.Thread(target=read_stdout, daemon=True).start()
        threading.Thread(target=read_stderr, daemon=True).start()

        def wait():
            code = proc.wait()
            err = b"".join(stderr_parts).decode("utf-8", "replace").strip()

            def finish():
                if self.proc is not proc:
                    return
                path = self.launched_path
                self.proc = None
                self.exe_name = ""
                self.launched_path = ""
                delete_runtime_file(path)
                self.stop_button.state(["disabled"])
                if code != 0 and not self._error:
                    tail = err.splitlines()[-1] if err else f"The window exited ({code})."
                    self.status.set(tail)
                elif code == 0 and not self._error:
                    self.status.set("Window closed.")
                    self.path.set("")

            self._ui(finish)

        threading.Thread(target=wait, daemon=True).start()

    def _on_msg(self, msg):
        event = msg.get("event")
        if event == "ready":
            self._error = False
            exe = msg.get("exe") or ""
            self.path.set(exe)
            self.status.set(f"Window is open (pid {msg.get('pid')}).")
            self.stop_button.state(["!disabled"])
        elif event == "error":
            self._error = True
            self.status.set(msg.get("message") or "The window failed.")
        elif event == "closed":
            if not self._error:
                self.status.set("Window closed.")
        elif event == "discord":
            if msg.get("ok"):
                self.discord_status.set("Advertising to Discord.")
            else:
                self.discord_status.set(msg.get("error") or "Not advertising.")

    def copy_path(self):
        path = self.path.get()
        if not path:
            return
        self.root.clipboard_clear()
        self.root.clipboard_append(path)
        self.status.set("Copied the executable path.")

    def apply(self):
        if self._busy:
            return
        try:
            title, filename, client_id, details, state = self._values()
        except ValueError as exc:
            self.messagebox.showerror("Process name", str(exc))
            return
        if client_id and not client_id.isdigit():
            self.messagebox.showerror(
                "Application ID",
                "Paste the numeric application ID from the Discord Developer Portal.",
            )
            return
        self._save()
        app_name, icon_hash_value, cover_hash_value = self._art_for(client_id)
        running = self.proc is not None and self.proc.poll() is None
        if running and self.exe_name.lower() == filename.lower():
            try:
                self._send(
                    self.proc, title, client_id, details, state, app_name, icon_hash_value, cover_hash_value
                )
            except OSError as exc:
                self.status.set(str(exc))
                return
            self.status.set("Updated the open window.")
            return
        self._busy = True
        self.apply_button.state(["disabled"])
        try:
            self._restart(filename, title, client_id, details, state, app_name, icon_hash_value, cover_hash_value)
        finally:
            self._busy = False
            self.apply_button.state(["!disabled"])

    def _restart(self, filename, title, client_id, details, state, app_name, icon_hash_value, cover_hash_value):
        self.stop()
        self._error = False
        self.status.set("Starting the Direct3D window…")
        self.discord_status.set("Discord activity is idle.")
        self.root.update_idletasks()
        launched = os.path.join(RUNTIME_DIR, filename)
        try:
            proc = start_window(
                filename, title, client_id, details, state, app_name, icon_hash_value, cover_hash_value
            )
        except Exception as exc:
            delete_runtime_file(launched)
            self.status.set(str(exc))
            self.messagebox.showerror("Could not start the window", str(exc))
            return
        self.proc = proc
        self.exe_name = filename
        self.launched_path = launched
        self.stop_button.state(["!disabled"])
        self._watch(proc)
        try:
            self._send(proc, title, client_id, details, state, app_name, icon_hash_value, cover_hash_value)
        except OSError:
            pass

    def stop(self):
        proc = self.proc
        path = self.launched_path
        if proc and proc.poll() is None:
            try:
                if proc.stdin:
                    proc.stdin.close()
            except OSError:
                pass
            try:
                proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                proc.terminate()
                try:
                    proc.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    try:
                        proc.wait(timeout=2)
                    except subprocess.TimeoutExpired:
                        pass
        self.proc = None
        self.exe_name = ""
        self.launched_path = ""
        delete_runtime_file(path)
        try:
            self.stop_button.state(["disabled"])
            if path:
                self.path.set("")
        except self.tk.TclError:
            pass

    def shutdown(self):
        if self._shut_down:
            return
        self._shut_down = True
        _shutting_down.set()
        try:
            self.stop()
        except Exception:
            pass
        remove_app_dir()
        time.sleep(0.3)
        remove_app_dir()

    def _on_close(self):
        self.shutdown()
        self.root.destroy()

    def run(self):
        self.root.mainloop()


def run_gui():
    enable_dpi()
    panel = Panel()
    try:
        panel.run()
    finally:
        panel.shutdown()


def main():
    try:
        if "--window" in sys.argv:
            return run_window()
        run_gui()
        return 0
    except Exception:
        if "--window" not in sys.argv:
            import traceback
            ctypes.windll.user32.MessageBoxW(None, traceback.format_exc()[:2000], "Direct3D Discord window", 0x10)
        raise


if __name__ == "__main__":
    import multiprocessing
    multiprocessing.freeze_support()
    raise SystemExit(main())
