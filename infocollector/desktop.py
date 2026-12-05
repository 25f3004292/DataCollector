"""Desktop app: the dashboard in its own window, with Start-menu / Desktop shortcuts.

`infocollector app`:
  * starts the local server in the background (or reuses one that is already running),
  * opens it in a standalone app window (Microsoft Edge / Chrome "app mode": no address bar, no tabs, its own
    taskbar entry, its own browser profile so it never mixes with your normal browsing),
  * the server runs as its own background process and stops by itself a few minutes after the last window
    closes (never while research is running).

`infocollector app --install` creates "OpenShelf" shortcuts on the Desktop and in the Start menu that
launch it without a console window. `--uninstall` removes them.
"""

from __future__ import annotations

import os
import shutil
import socket
import struct
import subprocess
import sys
import time
import urllib.request
import zlib
from pathlib import Path

from . import config

APP_NAME = "OpenShelf"
OLD_NAMES = ("Research Collector",)  # earlier shortcut names, removed on install/uninstall
DEFAULT_PORT = 8765


# ------------------------------------------------------------------ browser in app mode

def find_app_browser() -> str | None:
    env = os.environ
    candidates = [
        Path(env.get("ProgramFiles(x86)", r"C:\Program Files (x86)")) / "Microsoft/Edge/Application/msedge.exe",
        Path(env.get("ProgramFiles", r"C:\Program Files")) / "Microsoft/Edge/Application/msedge.exe",
        Path(env.get("ProgramFiles", r"C:\Program Files")) / "Google/Chrome/Application/chrome.exe",
        Path(env.get("ProgramFiles(x86)", r"C:\Program Files (x86)")) / "Google/Chrome/Application/chrome.exe",
        Path(env.get("LOCALAPPDATA", "")) / "Google/Chrome/Application/chrome.exe",
        Path("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"),
        Path("/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge"),
    ]
    for c in candidates:
        if c.is_file():
            return str(c)
    for name in ("msedge", "microsoft-edge", "google-chrome", "chromium", "chromium-browser", "chrome"):
        if shutil.which(name):
            return shutil.which(name)
    return None


def _server_alive(port: int) -> bool:
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/status", timeout=1.5) as r:
            return r.status == 200 and b"provider" in r.read(4096)
    except Exception:
        return False


def _port_free(port: int) -> bool:
    with socket.socket() as s:
        try:
            s.bind(("127.0.0.1", port))
            return True
        except OSError:
            return False


IDLE_EXIT_SECONDS = 300  # windows poll every 20 s (about once a minute when minimised), so 5 min is safe


def _spawn_server(port: int) -> None:
    """Start the dashboard as its own background process. It is NOT tied to the browser process: Edge often hands
    a new window to an already-running background Edge and exits at once, which must not stop the app."""
    exe = Path(sys.executable)
    pyw = exe.with_name("pythonw.exe")
    python = pyw if pyw.exists() else exe
    logs = config.HOME / "logs"
    logs.mkdir(parents=True, exist_ok=True)
    log = open(logs / "server.log", "a", encoding="utf-8")  # noqa: SIM115 - handed to the child process
    log.write(f"\n--- starting dashboard on port {port} at {time.strftime('%Y-%m-%d %H:%M:%S')}\n")
    log.flush()
    args = [str(python), "-m", "infocollector.cli", "--home", str(config.HOME), "dashboard", "--no-browser",
            "--port", str(port), "--exit-when-idle", str(IDLE_EXIT_SECONDS)]
    kw: dict = dict(stdout=log, stderr=log, stdin=subprocess.DEVNULL, cwd=str(Path(__file__).resolve().parent.parent))
    if os.name == "nt":
        kw["creationflags"] = 0x00000008 | 0x00000200 | 0x08000000  # DETACHED | NEW_PROCESS_GROUP | NO_WINDOW
    else:
        kw["start_new_session"] = True
    subprocess.Popen(args, **kw)


def _message(text: str) -> None:
    """Visible error even when launched without a console (pythonw from the Start menu)."""
    print(text, file=sys.stderr)
    if os.name == "nt":
        try:
            import ctypes

            ctypes.windll.user32.MessageBoxW(None, text, APP_NAME, 0x10)
        except Exception:
            pass


def run_app(port: int = DEFAULT_PORT) -> int:
    """Make sure the server is running (start it in the background if not), then open the app window."""
    _quiet_if_windowless()
    if not _server_alive(port):
        if not _port_free(port):
            port = next(p for p in range(port + 1, port + 50) if _port_free(p) or _server_alive(p))
        if not _server_alive(port):
            _spawn_server(port)
            for _ in range(300):  # up to 30 s (first start imports a lot)
                if _server_alive(port):
                    break
                time.sleep(0.1)
            else:
                _message(f"{APP_NAME} could not start its local server.\n\n"
                         f"Details are in:\n{config.HOME / 'logs' / 'server.log'}")
                return 1
    url = f"http://127.0.0.1:{port}/"
    browser = find_app_browser()
    if browser:
        profile = config.HOME / "app-window"
        profile.mkdir(parents=True, exist_ok=True)
        subprocess.Popen([browser, f"--app={url}", f"--user-data-dir={profile}", "--window-size=1360,880",
                          "--no-first-run", "--no-default-browser-check", "--disable-features=Translate"])
    else:
        import webbrowser

        webbrowser.open(url)
    return 0


