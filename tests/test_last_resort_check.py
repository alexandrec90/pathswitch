import json
import types

import pytest
from scriptload import load_script

check = load_script("last_resort_check", "checks/last_resort_check.py")

ON_NEIGHBOUR = "    Name   : Wi-Fi\n    State  : connected\n    SSID   : Neighbour\n"
ON_PHONE = ON_NEIGHBOUR.replace("Neighbour", "My Phone")
IN_RANGE = "Interface name : Wi-Fi\nSSID 1 : Neighbour\nSSID 2 : My Phone\nSSID 3 :\n"
ALONE = "Interface name : Wi-Fi\nSSID 1 : Neighbour\n"
REPLY = "Reply from 1.1.1.1: bytes=32 time=27ms TTL=58\n"
AUTO = "    Connection mode        : Connect automatically\n"


def windows(monkeypatch, interfaces, networks=ALONE, ping="", profile=""):
    said = {"interfaces": interfaces, "networks": networks, "profile": profile}

    def run(argv):
        return types.SimpleNamespace(stdout=ping if argv[0] == "ping" else said[argv[3]])

    monkeypatch.setattr(check, "run", run)
    monkeypatch.setattr(check.time, "sleep", lambda s: None)


def test_parsers():
    assert check.joined(ON_NEIGHBOUR) == {"Neighbour"}
    assert check.visible(IN_RANGE) == {"Neighbour", "My Phone"}
    assert check.automatic(AUTO)
    assert not check.automatic(AUTO.replace("automatically", "manually"))


def test_listed_reads_names_and_survives_a_bad_file(tmp_path):
    p = tmp_path / "config.json"
    assert check.listed(p, "last_resort") == []
    p.write_text(json.dumps({"last_resort": ["Neighbour"]}), encoding="utf-8")
    assert check.listed(p, "last_resort") == ["Neighbour"]


@pytest.mark.parametrize(
    ("interfaces", "networks", "ping", "bad"),
    [
        (ON_PHONE, IN_RANGE, REPLY, False),
        (ON_NEIGHBOUR, IN_RANGE, "", True),  # the owner's phone was there
        (ON_NEIGHBOUR, ALONE, REPLY, True),  # the main network answers
        (ON_NEIGHBOUR, ALONE, "", False),  # nothing else left: what it is for
    ],
)
def test_needless(monkeypatch, interfaces, networks, ping, bad):
    windows(monkeypatch, interfaces, networks, ping)
    assert check.needless(["Neighbour"], ["My Phone"]) is bad


def test_main_reports(monkeypatch, tmp_path, capsys):
    p = tmp_path / "config.json"
    p.write_text(json.dumps({"last_resort": ["Neighbour"]}), encoding="utf-8")
    monkeypatch.setattr(check, "CONFIG", p)
    windows(monkeypatch, ON_NEIGHBOUR, ping=REPLY, profile=AUTO)
    assert check.main(["report"]) == 0
    out = capsys.readouterr().out
    assert "last_resort_listed = 1\njoins_automatically = 1\nused_needlessly = 1" in out
    assert check.main([]) == 2


def test_run_returns_what_the_command_said(monkeypatch):
    done = types.SimpleNamespace(stdout="ok")
    monkeypatch.setattr(check.subprocess, "run", lambda argv, **kw: done)
    assert check.run(["netsh"]) is done
