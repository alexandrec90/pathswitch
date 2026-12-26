import argparse
import datetime as dt
import fnmatch
import json
import subprocess
import tomllib
import types
import xml.dom.minidom

import pytest
from scriptload import ROOT, load_script

from pathswitch import startupapp

deploy = load_script("deploy", "scripts/deploy.py")

BASE = {"relay": "1.2.3.4", "peer_public_key": "OLD", "games": {"Game.exe": ["198.51.100.0/24"]}}


def test_every_task_deploy_registers_is_claimed_in_the_manifest():
    # devkit's fix pass files a root-folder task no project claims as unowned
    # (scheduled-job-unowned, e3cfbcfc), and judges a claimed one as this project's.
    manifest = tomllib.loads((ROOT / ".devkit.toml").read_text(encoding="utf-8"))
    claimed = manifest["schedule"]["tasks"]
    assert deploy.TASK_NAME in claimed
    assert deploy.TRAY_TASK in claimed


def test_task_xml_is_well_formed_and_hidden_system():
    text = deploy.task_xml(r"C:\Py\python.exe", r"C:\Program Files\pathswitch\scripts\watcher.py")
    utf8 = text.replace('encoding="UTF-16"', 'encoding="UTF-8"')
    doc = xml.dom.minidom.parseString(utf8)  # noqa: S318 - the XML this test just generated

    def get(tag):
        return doc.getElementsByTagName(tag)[0].firstChild.data

    assert get("UserId") == "S-1-5-18"
    assert get("Hidden") == "true"
    assert not doc.getElementsByTagName("Triggers")[0].childNodes  # only the tray starts it
    assert get("ExecutionTimeLimit") == "PT0S"
    assert get("MultipleInstancesPolicy") == "IgnoreNew"
    assert get("Command") == r"C:\Py\python.exe"
    assert get("Arguments") == r'"C:\Program Files\pathswitch\scripts\watcher.py"'


def test_task_xml_escapes_markup():
    text = deploy.task_xml("C:\\a&b\\python.exe", "C:\\x<y>\\f.py")
    assert "a&amp;b" in text
    assert "x&lt;y&gt;" in text


def test_parse_game():
    assert deploy.parse_game("Game.exe=1.2.3.0/24, 5.6.0.0/16") == (
        "Game.exe",
        ["1.2.3.0/24", "5.6.0.0/16"],
    )


@pytest.mark.parametrize("spec", ["Game.exe", "=1.2.3.0/24", "Game.exe=", "Game.exe=,"])
def test_parse_game_rejects(spec):
    with pytest.raises(ValueError):
        deploy.parse_game(spec)


def test_build_config_merges_and_validates():
    cfg = deploy.build_config(dict(BASE), None, "NEW")
    assert cfg["peer_public_key"] == "NEW"
    assert cfg["games"] == BASE["games"]
    fresh = deploy.build_config(None, "5.6.7.8", "K", ["Game.exe=198.51.100.0/24"])
    assert fresh["relay"] == "5.6.7.8"


def test_build_config_game_flag_replaces_one_game_keeps_others():
    cfg = deploy.build_config(
        dict(BASE), None, None, ["Other.exe=203.0.113.0/24", "Game.exe=192.0.2.0/24"]
    )
    assert cfg["games"] == {"Game.exe": ["192.0.2.0/24"], "Other.exe": ["203.0.113.0/24"]}


def test_build_config_adds_hotspots_once_keeping_existing():
    cfg = deploy.build_config(dict(BASE), None, None, None, ["My Phone"])
    assert cfg["hotspots"] == ["My Phone"]
    again = deploy.build_config(cfg, None, None, None, ["Spare", "My Phone", " Spare ", ""])
    assert again["hotspots"] == ["My Phone", "Spare"]
    assert "hotspots" not in deploy.build_config(dict(BASE), None, None)


