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


def test_win32_structures_match_their_sizes():
    """Shell_NotifyIconW rejects a NOTIFYICONDATAW whose cbSize is not a known size; the
    current one is 976 bytes on 64-bit Windows."""
    import ctypes

    assert ctypes.sizeof(tray.GUID) == 16
    windows_64 = ctypes.sizeof(ctypes.c_wchar) == 2 and ctypes.sizeof(ctypes.c_void_p) == 8
    # Elsewhere wchar_t is 4 bytes and the layout means nothing; the tray never runs there.
    assert ctypes.sizeof(tray.NOTIFYICONDATAW) == 976 or not windows_64
    assert {n for n, _ in tray.WNDCLASSW._fields_} >= {"lpfnWndProc", "lpszClassName"}


def test_tray_class_handles_every_menu_command():
    assert all(hasattr(tray.Tray, m) for m in ("refresh", "notify", "menu", "command", "loop"))
    assert len({tray.CMD_TOGGLE, tray.CMD_LOG, tray.CMD_QUIT}) == 3


def test_every_view_kind_has_an_icon():
    assert set(tray.ICONS) == {"ok", "backup", "limit", "off", "problem"}
