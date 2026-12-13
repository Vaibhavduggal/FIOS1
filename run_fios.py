#!/usr/bin/env python3
"""Run FIOS on this computer. Everything stays inside this folder.

    python run_fios.py              start FIOS and open the dashboard (http://localhost:8000)
    python run_fios.py --install    also start FIOS at log-in and wake the computer at 08:15 IST on weekdays
    python run_fios.py --uninstall  undo --install
    python run_fios.py --status     is FIOS running, and when did it last lock a list?
    python run_fios.py --sync       copy the online FIOS's records into this folder (needs FIOS_SERVER)
    python run_fios.py --local      run FIOS here even though fios.env names an online FIOS

Online FIOS (always on, see deploy/README.md): the same program runs 24/7 on a server. Put its address and
password in this computer's fios.env (FIOS_SERVER, FIOS_SERVER_PASSWORD): this computer then only keeps a copy
of all the records in this folder and opens the online dashboard; it does not run a second FIOS.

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
import re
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

# 1 = also reachable from your phone on the same Wi-Fi (http://<this computer's address>:8000). Needs a
# password: anyone on the network could otherwise open FIOS.
FIOS_LAN=0
FIOS_PORT=8000
FIOS_PASSWORD=

# Online FIOS (always on): its address and password. With these set, this computer keeps a synced copy of
# all records in this folder and opens the online dashboard instead of running FIOS itself.
FIOS_SERVER=
FIOS_SERVER_PASSWORD=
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
                 + ("On a Mac: brew install python@3.12 (or the installer from python.org), then run "
                 "python3.12 run_fios.py" if MAC else "Install it from python.org, then run this again."))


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


def set_setting(key: str, value: str) -> None:
    """Write KEY=value into fios.env (replacing the line if it is there)."""
    read_env()
    lines = ENV_FILE.read_text(encoding="utf-8").splitlines()
    for i, line in enumerate(lines):
        if line.split("=", 1)[0].strip() == key:
            lines[i] = f"{key}={value}"
            break
    else:
        lines.append(f"{key}={value}")
    ENV_FILE.write_text("\n".join(lines) + "\n", encoding="utf-8")
    if not WINDOWS:
        ENV_FILE.chmod(0o600)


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
    lan = settings.get("FIOS_LAN") == "1"
    if lan and not settings.get("FIOS_PASSWORD"):
        say("FIOS_LAN=1 needs FIOS_PASSWORD in fios.env; staying on this computer only (localhost)")
        lan = False
    host = "0.0.0.0" if lan else "127.0.0.1"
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
        if not (WINDOWS or MAC or os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")):
            return False  # a server: it never sleeps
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
                cmd = (["caffeinate", "-i", "-s", "-w", str(os.getpid())] if MAC else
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


def _server_request(settings: dict[str, str], path: str) -> urllib.request.Request:
    import base64
    url = settings["FIOS_SERVER"].rstrip("/") + path
    tok = base64.b64encode(f"fios:{settings.get('FIOS_SERVER_PASSWORD', '')}".encode()).decode()
    return urllib.request.Request(url, headers={"Authorization": f"Basic {tok}"})


def sync(settings: dict[str, str]) -> bool:
    """Copy every record from the online FIOS into backend/data/store (server copies win)."""
    import shutil
    import tarfile
    if not settings.get("FIOS_SERVER"):
        say("FIOS_SERVER is not set in fios.env: nothing to sync from")
        return False
    tmp = ROOT / ".cache" / "sync"
    shutil.rmtree(tmp, ignore_errors=True)
    tmp.mkdir(parents=True)
    try:
        with urllib.request.urlopen(_server_request(settings, "/api/export"), timeout=120) as r:
            archive = tmp / "store.tar.gz"
            archive.write_bytes(r.read())
        with tarfile.open(archive, "r:gz") as tar:
            for m in tar.getmembers():  # only plain files inside the store folder
                if not m.isfile() or m.name.startswith(("/", "\\")) or ".." in Path(m.name).parts:
                    continue
                dest = STORE.joinpath(*Path(m.name).parts)
                dest.parent.mkdir(parents=True, exist_ok=True)
                src = tar.extractfile(m)
                if src:
                    part = dest.with_name(dest.name + ".part")
                    part.write_bytes(src.read())
                    part.replace(dest)
        n = sum(1 for _ in STORE.rglob("*") if _.is_file())
        say(f"Synced the online FIOS's records into {STORE} ({n} files)")
        return True
    except Exception as e:  # noqa: BLE001
        say(f"Sync failed ({e}); the copy in this folder is unchanged")
        return False
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def follow(settings: dict[str, str], background: bool) -> None:
    """This computer follows the online FIOS: keep the records in sync here, open its dashboard."""
    sync(settings)
    if not background:
        webbrowser.open(settings["FIOS_SERVER"])
        say(f"Online FIOS: {settings['FIOS_SERVER']}  (to run FIOS on this computer instead: --local)")


def run(background: bool, local: bool = False) -> None:
    ensure_python()
    settings = read_env()
    if settings.get("FIOS_SERVER") and not local:
        follow(settings, background)
        return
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
        from xml.sax.saxutils import escape

        def x(v) -> str:
            return escape(str(v))
        MAC_AGENT.parent.mkdir(parents=True, exist_ok=True)
        cal = "".join(f"<dict><key>Weekday</key><integer>{d}</integer><key>Hour</key><integer>{h}</integer>"
                      f"<key>Minute</key><integer>{m}</integer></dict>" for d in range(1, 6))
        MAC_AGENT.write_text(f"""<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>Label</key><string>com.fios.monitor</string>
  <key>ProgramArguments</key><array><string>{x(venv_python())}</string><string>{x(ROOT / 'run_fios.py')}</string><string>--background</string></array>
  <key>WorkingDirectory</key><string>{x(ROOT)}</string>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><dict><key>SuccessfulExit</key><false/></dict>
  <key>ThrottleInterval</key><integer>60</integer>
  <key>StartCalendarInterval</key><array>{cal}</array>
  <key>StandardOutPath</key><string>{x(LOGS / 'launcher.log')}</string>
  <key>StandardErrorPath</key><string>{x(LOGS / 'launcher.log')}</string>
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
    elif hasattr(os, "geteuid") and os.geteuid() == 0:
        user = os.environ.get("SUDO_USER") or "root"
        Path("/etc/systemd/system/fios.service").write_text(f"""[Unit]
Description=FIOS India Market Monitor
After=network-online.target
Wants=network-online.target

[Service]
User={user}
WorkingDirectory={ROOT}
ExecStart={venv_python()} {ROOT / 'run_fios.py'} --background --local
Restart=always
RestartSec=10

[Install]
WantedBy=multi-user.target
""")
        subprocess.run(["systemctl", "daemon-reload"], check=True)
        subprocess.run(["systemctl", "enable", "--now", "fios"], check=True)
        say("Installed as a service: FIOS runs all the time and restarts itself (systemctl status fios).")
        return
    else:
        say("On Linux: `sudo python3 run_fios.py --install` runs FIOS as an always-on service (a server). On a "
            "Linux desktop, add `python3 run_fios.py --background` to autostart and use `rtcwake` for the wake.")


