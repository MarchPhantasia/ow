import ctypes
import random
import threading
import time
import tkinter as tk
from tkinter import ttk


USER32 = ctypes.WinDLL("user32", use_last_error=True)
USER32.MapVirtualKeyW.argtypes = (ctypes.c_uint, ctypes.c_uint)
USER32.MapVirtualKeyW.restype = ctypes.c_uint

INPUT_KEYBOARD = 1
KEYEVENTF_KEYUP = 0x0002
KEYEVENTF_SCANCODE = 0x0008
VK_J = 0x4A

ULONG_PTR = ctypes.c_ulonglong if ctypes.sizeof(ctypes.c_void_p) == 8 else ctypes.c_ulong
DEFAULT_HOLD_RANGE = (0.04, 0.12)


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [
        ("wVk", ctypes.c_ushort),
        ("wScan", ctypes.c_ushort),
        ("dwFlags", ctypes.c_uint),
        ("time", ctypes.c_uint),
        ("dwExtraInfo", ULONG_PTR),
    ]


class MOUSEINPUT(ctypes.Structure):
    _fields_ = [
        ("dx", ctypes.c_long),
        ("dy", ctypes.c_long),
        ("mouseData", ctypes.c_uint),
        ("dwFlags", ctypes.c_uint),
        ("time", ctypes.c_uint),
        ("dwExtraInfo", ULONG_PTR),
    ]


class HARDWAREINPUT(ctypes.Structure):
    _fields_ = [
        ("uMsg", ctypes.c_uint),
        ("wParamL", ctypes.c_ushort),
        ("wParamH", ctypes.c_ushort),
    ]


class _INPUTUNION(ctypes.Union):
    _fields_ = [
        ("ki", KEYBDINPUT),
        ("mi", MOUSEINPUT),
        ("hi", HARDWAREINPUT),
    ]


class INPUT(ctypes.Structure):
    _fields_ = [
        ("type", ctypes.c_uint),
        ("union", _INPUTUNION),
    ]
    _anonymous_ = ("union",)

USER32.SendInput.argtypes = (ctypes.c_uint, ctypes.POINTER(INPUT), ctypes.c_int)
USER32.SendInput.restype = ctypes.c_uint


def debug_print(*args):
    """Thread-safe print helper."""
    print("[auto_j_clicker]", *args, flush=True)


def _create_keyboard_input(vk_code: int, scan_code: int, use_vk: bool, is_key_up: bool) -> INPUT:
    event = INPUT()
    event.type = INPUT_KEYBOARD
    event.ki.wVk = vk_code if use_vk else 0
    event.ki.wScan = 0 if use_vk else scan_code
    flags = KEYEVENTF_KEYUP if is_key_up else 0
    if not use_vk:
        flags |= KEYEVENTF_SCANCODE
    event.ki.dwFlags = flags
    event.ki.time = 0
    event.ki.dwExtraInfo = 0
    return event


def send_key_press(vk_code: int, hold_time: float) -> bool:
    """Send a single key press (down + up) using Win32 SendInput."""
    scan_code = USER32.MapVirtualKeyW(vk_code, 0)
    if scan_code == 0:
        debug_print("MapVirtualKeyW returned 0; falling back to virtual-key mode")
        use_vk = True
    else:
        use_vk = False

    debug_print(f"Preparing key press: vk=0x{vk_code:02X}, scan=0x{scan_code:02X}, mode={'vk' if use_vk else 'scan'}")

    press = _create_keyboard_input(vk_code, scan_code, use_vk, is_key_up=False)
    release = _create_keyboard_input(vk_code, scan_code, use_vk, is_key_up=True)

    sent_down = USER32.SendInput(1, (INPUT * 1)(press), ctypes.sizeof(INPUT))
    if sent_down != 1:
        error_code = ctypes.get_last_error()
        try:
            error_msg = ctypes.WinError(error_code).strerror
        except OSError:
            error_msg = "Unknown error"
        debug_print(f"SendInput (key down) failed: sent={sent_down}, error={error_code} ({error_msg})")
        return False

    debug_print(f"Holding key for {hold_time * 1000:.0f} ms")
    if hold_time > 0:
        time.sleep(hold_time)

    sent_up = USER32.SendInput(1, (INPUT * 1)(release), ctypes.sizeof(INPUT))
    if sent_up != 1:
        error_code = ctypes.get_last_error()
        try:
            error_msg = ctypes.WinError(error_code).strerror
        except OSError:
            error_msg = "Unknown error"
        debug_print(f"SendInput (key up) failed: sent={sent_up}, error={error_code} ({error_msg})")
        return False

    debug_print("SendInput succeeded")
    return True