def _quiet_if_windowless() -> None:
    """Under pythonw.exe there is no console: send output to the log folder instead of nowhere."""
    if sys.stdout is None or sys.stderr is None:
        logs = config.HOME / "logs"
        logs.mkdir(parents=True, exist_ok=True)
        f = open(logs / "app.log", "a", encoding="utf-8", buffering=1)  # noqa: SIM115 - lives for the process
        sys.stdout = sys.stdout or f
        sys.stderr = sys.stderr or f


# ------------------------------------------------------------------ icon (generated, no image libraries)

def _png(size: int, pixels) -> bytes:
    def chunk(tag: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)

    raw = b"".join(b"\x00" + bytes(c for x in range(size) for c in pixels(x, y)) for y in range(size))
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", size, size, 8, 6, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw, 9)) + chunk(b"IEND", b""))


def _icon_pixels(size: int):
    """Violet rounded square with three white bars (the app's logo), anti-aliased edges."""
    r = size * 0.22
    top, bot = (139, 92, 246), (99, 102, 241)
    bars = [(0.28, 0.30, 0.72), (0.45, 0.42, 0.72), (0.62, 0.54, 0.72)]  # x, top, bottom (fractions)
    bw = 0.10

    def inside_round(x, y):
        cx = min(max(x, r), size - r)
        cy = min(max(y, r), size - r)
        d = ((x - cx) ** 2 + (y - cy) ** 2) ** 0.5
        return max(0.0, min(1.0, r - d + 0.5)) if (x < r or x > size - r) and (y < r or y > size - r) else 1.0

    def px(x, y):
        a = inside_round(x + 0.5, y + 0.5)
        t = y / max(1, size - 1)
        col = tuple(int(top[i] * (1 - t) + bot[i] * t) for i in range(3))
        fx, fy = (x + 0.5) / size, (y + 0.5) / size
        if any(bx <= fx <= bx + bw and by <= fy <= be for bx, by, be in bars):
            col = (255, 255, 255)
        return (*col, int(255 * a))

    return px


def write_icon(path: Path) -> Path:
    sizes = [256, 64, 48, 32, 16]
    images = [_png(s, _icon_pixels(s)) for s in sizes]
    header = struct.pack("<HHH", 0, 1, len(sizes))
    offset = 6 + 16 * len(sizes)
    entries = b""
    for s, img in zip(sizes, images):
        entries += struct.pack("<BBBBHHII", s % 256, s % 256, 0, 0, 1, 32, len(img), offset)
        offset += len(img)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(header + entries + b"".join(images))
    return path


# ------------------------------------------------------------------ shortcuts (Windows)

def _ps(script: str) -> str:
    r = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
                       capture_output=True, text=True, timeout=60)
    if r.returncode != 0:
        raise RuntimeError(r.stderr.strip() or r.stdout.strip())
    return r.stdout.strip()


def shortcut_paths(name: str = APP_NAME) -> list[Path]:
    desktop = _ps("[Environment]::GetFolderPath('Desktop')")
    programs = _ps("[Environment]::GetFolderPath('Programs')")
    return [Path(desktop) / f"{name}.lnk", Path(programs) / f"{name}.lnk"]


def _remove_old_shortcuts() -> list[Path]:
    removed = []
    for old in OLD_NAMES:
        for lnk in shortcut_paths(old):
            if lnk.exists():
                lnk.unlink()
                removed.append(lnk)
    return removed


def install_shortcuts() -> list[Path]:
    if os.name != "nt":
        raise RuntimeError("shortcuts are only created on Windows; run `infocollector app` to open the app")
    exe = Path(sys.executable)
    pythonw = exe.with_name("pythonw.exe") if exe.with_name("pythonw.exe").exists() else exe
    icon = write_icon(config.HOME / "app-icon.ico")
    project = Path(__file__).resolve().parent.parent
    args = f'-m infocollector.cli --home "{config.HOME}" app'
    _remove_old_shortcuts()
    made = []
    for lnk in shortcut_paths():
        lnk.parent.mkdir(parents=True, exist_ok=True)
        q = lambda p: str(p).replace("'", "''")  # noqa: E731 - PowerShell single-quote escaping
        _ps("$s=(New-Object -ComObject WScript.Shell).CreateShortcut('" + q(lnk) + "');"
            "$s.TargetPath='" + q(pythonw) + "';$s.Arguments='" + q(args) + "';"
            "$s.WorkingDirectory='" + q(project) + "';$s.IconLocation='" + q(icon) + "';"
            "$s.Description='OpenShelf: collect and chat with research papers';$s.Save()")
        made.append(lnk)
    return made


def uninstall_shortcuts() -> list[Path]:
    removed = _remove_old_shortcuts()
    for lnk in shortcut_paths():
        if lnk.exists():
            lnk.unlink()
            removed.append(lnk)
    return removed
