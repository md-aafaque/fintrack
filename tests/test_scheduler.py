"""`fin schedule on` and `off`: what the system's scheduler is told. Only CI registers real jobs."""

import os
import plistlib
import re
import shlex
import subprocess
import sys
import time
import xml.etree.ElementTree as ET
from dataclasses import replace
from datetime import date, timedelta
from pathlib import Path, PurePosixPath

import pytest

from conftest import lock_pdfs, make_project
from fintrack import scheduler
from fintrack.cli import build_parser, main
from fintrack.demo import statement_transactions, write_pdf_plain
from test_monthly import statement

ON, OFF = "The monthly report is on. Every day at", "The monthly report is off."


class System:
    """Stands in for schtasks, launchctl and systemctl: remembers what it was asked, and which jobs there are.

    broken: words in a command that fails. busy: how often launchd still finds a job that it was told to remove."""

    def __init__(self, tmp_path, monkeypatch, platform, broken=(), busy=0):
        self.calls, self.jobs, self.broken, self.busy = [], {}, broken, busy
        self.home = tmp_path / "home"
        monkeypatch.setattr(scheduler.sys, "platform", platform)
        monkeypatch.setattr(scheduler, "_call", self)
        monkeypatch.setattr(scheduler.time, "sleep", lambda _s: None)
        monkeypatch.setattr(scheduler.shutil, "which", lambda name: f"/usr/bin/{name}")
        monkeypatch.setattr(Path, "home", lambda: self.home)
        monkeypatch.setattr(os, "getuid", lambda: 501, raising=False)
        monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
        monkeypatch.setenv("PATH", "/opt/homebrew/bin:/usr/bin")
        monkeypatch.setenv("FINTRACK_BROWSER", "/opt/100% $free/chrome")

    def __call__(self, *cmd):
        self.calls.append(" ".join(cmd))
        verb = next((c for c in cmd if c in ("/Create", "/Delete", "/Query", "print", "bootstrap", "bootout", "enable", "disable",
                                             "is-enabled")), "")
        out, ok = "", not any(b in self.calls[-1] for b in self.broken)
        if verb == "/Create":
            self.jobs[cmd[3]] = Path(cmd[5]).read_text(encoding="utf-16")
        elif verb in ("bootstrap", "enable") and ok:
            self.jobs[Path(cmd[-1]).stem] = "on"
        elif verb:
            name = Path(cmd[3] if verb.startswith("/") else cmd[-1]).name.removesuffix(".timer")
            ok = ok and (name in self.jobs or verb == "disable")
            out = str(self.jobs.get(name, ""))
            if verb == "bootout" and ok and self.busy:
                self.jobs[name] = self.busy
            elif verb == "print" and ok and self.jobs[name] != "on":
                self.jobs[name] -= 1
                if not self.jobs[name]:
                    del self.jobs[name]
            elif verb in ("/Delete", "bootout", "disable"):
                self.jobs.pop(name, None)
        return subprocess.CompletedProcess(cmd, 0 if ok else 1, out if ok else "", "" if ok else "Not today.")


@pytest.fixture
def cfg(tmp_path):
    return make_project(tmp_path / "Tom & Zoë's 100% $HOME")


def fin(cfg, capsys, *args, rc=0):
    assert main(["--project", str(cfg.root), "schedule", *args]) == rc
    return re.sub(r"\s+", " ", capsys.readouterr().out)


def assert_runs_the_job(cfg, cmd):
    """The command is a real one: `fin schedule run` for this project, with its log."""
    assert Path(cmd[0]).parent == Path(sys.executable).parent and cmd[1:6] == ["-P", "-X", "utf8", "-m", "fintrack"]
    args = build_parser().parse_args(cmd[6:])
    assert (args.command, args.action, args.log) == ("schedule", "run", cfg.data_dir / "schedule.log")
    assert Path(args.project) == cfg.root


@pytest.mark.parametrize("platform", ["win32", "darwin", "linux"])
def test_on_and_off(cfg, tmp_path, monkeypatch, capsys, platform):
    system = System(tmp_path, monkeypatch, platform)
    assert OFF in fin(cfg, capsys)
    assert f"{ON} 09:00" in fin(cfg, capsys, "on")
    assert f"{ON} 09:00" in fin(cfg, capsys)
    assert f"{ON} 21:30" in fin(cfg, capsys, "on", "--at", "21:30")
    assert len(system.jobs) == 1
    assert fin(cfg, capsys, "off") == "Turned off. "
    assert system.jobs == {} and not [p for p in system.home.rglob("*") if p.is_file()]
    assert OFF in fin(cfg, capsys)
    assert fin(cfg, capsys, "off") == "It was off already. "


