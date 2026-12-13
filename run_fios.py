#!/usr/bin/env python3
"""Run FIOS on this computer. Everything stays inside this folder.

    python run_fios.py              start FIOS and open the dashboard (http://localhost:8000)
    python run_fios.py --install    also start FIOS at log-in and wake the computer at 08:15 IST on weekdays
    python run_fios.py --uninstall  undo --install
    python run_fios.py --status     is FIOS running, and when did it last lock a list?

First start: makes a Python environment in .venv, installs FIOS's packages there and writes fios.env (your
settings: put your Jev key in it). Data: backend/data (signals database and the ledger: paper record, learning
pool, Jev answers, minute bars). Logs: logs/. Nothing is installed or written outside this folder, except the
log-in/wake entry that --install registers with the operating system (it only points back here).

While FIOS runs it keeps the computer awake on weekdays 08:00-16:45 IST; outside those hours the computer may
sleep. Use Sleep rather than Shut down: with --install the computer wakes itself at 08:15 IST, FIOS catches up on
the night's news in about a minute and locks the day's list at 08:45 as usual.
"""
from __future__ import annotations

import argparse
import json
import os
import platform
import signal
import subprocess
import sys
import time
import urllib.request
import venv
import webbrowser
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent
BACKEND = ROOT / "backend"
VENV = ROOT / ".venv"
ENV_FILE = ROOT / "fios.env"
LOGS = ROOT / "logs"
STORE = BACKEND / "data" / "store"
IST = timezone(timedelta(hours=5, minutes=30))
WINDOWS = platform.system() == "Windows"
MAC = platform.system() == "Darwin"
TASK = "FIOS"
MAC_AGENT = Path.home() / "Library" / "LaunchAgents" / "com.fios.monitor.plist"
WAKE_IST = (8, 15)
AWAKE_FROM, AWAKE_UNTIL = (8, 0), (16, 45)

ENV_TEMPLATE = """# FIOS settings. Lines starting with # are ignored. Keep this file private: never share or upload it.

# Jev (TypeSafe) key: without it FIOS shows no trades ("no Jev, no trade"). The same key as in Vercel.
TYPESAFE_API_KEY=

# Optional, once: the Vercel Blob token, to copy your history (paper record, learning pool, Jev answers) into
# this folder on the next start. After the copy FIOS never uses it; you can then delete the value.
BLOB_READ_WRITE_TOKEN=

# Money plan
FIOS_CAPITAL=15000
FIOS_CAPITAL_SINCE=
FIOS_LEVERAGE=2
FIOS_RULE_SHARE=0.5
FIOS_MARGIN_USE=0.95
FIOS_BROKERAGE_PCT=0.03
FIOS_BROKERAGE_CAP=20
FIOS_HOLIDAYS=

# Optional AI briefs and X posts
OPENROUTER_API_KEY=
X_BEARER_TOKEN=

# 1 = also reachable from your phone on the same Wi-Fi (http://<this computer's address>:8000).
FIOS_LAN=0
FIOS_PORT=8000
"""


def say(msg: str) -> None:
    print(f"[FIOS] {msg}", flush=True)


# ───────────────────────── setup ─────────────────────────

def venv_python(gui: bool = False) -> Path:
    if WINDOWS:
        return VENV / "Scripts" / ("pythonw.exe" if gui else "python.exe")
    return VENV / "bin" / "python"


def ensure_python() -> None:
    if sys.version_info < (3, 11):
        sys.exit(f"FIOS needs Python 3.11 or newer (this is {platform.python_version()}). "
                 "Install it from python.org, then run this again.")


def ensure_venv() -> None:
    stamp = VENV / ".fios-requirements"
    req = (BACKEND / "requirements.txt").read_text()
    if venv_python().exists() and stamp.exists() and stamp.read_text() == req:
        return
    if not venv_python().exists():
        say("First start: making a Python environment in .venv (one time, about a minute)")
        venv.EnvBuilder(with_pip=True, clear=False).create(VENV)
    say("Installing FIOS's packages into .venv")
    env = {**os.environ, "PIP_CACHE_DIR": str(ROOT / ".cache" / "pip"), "PIP_DISABLE_PIP_VERSION_CHECK": "1"}
    subprocess.run([str(venv_python()), "-m", "pip", "install", "-q", "-r", str(BACKEND / "requirements.txt")],
                   check=True, env=env)
    stamp.write_text(req)