def test_build_config_adds_refused_ipv6_ranges_once():
    cfg = deploy.build_config(dict(BASE), None, None, None, None, ["2001:db8::/32"])
    assert cfg["ipv6_refused"] == ["2001:db8::/32"]
    again = deploy.build_config(cfg, None, None, None, None, ["2001:db8::/32"])
    assert again["ipv6_refused"] == ["2001:db8::/32"]
    with pytest.raises(ValueError, match="IPv6 ranges only"):
        deploy.build_config(dict(BASE), None, None, None, None, ["198.51.100.0/24"])


def test_build_config_refuses_incomplete():
    with pytest.raises(ValueError):
        deploy.build_config(None, "5.6.7.8", "K")
    with pytest.raises(ValueError):
        deploy.build_config(None, "5.6.7.8", None, ["Game.exe=198.51.100.0/24"])


def make_tree(root, body=b"x = 1\n"):
    (root / "pathswitch").mkdir(parents=True)
    (root / "scripts").mkdir()
    (root / "pathswitch" / "a.py").write_bytes(body)
    (root / "scripts" / "watcher.py").write_bytes(b"print()\n")
    (root / "scripts" / "tray.py").write_bytes(b"print()\n")
    (root / "scripts" / "deploy.py").write_bytes(b"print()\n")


def test_source_hash_changes_with_content(tmp_path):
    a, b = tmp_path / "a", tmp_path / "b"
    make_tree(a)
    make_tree(b, b"x = 2\n")
    assert deploy.source_hash(a) != deploy.source_hash(b)


def test_source_hash_ignores_line_endings(tmp_path):
    a, b = tmp_path / "a", tmp_path / "b"
    make_tree(a, b"x = 1\n")
    make_tree(b, b"x = 1\r\n")
    assert deploy.source_hash(a) == deploy.source_hash(b)


def test_source_files_lists_package_watcher_tray_and_the_deploy(tmp_path):
    make_tree(tmp_path)
    names = [p.name for p in deploy.source_files(tmp_path)]
    assert names == ["a.py", "watcher.py", "tray.py", "deploy.py"]


def test_source_hash_changes_with_the_install_steps(tmp_path):
    """A fix to deploy.py alone (restarting the tray) must install again, not read as
    'already installed; nothing to do'."""
    a, b = tmp_path / "a", tmp_path / "b"
    make_tree(a)
    make_tree(b)
    (b / "scripts" / "deploy.py").write_bytes(b"restart_tray()\n")
    assert deploy.source_hash(a) != deploy.source_hash(b)


# ---- tray task / off switch ----


def test_tray_task_has_no_trigger_and_runs_unelevated_for_users():
    """A logon trigger would start the tray whatever Startup apps says (2026-12-24)."""
    text = deploy.tray_task_xml(
        r"C:\Py\pythonw.exe", r"C:\Program Files\pathswitch\scripts\tray.py"
    )
    utf8 = text.replace('encoding="UTF-16"', 'encoding="UTF-8"')
    doc = xml.dom.minidom.parseString(utf8)  # noqa: S318 - the XML this test just generated

    def get(tag):
        return doc.getElementsByTagName(tag)[0].firstChild.data

    assert not doc.getElementsByTagName("Triggers")[0].childNodes
    assert get("GroupId") == "S-1-5-32-545"
    assert get("RunLevel") == "LeastPrivilege"
    assert get("Command") == r"C:\Py\pythonw.exe"
    assert not doc.getElementsByTagName("UserId")  # never SYSTEM: it must reach the desktop


def test_control_acl_grants_users_modify_on_the_file_only(tmp_path):
    cmd = deploy.control_acl_cmd(tmp_path / "control.json")
    assert cmd == ["icacls", str(tmp_path / "control.json"), "/grant", "*S-1-5-32-545:(M)"]


def test_windowless_prefers_pythonw(tmp_path):
    (tmp_path / "python.exe").write_bytes(b"")
    assert deploy.windowless(str(tmp_path / "python.exe")) == str(tmp_path / "python.exe")
    (tmp_path / "pythonw.exe").write_bytes(b"")
    assert deploy.windowless(str(tmp_path / "python.exe")) == str(tmp_path / "pythonw.exe")


