import ctypes
import random
import threading
import time
import tkinter as tk
from dataclasses import dataclass
from tkinter import ttk
from typing import Callable, Optional, Tuple


if not hasattr(ctypes, "WinDLL"):
    raise OSError("auto_j_clicker requires Windows (ctypes.WinDLL is unavailable on this platform).")


USER32 = ctypes.WinDLL("user32", use_last_error=True)
USER32.MapVirtualKeyW.argtypes = (ctypes.c_uint, ctypes.c_uint)
USER32.MapVirtualKeyW.restype = ctypes.c_uint

INPUT_KEYBOARD = 1
KEYEVENTF_KEYUP = 0x0002
KEYEVENTF_SCANCODE = 0x0008
VK_J = 0x4A

ULONG_PTR = ctypes.c_ulonglong if ctypes.sizeof(ctypes.c_void_p) == 8 else ctypes.c_ulong
DEFAULT_HOLD_RANGE = (0.04, 0.12)
MIN_WAIT_TIME = 0.05
WAIT_SLICE = 0.1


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

_KEY_EVENT_CACHE = {}


@dataclass(frozen=True)
class KeyPressConfig:
    interval: float
    jitter: float
    hold_range: Tuple[float, float] = DEFAULT_HOLD_RANGE

    def sanitized(self) -> "KeyPressConfig":
        interval = max(MIN_WAIT_TIME, float(self.interval))
        jitter = max(0.0, float(self.jitter))
        low, high = self.hold_range
        try:
            low = float(low)
            high = float(high)
        except (TypeError, ValueError):
            low, high = DEFAULT_HOLD_RANGE
        if high < low:
            low, high = high, low
        low = max(0.0, low)
        if high <= low:
            high = low + 0.01
        cls = type(self)
        return cls(interval=interval, jitter=jitter, hold_range=(low, high))


class SharedConfig:
    """Thread-safe container so the worker never touches Tk variables."""

    def __init__(self, initial: KeyPressConfig):
        self._lock = threading.Lock()
        self._config = initial.sanitized()

    def get(self) -> KeyPressConfig:
        with self._lock:
            return self._config

    def update(self, config: KeyPressConfig) -> KeyPressConfig:
        sanitized = config.sanitized()
        with self._lock:
            self._config = sanitized
        debug_print(
            f"Config updated: interval={sanitized.interval:.2f}s, jitter={sanitized.jitter:.2f}s, "
            f"hold={sanitized.hold_range[0]:.3f}-{sanitized.hold_range[1]:.3f}s"
        )
        return sanitized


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


def _get_input_buffers(vk_code: int):
    cached = _KEY_EVENT_CACHE.get(vk_code)
    if cached:
        return cached

    scan_code = USER32.MapVirtualKeyW(vk_code, 0)
    use_vk = scan_code == 0
    press = _create_keyboard_input(vk_code, scan_code, use_vk, is_key_up=False)
    release = _create_keyboard_input(vk_code, scan_code, use_vk, is_key_up=True)
    press_buf = (INPUT * 1)(press)
    release_buf = (INPUT * 1)(release)
    mode = "vk" if use_vk else "scan"
    debug_print(f"Prepared cached inputs for vk=0x{vk_code:02X}, scan=0x{scan_code:02X}, mode={mode}")
    _KEY_EVENT_CACHE[vk_code] = (press_buf, release_buf, mode)
    return _KEY_EVENT_CACHE[vk_code]


def _log_send_input_failure(phase: str, sent_count: int) -> bool:
    error_code = ctypes.get_last_error()
    try:
        error_msg = ctypes.WinError(error_code).strerror
    except OSError:
        error_msg = "Unknown error"
    debug_print(f"SendInput ({phase}) failed: sent={sent_count}, error={error_code} ({error_msg})")
    return False


def send_key_press(vk_code: int, hold_time: float) -> bool:
    """Send a single key press (down + up) using cached INPUT buffers."""
    press_buf, release_buf, mode = _get_input_buffers(vk_code)
    hold_time = max(0.0, float(hold_time))

    debug_print(f"Sending key 0x{vk_code:02X} in {mode} mode; hold {hold_time * 1000:.0f} ms")
    ctypes.set_last_error(0)
    sent_down = USER32.SendInput(1, press_buf, ctypes.sizeof(INPUT))
    if sent_down != 1:
        return _log_send_input_failure("key down", sent_down)

    if hold_time:
        time.sleep(hold_time)

    ctypes.set_last_error(0)
    sent_up = USER32.SendInput(1, release_buf, ctypes.sizeof(INPUT))
    if sent_up != 1:
        return _log_send_input_failure("key up", sent_up)

    debug_print("SendInput succeeded")
    return True