class KeyPressWorker(threading.Thread):
    """Background worker that fires the J key on a fixed interval."""

    def __init__(self, config_getter, stop_event):
        super().__init__(daemon=True)
        self._config_getter = config_getter
        self._stop_event = stop_event
        self._active = threading.Event()

    def run(self) -> None:
        while not self._stop_event.is_set():
            if not self._active.wait(timeout=0.1):
                continue

            try:
                config = self._config_getter()
                base_interval = max(0.05, float(config.get("interval", 1.0)))
                jitter = max(0.0, float(config.get("jitter", 0.0)))
            except (ValueError, TypeError):
                base_interval = 1.0
                jitter = 0.0

            wait_time = base_interval + random.uniform(-jitter, jitter)
            wait_time = max(0.05, wait_time)
            debug_print(
                f"Scheduled next key press: wait {wait_time:.2f}s (base {base_interval:.2f}s +/- {jitter:.2f}s)"
            )

            if self._stop_event.wait(timeout=wait_time):
                break

            if self._active.is_set():
                hold_time = random.uniform(*DEFAULT_HOLD_RANGE)
                debug_print(f"Triggering J key, hold {hold_time * 1000:.0f} ms")
                success = send_key_press(VK_J, hold_time)
                debug_print(f"SendInput returned success={success}")

    def start_pressing(self) -> None:
        debug_print("Worker start requested")
        self._active.set()

    def pause_pressing(self) -> None:
        debug_print("Worker pause requested")
        self._active.clear()

    def is_active(self) -> bool:
        return self._active.is_set()


def build_gui():
    root = tk.Tk()
    root.title("J Key Timer")
    root.attributes("-topmost", True)
    root.resizable(False, False)

    style = ttk.Style()
    try:
        style.theme_use("clam")
    except tk.TclError:
        pass

    interval_var = tk.StringVar(value="5.0")
    jitter_var = tk.StringVar(value="1.0")
    status_var = tk.StringVar(value="Stopped")

    stop_event = threading.Event()
    worker = KeyPressWorker(
        config_getter=lambda: {
            "interval": float(interval_var.get()),
            "jitter": float(jitter_var.get()),
        },
        stop_event=stop_event,
    )
    worker.start()

    def validate_inputs() -> bool:
        try:
            value = float(interval_var.get())
        except ValueError:
            status_var.set("Interval must be a number")
            debug_print(f"Invalid interval input: {interval_var.get()!r}")
            return False
        if value <= 0:
            status_var.set("Interval must be > 0")
            debug_print(f"Non-positive interval provided: {value}")
            return False
        try:
            jitter_value = float(jitter_var.get())
        except ValueError:
            status_var.set("Jitter must be a number")
            debug_print(f"Invalid jitter input: {jitter_var.get()!r}")
            return False
        if jitter_value < 0:
            status_var.set("Jitter must be >= 0")
            debug_print(f"Negative jitter provided: {jitter_value}")
            return False
        return True

    def toggle_worker():
        if not validate_inputs():
            return
        if worker.is_active():
            worker.pause_pressing()
            status_var.set("Paused")
            toggle_btn.config(text="Start")
            debug_print("Auto key pressing paused via GUI")
        else:
            worker.start_pressing()
            base = float(interval_var.get())
            jitter = float(jitter_var.get())
            status_var.set(f"Running ~{base:.2f}s +/- {jitter:.2f}s")
            toggle_btn.config(text="Pause")
            debug_print("Auto key pressing started via GUI")

    def on_close():
        debug_print("Exit requested")
        worker.pause_pressing()
        stop_event.set()
        root.destroy()

    main_frame = ttk.Frame(root, padding=12)
    main_frame.grid(row=0, column=0)

    interval_label = ttk.Label(main_frame, text="Interval (seconds):")
    interval_label.grid(row=0, column=0, sticky="w")

    interval_entry = ttk.Entry(main_frame, textvariable=interval_var, width=10, justify="right")
    interval_entry.grid(row=0, column=1, padx=(8, 0))

    jitter_label = ttk.Label(main_frame, text="Random jitter (+/- seconds):")
    jitter_label.grid(row=1, column=0, sticky="w", pady=(8, 0))

    jitter_entry = ttk.Entry(main_frame, textvariable=jitter_var, width=10, justify="right")
    jitter_entry.grid(row=1, column=1, padx=(8, 0), pady=(8, 0))

    toggle_btn = ttk.Button(main_frame, text="Start", command=toggle_worker, width=12)
    toggle_btn.grid(row=2, column=0, pady=(12, 0), sticky="ew")

    exit_btn = ttk.Button(main_frame, text="Exit", command=on_close, width=12)
    exit_btn.grid(row=2, column=1, pady=(12, 0), padx=(8, 0), sticky="ew")

    status_label = ttk.Label(main_frame, textvariable=status_var, foreground="#007700")
    status_label.grid(row=3, column=0, columnspan=2, pady=(12, 0))

    root.protocol("WM_DELETE_WINDOW", on_close)
    root.mainloop()


if __name__ == "__main__":
    build_gui()