def test_ensure_switch_creates_on_and_keeps_owner_choice(target):
    deploy.ensure_switch({"steps": []})
    assert json.loads(deploy.CONTROL_PATH.read_text("utf-8")) == {"enabled": True}
    deploy.CONTROL_PATH.write_text('{"enabled": false}', encoding="utf-8")
    deploy.ensure_switch({"steps": []})
    assert json.loads(deploy.CONTROL_PATH.read_text("utf-8")) == {"enabled": False}
    assert [c[0] for c in target.calls] == ["icacls", "icacls"]


def test_ensure_switch_raises_when_icacls_fails(target, monkeypatch):
    monkeypatch.setattr(deploy, "_run", FakeRun(fail="icacls"))
    with pytest.raises(RuntimeError, match="icacls failed"):
        deploy.ensure_switch({"steps": []})


# ---- is_admin / real_python ----


def test_is_admin_is_false_without_windll(monkeypatch):
    monkeypatch.setattr(deploy, "ctypes", types.SimpleNamespace())
    assert deploy.is_admin() is False


def test_is_admin_reads_shell32(monkeypatch):
    shell32 = types.SimpleNamespace(IsUserAnAdmin=lambda: 1)
    fake = types.SimpleNamespace(windll=types.SimpleNamespace(shell32=shell32))
    monkeypatch.setattr(deploy, "ctypes", fake)
    assert deploy.is_admin() is True


def test_real_python_prefers_the_base_interpreter(tmp_path, monkeypatch):
    (tmp_path / "python.exe").write_bytes(b"")
    monkeypatch.setattr(deploy.sys, "base_prefix", str(tmp_path))
    assert deploy.real_python() == str(tmp_path / "python.exe")


def _link(target, alias):
    """A directory junction on Windows, as uv's `cpython-3.14-...` alias is; a symlink elsewhere."""
    try:
        import _winapi

        _winapi.CreateJunction(str(target), str(alias))
    except (ImportError, AttributeError):
        alias.symlink_to(target, target_is_directory=True)


def test_real_python_resolves_a_junction_the_system_task_would_refuse(tmp_path, monkeypatch):
    """The SYSTEM task may not traverse a junction a user made ("The path cannot be
    traversed because it contains an untrusted mount point"), and uv reaches its Python
    through one: a deploy run as `python` registered a watcher that could never start."""
    real = tmp_path / "cpython-3.14.11"
    real.mkdir()
    (real / "python.exe").write_bytes(b"")
    alias = tmp_path / "cpython-3.14"
    _link(real, alias)
    monkeypatch.setattr(deploy.sys, "base_prefix", str(alias))
    assert deploy.real_python() == str((real / "python.exe").resolve())
    assert "cpython-3.14.11" in deploy.real_python()


def test_real_python_falls_back_to_the_running_interpreter(tmp_path, monkeypatch):
    monkeypatch.setattr(deploy.sys, "base_prefix", str(tmp_path / "none"))
    assert deploy.real_python() == str(deploy.Path(deploy.sys.executable).resolve())


# ---- register_task / install / main ----


class FakeRun:
    """Stands in for `_run`: records each argv and fails the ones naming `fail`."""

    def __init__(self, fail=None):
        self.fail = fail
        self.calls = []

    def __call__(self, argv):
        self.calls.append(argv)
        code = 1 if self.fail and self.fail in argv else 0
        return subprocess.CompletedProcess(argv, code, stdout="out", stderr="err")


def test_register_creates_the_named_task_only(monkeypatch):
    run = FakeRun()
    monkeypatch.setattr(deploy, "_run", run)
    deploy.register("pathswitch-tray", "<Task/>")
    assert len(run.calls) == 1
    assert run.calls[0][:4] == ["schtasks", "/Create", "/TN", "pathswitch-tray"]


def test_register_task_creates_then_runs(monkeypatch, tmp_path):
    run = FakeRun()
    monkeypatch.setattr(deploy, "_run", run)
    deploy.register_task(tmp_path / "watcher.py")
    assert [c[1] for c in run.calls if c[0] == "schtasks"] == ["/Create", "/Run"]
    assert run.calls[1] == deploy.access_cmd()


