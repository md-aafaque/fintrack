"""Have the system run `fin schedule run` once a day: Task Scheduler on Windows, launchd on macOS, systemd on Linux.

All of them make up for a run that was missed because the computer was off, need no administrator rights, and only run
while you are logged in, so no password is stored anywhere.
"""

from __future__ import annotations

import hashlib
import os
import plistlib
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
from contextlib import contextmanager, redirect_stderr, redirect_stdout
from datetime import datetime
from pathlib import Path
from typing import Iterator, TextIO
from xml.sax.saxutils import escape

from .config import Config

LOG_NAME = "schedule.log"
KEEP_RUNS = 60
_RUN = re.compile(r"(?m)^(?==== \d{4}-\d\d-\d\d \d\d:\d\d ===$)")


class SchedulerError(RuntimeError):
    """The system refused; the message says why, or what to do instead."""


def job_name(cfg: Config) -> str:
    """One job for each project folder."""
    return "fintrack-" + hashlib.sha256(os.path.normcase(cfg.root).encode("utf-8")).hexdigest()[:8]


def command(cfg: Config) -> list[str]:
    python = Path(sys.executable)
    if sys.platform == "win32" and python.with_name("pythonw.exe").is_file():
        python = python.with_name("pythonw.exe")  # opens no window
    # -P: a file of yours called random.py, say, must not get in the way
    return [str(python), "-P", "-X", "utf8", "-m", "fintrack", "--project", str(cfg.root), "schedule", "run",
            "--log", str(cfg.data_dir / LOG_NAME)]


def turn_on(cfg: Config, at: str) -> None:
    """at: "09:00". Replaces the job if there is one."""
    _system().turn_on(job_name(cfg), command(cfg), at, f"Imports the inbox of {cfg.root} and makes last month's report. "
                                                       "To remove it: fin schedule off")


def turn_off(cfg: Config) -> bool:
    """False if there was no job."""
    return _system().turn_off(job_name(cfg))


def runs_at(cfg: Config) -> str | None:
    """The time of day, such as "09:00"; None if it is off."""
    return _system().runs_at(job_name(cfg))


def _system() -> type:
    return {"win32": _TaskScheduler, "darwin": _Launchd}.get(sys.platform, _Systemd)


def _call(*cmd: str) -> subprocess.CompletedProcess:
    flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
    return subprocess.run(cmd, stdin=subprocess.DEVNULL, capture_output=True, text=True, errors="replace", creationflags=flags)


def _must(*cmd: str) -> str:
    done = _call(*cmd)
    if done.returncode:
        raise SchedulerError(f"'{' '.join(cmd[:3])}' failed: {(done.stderr or done.stdout).strip() or done.returncode}")
    return done.stdout


# --------------------------------------------------------------------------- Windows

_TASK = """<?xml version="1.0" encoding="UTF-16"?>
<Task version="1.2" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
  <RegistrationInfo>
    <Description>{about}</Description>
  </RegistrationInfo>
  <Triggers>
    <CalendarTrigger>
      <StartBoundary>{day}T{at}:00</StartBoundary>
      <ScheduleByDay><DaysInterval>1</DaysInterval></ScheduleByDay>
    </CalendarTrigger>
  </Triggers>
  <Principals>
    <Principal id="Author">
      <LogonType>InteractiveToken</LogonType>
      <RunLevel>LeastPrivilege</RunLevel>
    </Principal>
  </Principals>
  <Settings>
    <StartWhenAvailable>true</StartWhenAvailable>
    <DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>
    <StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>
    <MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>
    <ExecutionTimeLimit>PT2H</ExecutionTimeLimit>
  </Settings>
  <Actions Context="Author">
    <Exec>
      <Command>{program}</Command>
      <Arguments>{arguments}</Arguments>
    </Exec>
  </Actions>
</Task>
"""


class _TaskScheduler:
    @staticmethod
    def turn_on(name: str, cmd: list[str], at: str, about: str) -> None:
        # an XML file, because the options of schtasks can't say "also on battery" or "later if it was off"
        xml = _TASK.format(about=escape(about), day=f"{datetime.now():%Y-%m-%d}", at=at, program=escape(cmd[0]),
                           arguments=escape(subprocess.list2cmdline(cmd[1:])))
        with tempfile.TemporaryDirectory(prefix="fintrack-") as tmp:
            file = Path(tmp) / "task.xml"
            file.write_text(xml, encoding="utf-16")
            _must("schtasks", "/Create", "/TN", name, "/XML", str(file), "/F")

    @staticmethod
    def turn_off(name: str) -> bool:
        if _call("schtasks", "/Query", "/TN", name).returncode:
            return False
        _must("schtasks", "/Delete", "/TN", name, "/F")
        return True

    @staticmethod
    def runs_at(name: str) -> str | None:
        task = _call("schtasks", "/Query", "/TN", name, "/XML").stdout
        found = re.search(r"<StartBoundary>[^<]*T(\d\d:\d\d)", task)
        return found[1] if found and "<Enabled>false<" not in task else None  # false: disabled in the Task Scheduler window


# --------------------------------------------------------------------------- macOS and Linux

def _environment() -> dict[str, str]:
    """What the terminal knows and a job doesn't: where Ollama and the browser are."""
    return {k: os.environ[k] for k in ("PATH", "FINTRACK_BROWSER") if k in os.environ}