def read_env() -> dict[str, str]:
    if not ENV_FILE.exists():
        ENV_FILE.write_text(ENV_TEMPLATE)
        say(f"Wrote your settings file: {ENV_FILE}")
    out = {}
    for line in ENV_FILE.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        v = v.split(" #", 1)[0].strip().strip('"').strip("'")
        if v:
            out[k.strip()] = v
    return out


def import_history(settings: dict[str, str]) -> None:
    tok = settings.get("BLOB_READ_WRITE_TOKEN")
    done = STORE / ".imported-from-vercel"
    if not tok or done.exists():
        return
    say("Copying your history from Vercel Blob into backend/data/store (one time)")
    r = subprocess.run([str(venv_python()), "-m", "app.signals.history_import"], cwd=BACKEND,
                       env={**server_env(settings), "BLOB_READ_WRITE_TOKEN": tok})
    if r.returncode == 0:
        STORE.mkdir(parents=True, exist_ok=True)
        done.write_text(datetime.now().isoformat(timespec="seconds"))
        say("History copied. You can now delete the BLOB_READ_WRITE_TOKEN value from fios.env.")
    else:
        say("History copy failed; FIOS starts anyway and keeps its record here. It retries on the next start.")


# ───────────────────────── run ─────────────────────────

def port(settings: dict[str, str]) -> int:
    return int(settings.get("FIOS_PORT", "8000"))


def health(p: int) -> bool:
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{p}/health", timeout=3) as r:
            return json.loads(r.read()).get("status") == "ok"
    except Exception:  # noqa: BLE001
        return False


def server_env(settings: dict[str, str]) -> dict[str, str]:
    env = {**os.environ, **settings}
    env.pop("BLOB_READ_WRITE_TOKEN", None)   # FIOS keeps its records in this folder
    env.pop("SIGNALS_SERVERLESS", None)      # background sweeps + autopilot
    env["FIOS_LEDGER_DIR"] = str(STORE)
    env["SIGNALS_DB_PATH"] = str(BACKEND / "data" / "signals.db")
    env.setdefault("CORS_ORIGINS", "*")
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    return env


def log_file() -> Path:
    LOGS.mkdir(exist_ok=True)
    cutoff = time.time() - 30 * 86400
    for f in LOGS.glob("fios-*.log"):  # keep a month of logs
        if f.stat().st_mtime < cutoff:
            f.unlink(missing_ok=True)
    return LOGS / f"fios-{datetime.now().strftime('%Y-%m-%d')}.log"


def start_server(settings: dict[str, str]) -> subprocess.Popen:
    host = "0.0.0.0" if settings.get("FIOS_LAN") == "1" else "127.0.0.1"
    log = open(log_file(), "a", encoding="utf-8")  # noqa: SIM115 (open for the server's lifetime)
    log.write(f"\n===== FIOS start {datetime.now().isoformat(timespec='seconds')} =====\n")
    log.flush()
    flags = subprocess.CREATE_NO_WINDOW if WINDOWS else 0
    return subprocess.Popen([str(venv_python()), "-m", "uvicorn", "app.main:app", "--host", host,
                             "--port", str(port(settings)), "--log-level", "warning"],
                            cwd=BACKEND, env=server_env(settings), stdout=log, stderr=subprocess.STDOUT,
                            creationflags=flags)


class KeepAwake:
    """Stop the computer sleeping on weekdays 08:00-16:45 IST while FIOS runs (screen may still turn off)."""

    def __init__(self) -> None:
        self.on = False
        self.proc: subprocess.Popen | None = None

    @staticmethod
    def wanted(now: datetime | None = None) -> bool:
        t = (now or datetime.now(timezone.utc)).astimezone(IST)
        return t.weekday() < 5 and AWAKE_FROM <= (t.hour, t.minute) < AWAKE_UNTIL

    def update(self) -> None:
        want = self.wanted()
        if want == self.on:
            return
        self.on = want
        try:
            if WINDOWS:
                import ctypes
                es_continuous, es_system = 0x80000000, 0x00000001
                ctypes.windll.kernel32.SetThreadExecutionState(es_continuous | (es_system if want else 0))
            elif want:
                cmd = (["caffeinate", "-i", "-w", str(os.getpid())] if MAC else
                       ["systemd-inhibit", "--what=sleep", "--why=FIOS market hours", "sleep", "infinity"])
                self.proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            elif self.proc:
                self.proc.terminate()
                self.proc = None
        except Exception as e:  # noqa: BLE001
            say(f"could not change sleep setting: {e}")

    def release(self) -> None:
        if self.on:
            self.on = False
            if self.proc:
                self.proc.terminate()