@pytest.mark.parametrize("platform", ["win32", "darwin", "linux"])
def test_switched_off_somewhere_else(cfg, tmp_path, monkeypatch, capsys, platform):
    """In the Task Scheduler window, or with launchctl or systemctl. What is left of the job goes with `off`."""
    system = System(tmp_path, monkeypatch, platform)
    fin(cfg, capsys, "on")
    name = scheduler.job_name(cfg)
    if platform == "win32":
        system.jobs[name] = system.jobs[name].replace("<Settings>", "<Settings>\n    <Enabled>false</Enabled>")
    else:
        del system.jobs[name]
    assert OFF in fin(cfg, capsys)
    assert fin(cfg, capsys, "off") == "Turned off. "
    assert system.jobs == {} and not [p for p in system.home.rglob("*") if p.is_file()]
    assert fin(cfg, capsys, "off") == "It was off already. "


@pytest.mark.parametrize("platform, command", [("win32", "/Create"), ("win32", "/Delete"), ("linux", "enable"), ("linux", "disable")])
def test_a_system_that_refuses(cfg, tmp_path, monkeypatch, capsys, platform, command):
    system = System(tmp_path, monkeypatch, platform)
    if command in ("/Delete", "disable"):
        fin(cfg, capsys, "on")
    system.broken = [f" {command} "]
    text = fin(cfg, capsys, "off" if command in ("/Delete", "disable") else "on", rc=1)
    assert re.fullmatch(rf"Error: '\w+ .*{command}.*' failed: Not today\. ", text)


def test_every_project_has_its_own_job(cfg, tmp_path, monkeypatch, capsys):
    system = System(tmp_path, monkeypatch, "win32")
    other = make_project(tmp_path / "other")
    fin(cfg, capsys, "on")
    assert OFF in fin(other, capsys)
    fin(other, capsys, "on")
    assert len(system.jobs) == 2


# --------------------------------------------------------------------------- Windows

def test_the_windows_task(cfg, tmp_path, monkeypatch, capsys):
    system = System(tmp_path, monkeypatch, "win32")
    fin(cfg, capsys, "on", "--at", "7:05")
    ns = "{http://schemas.microsoft.com/windows/2004/02/mit/task}"
    task = {e.tag.removeprefix(ns): e.text for e in ET.fromstring(system.jobs[scheduler.job_name(cfg)].encode("utf-16")).iter()}
    assert re.fullmatch(r"\d{4}-\d\d-\d\dT07:05:00", task["StartBoundary"]) and task["DaysInterval"] == "1"
    assert task["StartWhenAvailable"] == "true"  # after 07:05, if the computer was off
    assert task["DisallowStartIfOnBatteries"] == task["StopIfGoingOnBatteries"] == "false"
    assert (task["LogonType"], task["RunLevel"]) == ("InteractiveToken", "LeastPrivilege")  # no password, no administrator
    assert str(cfg.root) in task["Description"]
    assert task["Arguments"] == subprocess.list2cmdline(scheduler.command(cfg)[1:])
    assert task["Command"] == scheduler.command(cfg)[0]
    fin(cfg, capsys, "off")
    assert [c.endswith(" /F") for c in system.calls if "/Query" not in c] == [True, True]  # schtasks would ask otherwise


@pytest.mark.skipif(sys.platform != "win32", reason="Windows checks it")
def test_windows_accepts_the_task(cfg, tmp_path, monkeypatch, capsys):
    """Only asks Windows whether the definition is valid; nothing is registered."""
    import ctypes
    from ctypes import wintypes

    assert Path(scheduler.command(cfg)[0]).name == "pythonw.exe"  # so that no window pops up
    system = System(tmp_path, monkeypatch, "win32")
    fin(cfg, capsys, "on")
    monkeypatch.undo()
    xml = system.jobs[scheduler.job_name(cfg)]
    file = tmp_path / "task.xml"
    file.write_text(xml, encoding="utf-16")
    ask = ("$s = New-Object -ComObject Schedule.Service; $s.Connect(); $x = Get-Content -Raw -Encoding Unicode $env:TASK_XML; "
           "$null = $s.GetFolder('\\').RegisterTask('fintrack-test', $x, 1, $null, $null, 3, $null)")  # 1: validate only
    done = subprocess.run(["powershell", "-NoProfile", "-Command", ask], env={**os.environ, "TASK_XML": str(file)},
                          capture_output=True, text=True)
    assert done.returncode == 0, done.stderr

    split = ctypes.windll.shell32.CommandLineToArgvW
    split.restype, split.argtypes = ctypes.POINTER(wintypes.LPWSTR), [wintypes.LPCWSTR, ctypes.POINTER(ctypes.c_int)]
    n = ctypes.c_int()
    line = "python.exe " + ET.fromstring(xml.encode("utf-16")).find(".//{*}Arguments").text
    words = split(line, ctypes.byref(n))
    assert_runs_the_job(cfg, [scheduler.command(cfg)[0], *words[1:n.value]])