def test_access_cmd_lets_signed_in_users_run_the_task_and_no_more():
    """The watcher runs as SYSTEM: a user who could change its task would be SYSTEM."""
    script = deploy.access_cmd()[-1]
    assert "GetFolder('\\').GetTask('pathswitch').SetSecurityDescriptor(" in script
    assert "'D:(A;;FA;;;BA)(A;;FA;;;SY)(A;;GRGX;;;IU)'" in script


def test_register_task_raises_when_the_tray_may_not_start_it(monkeypatch, tmp_path):
    monkeypatch.setattr(deploy, "_run", FakeRun(fail=deploy.access_cmd()[-1]))
    with pytest.raises(RuntimeError, match="letting the tray start pathswitch failed"):
        deploy.register_task(tmp_path / "watcher.py")


@pytest.mark.parametrize("step", ["/Create", "/Run"])
def test_register_task_raises_when_schtasks_fails(monkeypatch, tmp_path, step):
    monkeypatch.setattr(deploy, "_run", FakeRun(fail=step))
    with pytest.raises(RuntimeError, match=f"schtasks {step} failed: outerr"):
        deploy.register_task(tmp_path / "watcher.py")


def ns(**given):
    flags = ("relay", "peer", "game", "hotspot", "refuse_ipv6", "last_resort")
    return argparse.Namespace(**{**dict.fromkeys(flags), **given})


@pytest.fixture
def target(tmp_path, monkeypatch):
    """Install, config and artifact paths under tmp_path, schtasks stubbed out."""
    monkeypatch.setattr(deploy, "INSTALL_DIR", tmp_path / "install")
    monkeypatch.setattr(deploy, "DEFAULT_PATH", tmp_path / "data" / "config.json")
    monkeypatch.setattr(deploy, "CONTROL_PATH", tmp_path / "data" / "control.json")
    monkeypatch.setattr(deploy, "ARTIFACT", tmp_path / "logs" / "deploy.json")
    monkeypatch.setattr(deploy, "OLD_SHORTCUT", tmp_path / "pathswitch tray.lnk")
    monkeypatch.setattr(deploy, "DEPLOY_LOG", tmp_path / "netlog" / "deploy.log")
    run = FakeRun()
    monkeypatch.setattr(deploy, "_run", run)
    return run


def test_install_refuses_without_elevation(target, monkeypatch):
    monkeypatch.setattr(deploy, "is_admin", lambda: False)
    with pytest.raises(PermissionError):
        deploy.install(ns(), {"steps": []})
    assert target.calls == []


def test_install_writes_config_copies_and_registers(target, monkeypatch):
    monkeypatch.setattr(deploy, "is_admin", lambda: True)
    report: dict = {"steps": []}
    deploy.install(ns(relay="5.6.7.8", peer="K", game=["Game.exe=198.51.100.0/24"]), report)
    cfg = json.loads(deploy.DEFAULT_PATH.read_text("utf-8"))
    assert cfg["relay"] == "5.6.7.8"
    assert (deploy.INSTALL_DIR / "scripts" / "watcher.py").exists()
    assert (deploy.INSTALL_DIR / "pathswitch" / "pathquality.py").exists()
    assert (deploy.INSTALL_DIR / "scripts" / "tray.py").exists()
    schtasks = [c[1:4] for c in target.calls if c[0] == "schtasks"]
    assert [c[0] for c in schtasks] == ["/End", "/Create", "/Run", "/Create", "/End", "/Run"]
    assert [c[2] for c in schtasks[3:]] == ["pathswitch-tray"] * 3
    assert json.loads(deploy.CONTROL_PATH.read_text("utf-8")) == {"enabled": True}
    assert "task pathswitch registered and started" in report["steps"]
    assert "task pathswitch-tray registered (no trigger)" in report["steps"]
    added = [c for c in target.calls if c[:2] == ["reg", "add"]]
    assert [c[2] for c in added[1:]] == [startupapp.APPROVED_KEY, startupapp.RUN_KEY]
    assert deploy.tunnel_on_demand_cmd("pathswitch") in target.calls
    named = deploy.INSTALL_DIR / "pathswitch.exe"  # the label Startup apps shows
    assert added[-1][added[-1].index("/d") + 1] == f'"{named}"'
    assert any(f"/out:{named}" in c for c in target.calls)
    assert report["steps"][-1] == "tray restarted on the new build"
    assert deploy.simultaneous_connections_cmd() in target.calls