class KeyPressWorker(threading.Thread):
    """Background worker that fires a key on a fixed interval."""

    def __init__(self, config_getter: Callable[[], KeyPressConfig], key_code: int = VK_J):
        super().__init__(name="KeyPressWorker")
        self._config_getter = config_getter
        self._vk_code = key_code
        self._active = threading.Event()
        self._stop_event = threading.Event()

    def run(self) -> None:
        debug_print("Worker thread started")
        while not self._stop_event.is_set():
            if not self._active.wait(timeout=WAIT_SLICE):
                continue

            config = self._safe_get_config()
            wait_time = config.interval + random.uniform(-config.jitter, config.jitter)
            wait_time = max(MIN_WAIT_TIME, wait_time)
            debug_print(
                f"Scheduled next key press: wait {wait_time:.2f}s (base {config.interval:.2f}s +/- {config.jitter:.2f}s)"
            )

            wait_remaining = wait_time
            while wait_remaining > 0 and not self._stop_event.is_set():
                if not self._active.is_set():
                    break
                chunk = min(WAIT_SLICE, wait_remaining)
                if self._stop_event.wait(timeout=chunk):
                    break
                wait_remaining -= chunk

            if self._stop_event.is_set():
                break
            if not self._active.is_set():
                debug_print("Worker paused before triggering key")
                continue

            hold_time = random.uniform(*config.hold_range)
            debug_print(f"Triggering key 0x{self._vk_code:02X}, hold {hold_time * 1000:.0f} ms")
            success = send_key_press(self._vk_code, hold_time)
            debug_print(f"SendInput returned success={success}")

        debug_print("Worker thread exiting")

    def _safe_get_config(self) -> KeyPressConfig:
        try:
            payload = self._config_getter()
        except Exception as exc:
            debug_print(f"Failed to fetch config from GUI thread: {exc!r}; using defaults")
            return KeyPressConfig(interval=5.0, jitter=1.0).sanitized()

        try:
            if isinstance(payload, KeyPressConfig):
                return payload.sanitized()
            if isinstance(payload, dict):
                return KeyPressConfig(
                    interval=payload.get("interval", 5.0),
                    jitter=payload.get("jitter", 1.0),
                    hold_range=payload.get("hold_range", DEFAULT_HOLD_RANGE),
                ).sanitized()
            if isinstance(payload, (tuple, list)):
                interval = payload[0]
                jitter = payload[1] if len(payload) > 1 else 0.0
                hold_range = payload[2] if len(payload) > 2 else DEFAULT_HOLD_RANGE
                return KeyPressConfig(interval=interval, jitter=jitter, hold_range=hold_range).sanitized()
            return KeyPressConfig(interval=float(payload), jitter=0.0).sanitized()
        except (TypeError, ValueError) as exc:
            debug_print(f"Invalid config payload {payload!r}: {exc}; falling back to defaults")
            return KeyPressConfig(interval=5.0, jitter=1.0).sanitized()

    def start_pressing(self) -> None:
        if self._stop_event.is_set():
            debug_print("Worker is stopping; start request ignored")
            return
        debug_print("Worker start requested")
        self._active.set()

    def pause_pressing(self) -> None:
        debug_print("Worker pause requested")
        self._active.clear()

    def is_active(self) -> bool:
        return self._active.is_set()

    def request_stop(self) -> None:
        debug_print("Worker stop requested")
        self._stop_event.set()
        self._active.set()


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

    shared_config = SharedConfig(KeyPressConfig(interval=5.0, jitter=1.0))
    worker = KeyPressWorker(config_getter=shared_config.get, key_code=VK_J)
    worker.start()

    def read_config_values() -> Optional[KeyPressConfig]:
        try:
            interval = float(interval_var.get())
        except ValueError:
            return None
        if interval <= 0:
            return None
        try:
            jitter = float(jitter_var.get())
        except ValueError:
            return None
        if jitter < 0:
            return None
        return KeyPressConfig(interval=interval, jitter=jitter)

    def parse_inputs() -> Optional[KeyPressConfig]:
        try:
            interval = float(interval_var.get())
        except ValueError:
            status_var.set("Interval must be a number")
            debug_print(f"Invalid interval input: {interval_var.get()!r}")
            return None
        if interval <= 0:
            status_var.set("Interval must be > 0")
            debug_print(f"Non-positive interval provided: {interval}")
            return None
        try:
            jitter = float(jitter_var.get())
        except ValueError:
            status_var.set("Jitter must be a number")
            debug_print(f"Invalid jitter input: {jitter_var.get()!r}")
            return None
        if jitter < 0:
            status_var.set("Jitter must be >= 0")
            debug_print(f"Negative jitter provided: {jitter}")
            return None
        return KeyPressConfig(interval=interval, jitter=jitter)

    def silent_update(*_):
        config = read_config_values()
        if config is not None:
            shared_config.update(config)

    interval_var.trace_add("write", silent_update)
    jitter_var.trace_add("write", silent_update)

    def toggle_worker():
        config = parse_inputs()
        if config is None:
            return
        sanitized = shared_config.update(config)
        if worker.is_active():
            worker.pause_pressing()
            status_var.set("Paused")
            toggle_btn.config(text="Start")
            debug_print("Auto key pressing paused via GUI")
        else:
            worker.start_pressing()
            status_var.set(f"Running ~{sanitized.interval:.2f}s +/- {sanitized.jitter:.2f}s")
            toggle_btn.config(text="Pause")
            debug_print("Auto key pressing started via GUI")

    def on_close():
        debug_print("Exit requested")
        worker.pause_pressing()
        worker.request_stop()
        worker.join(timeout=2.0)
        if worker.is_alive():
            debug_print("Worker thread did not exit cleanly within timeout")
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
