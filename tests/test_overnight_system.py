"""power.py parsing and launchd.py install/uninstall/status, without touching the real system."""
import plistlib

import pytest

from sentient import config
from sentient.overnight import launchd, power

BATTERY = """Now drawing from 'Battery Power'
 -InternalBattery-0 (id=22610019)\t58%; discharging; 5:05 remaining present: true
"""
CHARGING = """Now drawing from 'AC Power'
 -InternalBattery-0 (id=22610019)\t91%; charging; 0:40 remaining present: true
"""
DESKTOP = "Now drawing from 'AC Power'\n"


def test_parse_pmset():
    b = power.parse_pmset(BATTERY)
    assert b == {"ac": False, "present": True, "percent": 58, "state": "discharging", "remaining": "5:05",
                 "source": "Battery Power"}
    c = power.parse_pmset(CHARGING)
    assert c["ac"] and c["percent"] == 91 and c["state"] == "charging"
    d = power.parse_pmset(DESKTOP)
    assert d["ac"] and not d["present"] and d["percent"] is None
    assert power.parse_pmset(None)["ac"] is True  # can't tell: desktops have no battery


def test_power_functions(monkeypatch):
    monkeypatch.setattr(power, "_run", lambda cmd, timeout=10: BATTERY if cmd[0] == "pmset" else
                        '  |   "HIDIdleTime" = 19932978083\n')
    assert power.on_ac_power() is False
    assert power.battery()["percent"] == 58
    assert power.idle_seconds() == pytest.approx(19.932978083)
    monkeypatch.setattr(power, "_run", lambda cmd, timeout=10: None)
    assert power.idle_seconds() == 0.0


@pytest.fixture
def agents(tmp_path, monkeypatch):
    calls = []
    state = {"loaded": False}

    def fake(*args):
        calls.append(args)
        if args[0] == "bootstrap":
            state["loaded"] = True
            return 0, ""
        if args[0] == "bootout":
            was = state["loaded"]
            state["loaded"] = False
            return (0, "") if was else (3, "Boot-out failed: 3: No such process")
        if args[0] == "print":
            return (0, "com.sentient.daemon = {\n\tstate = running\n\tpid = 4242\n}") if state["loaded"] else (113, "")
        if args[0] == "list":
            return 1, ""
        return 1, "unexpected"

    monkeypatch.setattr(launchd, "LAUNCH_AGENTS_DIR", tmp_path / "LaunchAgents")
    monkeypatch.setattr(launchd, "_launchctl", fake)
    return calls


def test_launchd_install_status_uninstall(agents, tmp_path):
    st = launchd.status()
    assert st["installed"] is False and st["loaded"] is False
    res = launchd.install()
    assert res["ok"] and res["installed"] and res["loaded"] and res["pid"] == 4242 and res["state"] == "running"
    p = tmp_path / "LaunchAgents" / "com.sentient.daemon.plist"
    assert str(p) == res["path"]
    pl = plistlib.loads(p.read_bytes())
    assert pl["Label"] == "com.sentient.daemon"
    assert pl["ProgramArguments"][-1] == "daemon"
    assert pl["RunAtLoad"] is True and pl["KeepAlive"] is True
    assert pl["StandardOutPath"].startswith(str(config.home() / "logs"))
    assert pl["EnvironmentVariables"]["SENTIENT_HOME"] == str(config.home())
    assert any(c[0] == "bootstrap" and c[1].startswith("gui/") for c in agents)
    res = launchd.uninstall()
    assert res["ok"] and res["removed"] and not p.exists() and res["loaded"] is False


def test_launchd_falls_back_to_load(agents, monkeypatch, tmp_path):
    calls = []

    def legacy(*args):
        calls.append(args)
        if args[0] == "load":
            return 0, ""
        if args[0] == "list":
            return 0, '{\n\t"PID" = 77;\n\t"Label" = "com.sentient.daemon";\n};'
        return 5, "Bootstrap failed: 5: Input/output error"

    monkeypatch.setattr(launchd, "_launchctl", legacy)
    res = launchd.install()
    assert res["ok"] and res["method"] == "load" and res["pid"] == 77
    assert ("load", "-w", res["path"]) in calls