def uninstall() -> None:
    if not WINDOWS and not MAC and Path("/etc/systemd/system/fios.service").exists():
        subprocess.run(["systemctl", "disable", "--now", "fios"], check=False)
        Path("/etc/systemd/system/fios.service").unlink(missing_ok=True)
        subprocess.run(["systemctl", "daemon-reload"], check=False)
    if WINDOWS:
        subprocess.run(["schtasks", "/Delete", "/TN", TASK, "/F"], check=False)
    elif MAC:
        subprocess.run(["launchctl", "unload", str(MAC_AGENT)], check=False)
        MAC_AGENT.unlink(missing_ok=True)
        subprocess.run(["sudo", "pmset", "repeat", "cancel"], check=False)
    say("Automatic start and wake removed. Your data in this folder is untouched.")


def _local_status(settings: dict[str, str], p: int) -> dict | None:
    import base64
    req = urllib.request.Request(f"http://127.0.0.1:{p}/api/signals/status")
    if settings.get("FIOS_PASSWORD"):
        tok = base64.b64encode(f"fios:{settings['FIOS_PASSWORD']}".encode()).decode()
        req.add_header("Authorization", f"Basic {tok}")
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return json.loads(r.read())
    except Exception:  # noqa: BLE001
        return None


def status() -> int:
    """Is FIOS running at full capacity? One line per part, each OK / WARN / FAIL with how to fix it.
    Never prints a key. Returns the number of FAILs (the exit code)."""
    settings = read_env()
    p = port(settings)
    fails = 0

    def line(level: str, what: str, fix: str = "") -> None:
        nonlocal fails
        fails += level == "FAIL"
        print(f"  [{level:4}] {what}" + (f"\n         -> {fix}" if fix else ""))

    print(f"FIOS check  ({datetime.now(IST):%Y-%m-%d %H:%M} IST, folder {ROOT})")
    running = health(p)
    line("OK" if running else "FAIL", f"server on http://localhost:{p}",
         "" if running else f"start it: {Path(sys.executable).name} run_fios.py")
    line("OK" if sys.version_info >= (3, 11) else "FAIL", f"Python {platform.python_version()}")

    key = bool(settings.get("TYPESAFE_API_KEY", "").strip())
    line("OK" if key else "FAIL", "Jev key set in fios.env" if key else "no Jev key: FIOS shows no trades without Jev",
         "" if key else "run_fios.py --set TYPESAFE_API_KEY <key>, then restart FIOS")

    st = _local_status(settings, p) if running else None
    if running and st is None:
        line("FAIL", "server does not answer /api/signals/status", "look at logs/ for the error")
    if st:
        age = None
        if st.get("generated_at"):
            age = (datetime.now(timezone.utc) - datetime.fromisoformat(st["generated_at"])).total_seconds()
        if age is None:
            line("WARN", "no refresh finished yet (the first takes about a minute after a start)")
        else:
            line("OK" if age < 180 else "FAIL", f"signals refreshed {age:.0f}s ago",
                 "" if age < 180 else "the refresh loop is stuck: restart FIOS and check logs/")
        src = st.get("sources") or {}
        jv = src.get("jev") or {}
        m = re.search(r"key headlines now (\d+)/(\d+)", jv.get("detail") or "")
        if m:
            j, w = int(m.group(1)), int(m.group(2))
            cov = j / w if w else 1.0
            line("OK" if cov >= 0.8 else "WARN", f"Jev judged {j}/{w} key headlines ({cov:.0%}; trades need 80%)",
                 "" if cov >= 0.8 else "normal for a few minutes after a start; if it stays low, check the key")
        elif key and jv.get("ok") is None and "set TYPESAFE_API_KEY" in (jv.get("detail") or ""):
            line("FAIL", "Jev is off although a key is set", "restart FIOS so it reads fios.env")
        elif key:
            line("WARN" if jv.get("ok") is False else "INFO",
                 f"Jev: {jv.get('detail') or 'waiting for the first refresh (about a minute after a start)'}")
        for name, label, need in (("gdelt", "GDELT world news", True), ("news", "news feeds", True),
                                  ("market", "market prices", True), ("satellite", "satellite / physical", False),
                                  ("intel", "intel feeds", False)):
            v = src.get(name) or {}
            detail = (v.get("detail") or "").split("; silent")[0][:110]
            extra = f", {v['coverage']}" if v.get("coverage") else ""
            ok = v.get("ok")
            level = "OK" if ok else ("FAIL" if need and ok is False else "WARN")
            line(level, f"{label}: {detail or ('waiting' if ok is None else 'down')}{extra}")
            if name == "news" and re.search(r"\(0/\d+ direct feeds", v.get("detail") or ""):
                line("WARN", "no publisher feeds reach this computer (Google News still works)",
                     "check your internet / firewall or VPN")
        for name, label, how in (("ai_briefs", "AI briefs (optional)", "OPENROUTER_API_KEY"),
                                 ("x", "X posts (optional)", "X_BEARER_TOKEN")):
            v = src.get(name) or {}
            line("OK" if v.get("ok") else "INFO", label + ("" if v.get("ok") else f": off (set {how} to add)"))

    days = sorted((STORE / "ledger").glob("20*.json")) if (STORE / "ledger").exists() else []
    if days:
        rec = json.loads(days[-1].read_text())
        line("OK", f"forward-test record: {len(days)} days here, last {rec.get('date')} (locked at {rec.get('locked_at')})")
    else:
        line("INFO", "no trading day recorded yet (the first lock is at 08:45 IST on a weekday)")
    if (STORE / ".imported-from-vercel").exists():
        line("OK", "Vercel history imported")
    else:
        line("INFO", "Vercel history not imported", "optional: run_fios.py --set BLOB_READ_WRITE_TOKEN <token>, restart")
    for iv in ("1m", "5m"):
        n = len(list((STORE / "minutes" / iv).glob("*"))) if (STORE / "minutes" / iv).exists() else 0
        line("OK" if n else "WARN", f"{iv} price bars: {n} days saved", "" if n else "saved after the first start-up catch-up")

    if MAC:
        loaded = subprocess.run(["launchctl", "list", "com.fios.monitor"], capture_output=True).returncode == 0
        line("OK" if MAC_AGENT.exists() and loaded else "FAIL", "starts at log-in / restarts after a crash",
             "" if loaded else f"{Path(sys.executable).name} run_fios.py --install")
        sched = subprocess.run(["pmset", "-g", "sched"], capture_output=True, text=True).stdout.lower()
        # only FIOS's weekday repeat counts, not macOS's own one-off wake events
        repeat = sched.split("repeating power events:")[1].split("scheduled power events:")[0] \
            if "repeating power events:" in sched else ""
        woke = "wake" in repeat
        line("OK" if woke else "FAIL", "Mac wakes itself before 08:15 IST on weekdays",
             "" if woke else "run_fios.py --install and type your Mac password when asked")
        batt = subprocess.run(["pmset", "-g", "batt"], capture_output=True, text=True).stdout
        if "Battery Power" in batt:
            line("WARN", "on battery: plug in the charger, macOS can still sleep on battery during market hours")
    elif WINDOWS:
        ok = subprocess.run(["schtasks", "/Query", "/TN", TASK], capture_output=True).returncode == 0
        line("OK" if ok else "FAIL", "starts at log-in and wakes at 08:15 IST", "" if ok else "run_fios.py --install")
    import shutil
    free = shutil.disk_usage(ROOT).free / 1e9
    line("OK" if free > 2 else "WARN", f"{free:.0f} GB free disk")
    print("All good: FIOS is running at full capacity." if not fails else f"{fails} problem(s) to fix (see above).")
    return fails


