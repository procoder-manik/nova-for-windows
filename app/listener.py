"""NOVA launcher (tiny). Makes sure the Nova background app is running and passes it a command.

Used by: Desktop/Start-menu shortcut (--open), Windows startup (no args = start hidden),
and a scheduled task every 5 minutes (restarts Nova if it was closed).
"""
import os
import socket
import subprocess
import sys
import time
from pathlib import Path

BRAIN_PORT = 47613
APP_DIR = Path(__file__).resolve().parent


def ask(cmd, timeout=2.0):
    """Send a command; returns the reply ('ok') or None if Nova isn't answering."""
    try:
        with socket.create_connection(("127.0.0.1", BRAIN_PORT), timeout=timeout) as c:
            c.settimeout(timeout)
            c.sendall((cmd + "\n").encode())
            return c.recv(64).decode(errors="ignore").strip() or None
    except Exception:
        return None


def kill_stuck():
    pidf = Path(os.environ.get("APPDATA", "")) / "Nova" / "nova.pid"
    try:
        pid = int(pidf.read_text())
        subprocess.run(["taskkill", "/PID", str(pid), "/F"], capture_output=True, creationflags=0x08000000)
        time.sleep(1)
    except Exception:
        pass


def ui_alive():
    try:
        socket.create_connection(("127.0.0.1", 47614), timeout=1).close()
        return True
    except Exception:
        return False


def main():
    cmd = "open" if "--open" in sys.argv else ("activate" if "--activate" in sys.argv else "ping")
    if ask(cmd):
        # Nova answered; make sure its dashboard is really up too, otherwise restart it
        for _ in range(12):
            if ui_alive():
                return
            time.sleep(0.5)
    # not answering: maybe frozen -> kill, then (re)start
    kill_stuck()
    pyw = Path(sys.executable).with_name("pythonw.exe")
    args = [str(pyw if pyw.exists() else sys.executable), str(APP_DIR / "nova.py")]
    if cmd != "ping":
        args.append("--" + cmd)
    subprocess.Popen(args, cwd=str(APP_DIR), creationflags=0x08000000)


if __name__ == "__main__":
    main()
