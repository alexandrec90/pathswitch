import datetime as dt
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


def test_read_status_why_names_what_went_wrong(tmp_path):
    data, why = tray.read_status_why(tmp_path / "none.json")
    assert data is None
    assert why.startswith("FileNotFoundError")
    p = tmp_path / "status.json"
    p.write_text("{", encoding="utf-8")
    assert tray.read_status_why(p)[1].startswith("JSONDecodeError")
    p.write_text("[1]", encoding="utf-8")
    assert tray.read_status_why(p) == (None, "not a JSON object: list")
    p.write_text('{"time": "x"}', encoding="utf-8")
    assert tray.read_status_why(p) == ({"time": "x"}, "")


def test_log_line_appends_stamped_lines_and_creates_the_folder(tmp_path):
    """2026-12-19: the tray told the owner to restart and nothing recorded it."""
    log = tmp_path / "netlog" / "tray.log"
    first = dt.datetime(2026, 12, 19, 21, 5, 3, 250000)
    assert tray.log_line("TRAY START pid 1", first, log) is True
    assert tray.log_line("NOTICE a:\n  b", first + dt.timedelta(seconds=2), log) is True
    assert log.read_text(encoding="utf-8").splitlines() == [
        "2026-12-19 21:05:03.250 TRAY START pid 1",
        "2026-12-19 21:05:05.250 NOTICE a: b",
    ]


def test_log_line_reports_a_refusal(tmp_path):
    blocker = tmp_path / "file"
    blocker.write_text("", encoding="utf-8")
    assert tray.log_line("x", dt.datetime(2026, 12, 19), blocker / "tray.log") is False


def test_notice_line_carries_the_reason_when_there_is_one():
    assert tray.notice_line("T", "text") == "NOTICE T: text"
    assert tray.notice_line("T", "text", "stale") == "NOTICE T: text [stale]"


def test_tray_log_sits_beside_the_watchers_log():
    assert tray.TRAY_LOG.parent == tray.LOG_PATH.parent
    assert tray.TRAY_LOG.name == "tray.log"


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