def main() -> None:
    ap = argparse.ArgumentParser(description="Run FIOS on this computer.")
    g = ap.add_mutually_exclusive_group()
    g.add_argument("--install", action="store_true", help="start at log-in and wake at 08:15 IST on weekdays")
    g.add_argument("--uninstall", action="store_true", help="remove the automatic start and wake")
    g.add_argument("--status", action="store_true", help="check every part of FIOS is working")
    g.add_argument("--sync", action="store_true", help="copy the online FIOS's records into this folder")
    g.add_argument("--setup", action="store_true", help="only prepare .venv and fios.env, then stop")
    ap.add_argument("--background", action="store_true", help="no browser window (used by the automatic start)")
    ap.add_argument("--set", nargs=2, metavar=("KEY", "VALUE"), help="write one setting into fios.env")
    ap.add_argument("--local", action="store_true", help="run FIOS here even if fios.env names an online FIOS")
    a = ap.parse_args()
    if a.set:
        set_setting(*a.set)
        return
    if a.install:
        install()
        if not (hasattr(os, "geteuid") and os.geteuid() == 0 and not WINDOWS and not MAC):
            run(background=False, local=a.local)
    elif a.uninstall:
        uninstall()
    elif a.status:
        sys.exit(1 if status() else 0)
    elif a.sync:
        sys.exit(0 if sync(read_env()) else 1)
    elif a.setup:
        ensure_python()
        read_env()
        ensure_venv()
        say("Ready.")
    else:
        run(background=a.background, local=a.local)


if __name__ == "__main__":
    main()