def run(background: bool) -> None:
    ensure_python()
    settings = read_env()
    p = port(settings)
    if health(p):
        say(f"FIOS is already running: http://localhost:{p}")
        if not background:
            webbrowser.open(f"http://localhost:{p}")
        return
    ensure_venv()
    if not settings.get("TYPESAFE_API_KEY"):
        say(f"No Jev key yet: FIOS will show no trades until you add TYPESAFE_API_KEY to {ENV_FILE}")
    import_history(settings)
    say(f"Starting FIOS (log: {log_file()})")
    server = start_server(settings)
    for _ in range(60):
        if health(p) or server.poll() is not None:
            break
        time.sleep(1)
    if not health(p):
        say(f"FIOS did not start; see {log_file()}")
        sys.exit(1)
    say(f"FIOS is running: http://localhost:{p}  (the first sweep of news takes about a minute)")
    if settings.get("FIOS_LAN") == "1":
        say(f"From your phone on the same Wi-Fi: http://{lan_address()}:{p}")
    if not background:
        webbrowser.open(f"http://localhost:{p}")
        say("Keep this window open (minimise it). Close it or press Ctrl+C to stop FIOS.")
    awake = KeepAwake()
    restarts = 0

    def stop(*_):
        raise KeyboardInterrupt
    for name in ("SIGTERM", "SIGBREAK", "SIGHUP"):  # window closed, log-off, kill: stop the server with us
        if hasattr(signal, name):
            signal.signal(getattr(signal, name), stop)
    try:
        while True:
            awake.update()
            if server.poll() is not None:  # crashed: restart, with a pause if it keeps failing
                restarts += 1
                say(f"FIOS stopped unexpectedly (code {server.returncode}); restarting. Log: {log_file()}")
                time.sleep(min(300, 10 * restarts))
                settings = read_env()
                server = start_server(settings)
            time.sleep(30)
    except KeyboardInterrupt:
        say("Stopping FIOS")
    finally:
        awake.release()
        if server.poll() is None:
            server.terminate()
            try:
                server.wait(15)
            except subprocess.TimeoutExpired:
                server.kill()


def lan_address() -> str:
    import socket
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("10.255.255.255", 1))
        return s.getsockname()[0]
    except Exception:  # noqa: BLE001
        return "this-computer"
    finally:
        s.close()


# ───────────────────────── start at log-in + wake ─────────────────────────

def wake_local() -> tuple[int, int]:
    """08:15 IST in this computer's own time zone."""
    now = datetime.now().astimezone()
    t = datetime.now(IST).replace(hour=WAKE_IST[0], minute=WAKE_IST[1], second=0, microsecond=0).astimezone(now.tzinfo)
    return t.hour, t.minute