@pytest.mark.parametrize(("pids", "restarted"), [("", False), ("4321\n", True)])
def test_install_leaves_a_tray_that_is_off_closed(target, monkeypatch, pids, restarted):
    """Off in Startup apps: no deploy brings the tray back, but one opened by hand is
    replaced by the new build."""
    monkeypatch.setattr(deploy, "is_admin", lambda: True)
    monkeypatch.setattr(deploy.startupapp, "is_off", lambda _run: True)

    def run(argv):
        done = target(argv)
        if argv == deploy.find_processes_cmd(deploy.TRAY_PATTERN):
            done.stdout = pids
        return done

    monkeypatch.setattr(deploy, "_run", run)
    report: dict = {"steps": []}
    deploy.install(ns(relay="5.6.7.8", peer="K", game=["Game.exe=198.51.100.0/24"]), report)
    assert (["schtasks", "/Run", "/TN", "pathswitch-tray"] in target.calls) is restarted
    assert ("tray restarted on the new build" in report["steps"]) is restarted


@pytest.mark.parametrize(
    ("approval", "pids", "want"),
    [
        (None, "", ("new", "closed")),
        ("03" + "00" * 11, "", ("off", "closed")),
        ("02" + "00" * 11, "4321\n", ("on", "open")),
    ],
)
def test_owner_state_reads_the_entry_and_the_tray(monkeypatch, approval, pids, want):
    def run(argv):
        if argv[0] != "reg":
            return subprocess.CompletedProcess(argv, 0, pids, "")
        line = f"    pathswitch    REG_BINARY    {approval}\n"
        return subprocess.CompletedProcess(argv, int(approval is None), line, "")

    monkeypatch.setattr(deploy, "_run", run)
    assert deploy.owner_state() == want


def test_log_install_writes_what_the_check_reads(target):
    """The deploy writes the line and checks/lifecycle_check.py parses it: one format."""
    check = load_script("lifecycle_check", "checks/lifecycle_check.py")
    now = dt.datetime(2026, 12, 26, 3, 0, 0, 5000)
    deploy.log_install("abc", ("on", "closed"), "on", now)
    deploy.log_install("abc", ("off", "open"), "on", now)
    found = check.across_deploys(check.read(deploy.DEPLOY_LOG), [])
    assert (found["kept_on"], found["choice_changed"], found["not_restarted"]) == (1, 1, 1)


def test_main_logs_how_the_install_found_and_left_the_owners_choice(target, monkeypatch):
    found = iter([("on", "open"), ("off", "open")])
    monkeypatch.setattr(deploy, "owner_state", lambda: next(found))
    monkeypatch.setattr(deploy, "install", lambda args, report: deploy.INSTALL_DIR.mkdir())
    assert deploy.main([]) == 0
    line = deploy.DEPLOY_LOG.read_text("utf-8")
    version = (deploy.INSTALL_DIR / "VERSION").read_text("utf-8")
    assert line.endswith(f" INSTALLED {version}: Startup apps on -> off, tray was open\n")
    assert deploy.main([]) == 0  # already installed: nothing happened, nothing logged
    assert deploy.DEPLOY_LOG.read_text("utf-8") == line


def test_install_raises_when_the_shortcut_cannot_be_written(target, monkeypatch):
    monkeypatch.setattr(deploy, "is_admin", lambda: True)
    monkeypatch.setattr(deploy, "shortcut_cmd", lambda *_a: ["shortcut"])
    monkeypatch.setattr(deploy, "_run", FakeRun(fail="shortcut"))
    with pytest.raises(RuntimeError, match="Start menu shortcut failed"):
        deploy.install(
            ns(relay="5.6.7.8", peer="K", game=["Game.exe=198.51.100.0/24"]), {"steps": []}
        )


def test_shortcut_cmd_targets_the_launcher():
    script = deploy.shortcut_cmd(deploy.Path(r"C:\Program Files\x\pathswitch.exe"))[-1]
    assert r"$s.TargetPath = 'C:\Program Files\x\pathswitch.exe'" in script