# --------------------------------------------------------------------------- macOS

def test_the_mac_job(cfg, tmp_path, monkeypatch, capsys):
    system = System(tmp_path, monkeypatch, "darwin")
    fin(cfg, capsys, "on", "--at", "7:05")
    name = scheduler.job_name(cfg)
    file = system.home / "Library" / "LaunchAgents" / f"{name}.plist"
    job = plistlib.loads(file.read_bytes())
    assert_runs_the_job(cfg, job["ProgramArguments"])
    assert job["Label"] == name and job["StartCalendarInterval"] == {"Hour": 7, "Minute": 5} and job["RunAtLoad"] is True
    assert job["EnvironmentVariables"] == {"PATH": "/opt/homebrew/bin:/usr/bin", "FINTRACK_BROWSER": "/opt/100% $free/chrome"}
    assert system.calls[-2:] == [f"launchctl bootstrap gui/501 {file}", f"launchctl print gui/501/{name}"]
    system.calls.clear()
    fin(cfg, capsys, "on")  # the old job has to go first
    assert system.calls.index(f"launchctl bootout gui/501/{name}") < system.calls.index(f"launchctl bootstrap gui/501 {file}")


def test_a_mac_that_refuses(cfg, tmp_path, monkeypatch, capsys):
    system = System(tmp_path, monkeypatch, "darwin", broken=["bootstrap"])
    assert "Error: launchd refused the job: Not today." in fin(cfg, capsys, "on", rc=1)
    assert OFF in fin(cfg, capsys)
    assert not list(system.home.rglob("*.plist"))  # or the next login would try again


def test_a_mac_job_that_is_running(cfg, tmp_path, monkeypatch, capsys):
    system = System(tmp_path, monkeypatch, "darwin", busy=3)
    fin(cfg, capsys, "on")
    assert f"{ON} 21:30" in fin(cfg, capsys, "on", "--at", "21:30")
    assert system.jobs == {scheduler.job_name(cfg): "on"}
    file = next(system.home.rglob("*.plist"))
    file.rename(file.with_suffix(".old"))  # by hand, which only helps after the next login
    assert OFF in fin(cfg, capsys)
    assert fin(cfg, capsys, "off") == "Turned off. " and system.jobs == {}
    fin(cfg, capsys, "on")
    system.busy = 1000
    assert "Error: launchd didn't remove the job:" in fin(cfg, capsys, "off", rc=1)
    assert list(system.home.rglob("*.plist"))


# --------------------------------------------------------------------------- Linux

def systemd_reads(line):
    """The program and its arguments. Specifiers start with a %, and in the arguments variables with a $, unless doubled."""
    assert not re.search(r"(?<!%)(%%)*%(?!%)", line)
    program, *arguments = [word.replace("%%", "%") for word in shlex.split(line)]
    assert not any(re.search(r"(?<!\$)(\$\$)*\$(?!\$)", a) for a in arguments)
    return [program, *(a.replace("$$", "$") for a in arguments)]


def test_the_linux_timer(cfg, tmp_path, monkeypatch):
    system = System(tmp_path, monkeypatch, "linux")
    monkeypatch.setattr(scheduler.sys, "executable", "/opt/100% $free/python")
    root = PurePosixPath("/home/me", 'Tom & Zoë\'s 100% $HOME "\\')  # Windows doesn't allow such a name
    cfg = replace(cfg, root=root, data_dir=root / "data")
    scheduler.turn_on(cfg, "07:05")
    name = scheduler.job_name(cfg)
    folder = system.home / ".config" / "systemd" / "user"
    service, timer = ((folder / f"{name}.{kind}").read_text(encoding="utf-8") for kind in ("service", "timer"))
    assert "\nOnCalendar=*-*-* 07:05:00\nPersistent=true\n" in timer and "\nWantedBy=timers.target\n" in timer
    assert "\nType=oneshot\n" in service
    assert systemd_reads(re.search(r"(?m)^ExecStart=(.*)$", service)[1]) == scheduler.command(cfg)
    assert not re.search(r"(?<!%)(%%)*%(?!%)", service + timer)
    variables = [shlex.split(v)[0].replace("%%", "%") for v in re.findall(r"(?m)^Environment=(.*)$", service)]
    assert variables == ["PATH=/opt/homebrew/bin:/usr/bin", "FINTRACK_BROWSER=/opt/100% $free/chrome"]
    assert system.calls[-3:] == ["systemctl --user daemon-reload", f"systemctl --user enable {name}.timer",
                                 f"systemctl --user restart {name}.timer"]
    assert scheduler.turn_off(cfg)
    assert system.calls[-2:] == [f"systemctl --user disable --now {name}.timer", "systemctl --user daemon-reload"]


