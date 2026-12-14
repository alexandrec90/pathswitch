import json

from scriptload import load_script

tray = load_script("tray", "scripts/tray.py")


def test_read_status_reads_a_dict(tmp_path):
    p = tmp_path / "status.json"
    p.write_text(json.dumps({"time": "x"}), encoding="utf-8")
    assert tray.read_status(p) == {"time": "x"}


def test_read_status_missing_garbled_or_not_a_dict_is_none(tmp_path):
    assert tray.read_status(tmp_path / "none.json") is None
    p = tmp_path / "status.json"
    p.write_text("{", encoding="utf-8")
    assert tray.read_status(p) is None
    p.write_text("[1]", encoding="utf-8")
    assert tray.read_status(p) is None


def test_write_switch_writes_the_control_file(tmp_path):
    p = tmp_path / "control.json"
    assert tray.write_switch(False, p) is True
    assert json.loads(p.read_text(encoding="utf-8")) == {"enabled": False}


def test_write_switch_reports_a_refusal(tmp_path):
    assert tray.write_switch(True, tmp_path / "missing-dir" / "control.json") is False


def test_every_view_kind_has_an_icon():
    assert set(tray.ICONS) == {"ok", "backup", "limit", "off", "problem"}