def test_install_removes_what_the_old_name_left(target, monkeypatch):
    monkeypatch.setattr(deploy, "is_admin", lambda: True)
    old = [deploy.OLD_SHORTCUT, deploy.INSTALL_DIR / "pathswitch tray.exe"]
    for path in old:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"")
    deploy.install(ns(relay="5.6.7.8", peer="K", game=["Game.exe=198.51.100.0/24"]), {"steps": []})
    assert not any(path.exists() for path in old)


def test_tunnel_on_demand_cmd_stops_it_starting_with_windows():
    assert deploy.tunnel_on_demand_cmd("t") == [
        "sc",
        "config",
        "WireGuardTunnel$t",
        "start=",
        "demand",
    ]


def test_restart_tray_ends_the_logon_instance_stops_strays_then_runs(monkeypatch):
    """2026-12-19: the deploy replaced tray.py but the owner's tray, started the day
    before, kept running the old code; its logon instance made a bare /Run a no-op."""
    run = FakeRun()
    monkeypatch.setattr(deploy, "_run", run)
    deploy.restart_tray()
    assert run.calls[0] == ["schtasks", "/End", "/TN", "pathswitch-tray"]
    assert run.calls[1] == deploy.stop_processes_cmd(deploy.TRAY_PATTERN)
    assert run.calls[2] == ["schtasks", "/Run", "/TN", "pathswitch-tray"]


def test_restart_tray_raises_when_the_tray_cannot_start(monkeypatch):
    monkeypatch.setattr(deploy, "_run", FakeRun(fail="/Run"))
    with pytest.raises(RuntimeError, match="schtasks /Run pathswitch-tray failed"):
        deploy.restart_tray()


def test_restart_tray_tolerates_no_running_tray(monkeypatch):
    """/End fails when no instance runs (the owner closed the tray): that is fine."""
    run = FakeRun(fail="/End")
    monkeypatch.setattr(deploy, "_run", run)
    deploy.restart_tray()
    assert run.calls[-1][1] == "/Run"


def test_stop_processes_cmd_spares_itself_and_matches_the_pattern():
    cmd = deploy.stop_processes_cmd(deploy.TRAY_PATTERN)
    assert cmd[:3] == ["powershell", "-NoProfile", "-Command"]
    assert "$_.ProcessId -ne $PID" in cmd[3]
    assert "$_.Name -like 'python*'" in cmd[3]
    assert f"-like '{deploy.TRAY_PATTERN}' }}" in cmd[3]


@pytest.mark.parametrize("script", ["tray.py", "watcher.py"])
def test_only_the_installed_script_is_taken_for_pathswitch(script):
    """2026-12-25: a deploy took an agent whose command line named pathswitch's tray.py for
    an open tray, killed it, and opened a tray the owner had closed."""
    pattern = {"tray.py": deploy.TRAY_PATTERN, "watcher.py": deploy.WATCHER_PATTERN}[script]

    def taken(command_line):
        return fnmatch.fnmatchcase(command_line.lower(), pattern.lower())

    assert taken(rf'"C:\py\pythonw.exe" "C:\Program Files\pathswitch\scripts\{script}"')
    assert not taken(f'claude.exe --prompt "kill pathswitch\'s {script}, then deploy"')
    assert not taken(rf"C:\code\pathswitch\.venv\Scripts\python.exe -m pytest tests\test_{script}")


def test_install_keeps_wifi_beside_ethernet_with_the_policy_value_zero():
    """Windows' default dropped the hotspot while Ethernet was up (2026-12-14)."""
    cmd = deploy.simultaneous_connections_cmd()
    assert cmd[:3] == ["reg", "add", deploy.WCM_POLICY_KEY]
    assert deploy.WCM_POLICY_KEY.endswith(r"\WcmSvc\GroupPolicy")
    assert cmd[cmd.index("/v") + 1] == "fMinimizeConnections"
    assert cmd[cmd.index("/t") + 1] == "REG_DWORD"
    assert cmd[cmd.index("/d") + 1] == "0"
    assert cmd[-1] == "/f"