def install() -> None:
    ensure_python()
    read_env()
    ensure_venv()
    h, m = wake_local()
    if WINDOWS:
        user = os.environ.get("USERDOMAIN", "") + "\\" + os.environ.get("USERNAME", "")
        days = "".join(f"<{d}/>" for d in ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday"))
        xml = f"""<?xml version="1.0" encoding="UTF-16"?>
<Task version="1.4" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
  <RegistrationInfo><Description>FIOS India Market Monitor: start at log-in, wake at 08:15 IST on weekdays</Description></RegistrationInfo>
  <Triggers>
    <LogonTrigger><Enabled>true</Enabled><UserId>{user}</UserId></LogonTrigger>
    <CalendarTrigger><StartBoundary>2026-01-01T{h:02d}:{m:02d}:00</StartBoundary><Enabled>true</Enabled>
      <ScheduleByWeek><DaysOfWeek>{days}</DaysOfWeek><WeeksInterval>1</WeeksInterval></ScheduleByWeek></CalendarTrigger>
  </Triggers>
  <Principals><Principal id="Author"><UserId>{user}</UserId><LogonType>InteractiveToken</LogonType><RunLevel>LeastPrivilege</RunLevel></Principal></Principals>
  <Settings>
    <MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>
    <DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>
    <StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>
    <StartWhenAvailable>true</StartWhenAvailable>
    <WakeToRun>true</WakeToRun>
    <ExecutionTimeLimit>PT0S</ExecutionTimeLimit>
    <Enabled>true</Enabled>
  </Settings>
  <Actions Context="Author"><Exec><Command>"{venv_python(gui=True)}"</Command><Arguments>"{ROOT / 'run_fios.py'}" --background</Arguments><WorkingDirectory>{ROOT}</WorkingDirectory></Exec></Actions>
</Task>"""
        xml_file = ROOT / ".cache" / "fios-task.xml"
        xml_file.parent.mkdir(exist_ok=True)
        xml_file.write_text(xml, encoding="utf-16")
        subprocess.run(["schtasks", "/Create", "/TN", TASK, "/XML", str(xml_file), "/F"], check=True)
        # let scheduled tasks wake the computer (power plan setting "Allow wake timers"), plugged in and on battery
        for kind in ("/SETACVALUEINDEX", "/SETDCVALUEINDEX"):
            subprocess.run(["powercfg", kind, "SCHEME_CURRENT", "SUB_SLEEP", "RTCWAKE", "1"], check=False)
        subprocess.run(["powercfg", "/SETACTIVE", "SCHEME_CURRENT"], check=False)
        say(f"Installed: FIOS starts when you log in and wakes the computer at {h:02d}:{m:02d} on weekdays "
            "(08:15 IST). Use Sleep, not Shut down.")
    elif MAC:
        MAC_AGENT.parent.mkdir(parents=True, exist_ok=True)
        cal = "".join(f"<dict><key>Weekday</key><integer>{d}</integer><key>Hour</key><integer>{h}</integer>"
                      f"<key>Minute</key><integer>{m}</integer></dict>" for d in range(1, 6))
        MAC_AGENT.write_text(f"""<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>Label</key><string>com.fios.monitor</string>
  <key>ProgramArguments</key><array><string>{venv_python()}</string><string>{ROOT / 'run_fios.py'}</string><string>--background</string></array>
  <key>WorkingDirectory</key><string>{ROOT}</string>
  <key>RunAtLoad</key><true/>
  <key>StartCalendarInterval</key><array>{cal}</array>
  <key>StandardOutPath</key><string>{LOGS / 'launcher.log'}</string>
  <key>StandardErrorPath</key><string>{LOGS / 'launcher.log'}</string>
</dict></plist>
""")
        LOGS.mkdir(exist_ok=True)
        subprocess.run(["launchctl", "unload", str(MAC_AGENT)], check=False, stderr=subprocess.DEVNULL)
        subprocess.run(["launchctl", "load", str(MAC_AGENT)], check=True)
        wake = f"{(h * 60 + m - 1) // 60 % 24:02d}:{(h * 60 + m - 1) % 60:02d}:00"
        say(f"Installed: FIOS starts when you log in and at {h:02d}:{m:02d} on weekdays (08:15 IST).")
        say(f"To wake (or power on) the Mac by itself, macOS asks for your password once: sudo pmset repeat "
            f"wakeorpoweron MTWRF {wake}")
        subprocess.run(["sudo", "pmset", "repeat", "wakeorpoweron", "MTWRF", wake], check=False)
    else:
        say("Automatic start is set up for Windows and macOS only. On Linux, add `python3 run_fios.py --background` "
            "to your desktop's autostart and use `rtcwake` for the 08:15 IST wake.")


def uninstall() -> None:
    if WINDOWS:
        subprocess.run(["schtasks", "/Delete", "/TN", TASK, "/F"], check=False)
    elif MAC:
        subprocess.run(["launchctl", "unload", str(MAC_AGENT)], check=False)
        MAC_AGENT.unlink(missing_ok=True)
        subprocess.run(["sudo", "pmset", "repeat", "cancel"], check=False)
    say("Automatic start and wake removed. Your data in this folder is untouched.")


def status() -> None:
    settings = read_env()
    p = port(settings)
    say(f"running: {health(p)}  (http://localhost:{p})")
    days = sorted((STORE / "ledger").glob("20*.json")) if (STORE / "ledger").exists() else []
    if days:
        rec = json.loads(days[-1].read_text())
        say(f"last recorded day: {rec.get('date')} ({rec.get('when')}, locked at {rec.get('locked_at')}), "
            f"{len(days)} day files in this folder")
    else:
        say("no days recorded in this folder yet")


def main() -> None:
    ap = argparse.ArgumentParser(description="Run FIOS on this computer.")
    g = ap.add_mutually_exclusive_group()
    g.add_argument("--install", action="store_true", help="start at log-in and wake at 08:15 IST on weekdays")
    g.add_argument("--uninstall", action="store_true", help="remove the automatic start and wake")
    g.add_argument("--status", action="store_true", help="show whether FIOS is running")
    ap.add_argument("--background", action="store_true", help="no browser window (used by the automatic start)")
    a = ap.parse_args()
    if a.install:
        install()
        run(background=False)
    elif a.uninstall:
        uninstall()
    elif a.status:
        status()
    else:
        run(background=a.background)


if __name__ == "__main__":
    main()