class _Launchd:
    @staticmethod
    def _file(name: str) -> Path:
        return Path.home() / "Library" / "LaunchAgents" / f"{name}.plist"

    @staticmethod
    def _domain() -> str:
        return f"gui/{os.getuid()}"

    @classmethod
    def _loaded(cls, name: str) -> bool:
        return _call("launchctl", "print", f"{cls._domain()}/{name}").returncode == 0

    @classmethod
    def turn_on(cls, name: str, cmd: list[str], at: str, about: str) -> None:
        cls.turn_off(name)
        file = cls._file(name)
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_bytes(plistlib.dumps({
            "Label": name, "ProgramArguments": cmd, "EnvironmentVariables": _environment(),
            "StartCalendarInterval": {"Hour": int(at[:2]), "Minute": int(at[3:])},
            "RunAtLoad": True,  # at login: launchd makes up for runs missed in sleep, but not while the Mac was off
        }))
        done = _call("launchctl", "bootstrap", cls._domain(), str(file))
        if done.returncode:
            file.unlink()
            raise SchedulerError(f"launchd refused the job: {done.stderr.strip()}")

    @classmethod
    def turn_off(cls, name: str) -> bool:
        file = cls._file(name)
        there = file.exists() or cls._loaded(name)
        done = _call("launchctl", "bootout", f"{cls._domain()}/{name}")
        for _ in range(20):
            if not cls._loaded(name):
                break
            time.sleep(0.5)  # if it is running right now, it takes a moment to stop
        else:
            raise SchedulerError(f"launchd didn't remove the job: {done.stderr.strip()}")
        file.unlink(missing_ok=True)  # also if it wasn't loaded: the next login would load it
        return there

    @classmethod
    def runs_at(cls, name: str) -> str | None:
        if not cls._file(name).exists() or not cls._loaded(name):
            return None
        when = plistlib.loads(cls._file(name).read_bytes())["StartCalendarInterval"]
        return f"{when['Hour']:02d}:{when['Minute']:02d}"


class _Systemd:
    @staticmethod
    def _files(name: str) -> tuple[Path, Path]:
        folder = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "systemd" / "user"
        return folder / f"{name}.service", folder / f"{name}.timer"

    @staticmethod
    def _quote(text: str) -> str:
        return '"' + text.replace("\\", "\\\\").replace('"', '\\"').replace("%", "%%") + '"'

    @classmethod
    def turn_on(cls, name: str, cmd: list[str], at: str, about: str) -> None:
        if not shutil.which("systemctl") or _call("systemctl", "--user", "show-environment").returncode:
            line = f"{int(at[3:])} {int(at[:2])} * * * {shlex.join(cmd)}".replace("%", r"\%")
            raise SchedulerError("There is no systemd for your user here. With cron, run 'crontab -e' and add this line:\n" + line)
        service, timer = cls._files(name)
        service.parent.mkdir(parents=True, exist_ok=True)
        # in the arguments, unlike in the program and the variables, a $ stands for a variable unless it is doubled
        program, *arguments = [cls._quote(c) for c in cmd]
        service.write_text("\n".join([
            "[Unit]", "Description=" + about.replace("%", "%%"), "", "[Service]", "Type=oneshot",
            *("Environment=" + cls._quote(f"{k}={v}") for k, v in _environment().items()),
            "ExecStart=" + " ".join([program, *(a.replace("$", "$$") for a in arguments)]), ""]), encoding="utf-8")
        timer.write_text("\n".join([
            "[Unit]", "Description=" + about.replace("%", "%%"), "", "[Timer]", f"OnCalendar=*-*-* {at}:00",
            "Persistent=true", "", "[Install]", "WantedBy=timers.target", ""]), encoding="utf-8")
        _must("systemctl", "--user", "daemon-reload")
        _must("systemctl", "--user", "enable", timer.name)
        _must("systemctl", "--user", "restart", timer.name)  # also if it is on already, with another time

    @classmethod
    def turn_off(cls, name: str) -> bool:
        service, timer = cls._files(name)
        if not timer.exists():
            return False
        _must("systemctl", "--user", "disable", "--now", timer.name)
        timer.unlink()
        service.unlink(missing_ok=True)
        _must("systemctl", "--user", "daemon-reload")
        return True

    @classmethod
    def runs_at(cls, name: str) -> str | None:
        timer = cls._files(name)[1]
        if not timer.exists() or _call("systemctl", "--user", "is-enabled", timer.name).returncode:
            return None
        return re.search(r"(?m)^OnCalendar=\S+ (\d\d:\d\d)", timer.read_text(encoding="utf-8"))[1]


# --------------------------------------------------------------------------- the log

def _runs(file: Path) -> list[str]:
    return _RUN.split(file.read_text(encoding="utf-8", errors="replace"))[1:] if file.exists() else []


@contextmanager
def logged(file: Path) -> Iterator[TextIO]:
    """Write everything that is printed to the log: a scheduled job has no window."""
    runs = _runs(file)
    file.write_text("".join(runs[-KEEP_RUNS:]), encoding="utf-8")
    with open(file, "a", encoding="utf-8", buffering=1) as log, redirect_stdout(log), redirect_stderr(log):
        log.write(f"=== {datetime.now():%Y-%m-%d %H:%M} ===\n")
        yield log


def last_run(cfg: Config) -> tuple[datetime, str] | None:
    """When the job ran last, and what it printed."""
    runs = _runs(cfg.data_dir / LOG_NAME)
    if not runs:
        return None
    head, _, text = runs[-1].partition("\n")
    return datetime.strptime(head, "=== %Y-%m-%d %H:%M ==="), text.strip()