def test_another_folder_for_settings(cfg, tmp_path, monkeypatch, capsys):
    System(tmp_path, monkeypatch, "linux")
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "settings"))
    fin(cfg, capsys, "on")
    assert len(list((tmp_path / "settings" / "systemd" / "user").iterdir())) == 2


@pytest.mark.parametrize("missing", ["systemctl", "a session"])
def test_linux_without_systemd(cfg, tmp_path, monkeypatch, capsys, missing):
    system = System(tmp_path, monkeypatch, "linux", broken=["show-environment"] if missing == "a session" else [])
    if missing == "systemctl":
        monkeypatch.setattr(scheduler.shutil, "which", lambda _name: None)
    assert main(["--project", str(cfg.root), "schedule", "on", "--at", "7:05"]) == 1
    line = capsys.readouterr().out.splitlines()[-1]
    assert line.startswith("5 7 * * * ") and r"100\% " in line  # cron would end the command at a %
    assert_runs_the_job(cfg, shlex.split(line.removeprefix("5 7 * * * ").replace(r"\%", "%")))
    assert not system.home.exists()


# --------------------------------------------------------------------------- the real thing

@pytest.mark.skipif(not os.environ.get("FINTRACK_TEST_SCHEDULER"), reason="registers a real job; CI does it on all three systems")
def test_the_real_scheduler(tmp_path, monkeypatch, capsys):
    odd = "" if sys.platform == "win32" else ' "\\'  # not allowed in a name on Windows
    cfg = make_project(tmp_path / f"Tom & Zoë's 100% $HOME{odd}")
    last_month = date.today().replace(day=1) - timedelta(days=1)
    statement(cfg.inbox_dir, f"{last_month:%Y-%m}")
    if sys.platform == "win32":  # there, a job knows the variables of your account
        lock_pdfs(monkeypatch, "secret")
        write_pdf_plain(cfg.inbox_dir / "locked.pdf", statement_transactions(), date(2025, 7, 1), date(2025, 9, 30))
        subprocess.run(["setx", "FIN_PDF_PASSWORD_TEST", "secret"], check=True)
    name, log = scheduler.job_name(cfg), cfg.data_dir / scheduler.LOG_NAME
    run_now, switch_off = {
        "win32": (["schtasks", "/Run", "/TN", name], ["schtasks", "/Change", "/TN", name, "/DISABLE"]),
        "darwin": (None, ["launchctl", "bootout", f"gui/{getattr(os, 'getuid', int)()}/{name}"]),  # it runs as soon as it is on
    }.get(sys.platform, (["systemctl", "--user", "start", f"{name}.service"], ["systemctl", "--user", "disable", "--now", f"{name}.timer"]))
    try:
        assert f"{ON} 23:58" in fin(cfg, capsys, "on", "--at", "23:58")
        assert f"{ON} 23:59" in fin(cfg, capsys, "on", "--at", "23:59")
        if run_now:
            subprocess.run(run_now, check=True, timeout=300)
        give_up = time.monotonic() + 180
        while "Report: " not in (text := log.read_text(encoding="utf-8") if log.exists() else "no log") and time.monotonic() < give_up:
            time.sleep(1)
        assert (cfg.reports_dir / f"Money report {last_month:%Y-%m}.pdf").exists(), text
        assert not list(cfg.inbox_dir.iterdir()), text
        status = fin(cfg, capsys)
        assert "Last run: " in status and "the report was made on" in status
        subprocess.run(switch_off, check=True, timeout=60)
        assert OFF in fin(cfg, capsys)
    finally:
        if sys.platform == "win32":
            subprocess.run(["reg", "delete", r"HKCU\Environment", "/v", "FIN_PDF_PASSWORD_TEST", "/f"], check=True)
        last_words = fin(cfg, capsys, "off")
    assert last_words == "Turned off. "
    assert fin(cfg, capsys, "off") == "It was off already. "