def test_install_raises_when_the_policy_cannot_be_set(target, monkeypatch):
    monkeypatch.setattr(deploy, "is_admin", lambda: True)
    monkeypatch.setattr(deploy, "_run", FakeRun(fail="fMinimizeConnections"))
    with pytest.raises(RuntimeError, match=r"fMinimizeConnections|reg add"):
        deploy.install(
            ns(relay="5.6.7.8", peer="K", game=["Game.exe=198.51.100.0/24"]), {"steps": []}
        )


def test_install_writes_hotspots_to_the_config(target, monkeypatch):
    monkeypatch.setattr(deploy, "is_admin", lambda: True)
    deploy.install(
        ns(relay="5.6.7.8", peer="K", game=["Game.exe=198.51.100.0/24"], hotspot=["My Phone"]),
        {"steps": []},
    )
    assert json.loads(deploy.DEFAULT_PATH.read_text("utf-8"))["hotspots"] == ["My Phone"]


def test_install_keeps_a_last_resort_from_being_joined_by_windows(target, monkeypatch):
    """Windows had joined the neighbour's network by itself (2026-12-16)."""
    monkeypatch.setattr(deploy, "is_admin", lambda: True)
    flags = ns(relay="5.6.7.8", peer="K", game=["Game.exe=198.51.100.0/24"])
    flags.last_resort = ["Neighbour"]
    deploy.install(flags, {"steps": []})
    assert json.loads(deploy.DEFAULT_PATH.read_text("utf-8"))["last_resort"] == ["Neighbour"]
    assert deploy.manual_join_cmd("Neighbour") in target.calls
    assert deploy.manual_join_cmd("Neighbour")[-2:] == ["name=Neighbour", "connectionmode=manual"]


def test_add_names_appends_each_missing_name_once():
    data = {"k": ["a"]}
    deploy.add_names(data, "k", ["b", "a", " b "])
    deploy.add_names(data, "other", None)
    assert data == {"k": ["a", "b"]}


def test_main_installs_when_only_a_hotspot_is_given(target, monkeypatch):
    deploy.INSTALL_DIR.mkdir(parents=True)
    (deploy.INSTALL_DIR / "VERSION").write_text(deploy.source_hash(ROOT), encoding="utf-8")
    seen = []
    monkeypatch.setattr(deploy, "install", lambda args, report: seen.append(args.hotspot))
    assert deploy.main(["--hotspot", "My Phone"]) == 0
    assert seen == [["My Phone"]]


def test_main_does_nothing_when_already_installed(target):
    deploy.INSTALL_DIR.mkdir(parents=True)
    (deploy.INSTALL_DIR / "VERSION").write_text(deploy.source_hash(ROOT), encoding="utf-8")
    assert deploy.main([]) == 0
    report = json.loads(deploy.ARTIFACT.read_text("utf-8"))
    assert report["steps"] == ["already installed; nothing to do"]
    assert target.calls == []


def test_main_stamps_the_version_after_an_install(target, monkeypatch):
    monkeypatch.setattr(deploy, "install", lambda args, report: deploy.INSTALL_DIR.mkdir())
    assert deploy.main(["--relay", "5.6.7.8"]) == 0
    assert (deploy.INSTALL_DIR / "VERSION").read_text("utf-8") == deploy.source_hash(ROOT)
    assert json.loads(deploy.ARTIFACT.read_text("utf-8"))["ok"] is True


def test_main_reports_a_failed_install_in_the_artifact(target, monkeypatch):
    monkeypatch.setattr(deploy, "is_admin", lambda: False)
    assert deploy.main([]) == 1
    report = json.loads(deploy.ARTIFACT.read_text("utf-8"))
    assert report["ok"] is False
    assert "PermissionError" in report["error"]
    assert not (deploy.INSTALL_DIR / "VERSION").exists()


def test_main_lets_an_unexpected_error_through(target, monkeypatch):
    def broken(args, report):
        raise KeyError("bug")

    monkeypatch.setattr(deploy, "install", broken)
    with pytest.raises(KeyError):
        deploy.main([])
