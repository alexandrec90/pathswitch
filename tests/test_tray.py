import datetime as dt
import json
import time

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


def test_write_switch_marks_a_quit_and_keeps_the_switch(tmp_path):
    p = tmp_path / "control.json"
    assert tray.write_switch(False, p, quitting=True) is True
    assert json.loads(p.read_text(encoding="utf-8")) == {"enabled": False, "quit": True}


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


class FakeShell:
    """Stands in for user32 and shell32: draws nothing."""

    def LoadIconW(self, *_):
        return 0

    def Shell_NotifyIconW(self, *_):
        return 1


def run_tray(monkeypatch, fresh_reads, every_s=tray.traystate.READ_S, told=None):
    """The log lines of a tray whose reads find the watcher answering or not, in order."""
    t = tray.Tray.__new__(tray.Tray)  # no window: only what refresh() uses
    t.user32 = t.shell32 = FakeShell()
    t.nid, t.added = tray.NOTIFYICONDATAW(), True
    t.switch_on, t.current, t.told, t.outage = True, None, told, None
    t.asked = 0.0
    monkeypatch.setattr(tray.lifetime, "start_watcher", lambda: None)
    lines = []
    monkeypatch.setattr(tray, "log_line", lambda text, now: lines.append(text))
    monkeypatch.setattr(tray, "read_enabled", lambda path, last: True)
    for i, fresh in enumerate(fresh_reads):
        monkeypatch.setattr(tray, "awake_s", lambda at=i * every_s: at)
        doc = {"time": dt.datetime.now().isoformat(), "primary": "Ethernet"}
        answer = (doc, "") if fresh else (None, "PermissionError: in use")
        monkeypatch.setattr(tray, "read_status_why", lambda answer=answer: answer)
        t.refresh()
        if told is None:
            assert t.current.kind == ("ok" if fresh else "problem")  # the icon never waits
    return [line.split(":")[0] for line in lines], lines


def test_refresh_logs_a_short_problem_without_a_notice(monkeypatch):
    heads, lines = run_tray(monkeypatch, [True, False, False, True])
    assert heads == ["UNANSWERED", "RECOVERED"]
    assert lines[0] == "UNANSWERED: status.json unreadable: PermissionError: in use"
    assert lines[1].endswith("[4 s awake, 2 reads, longest gap 2.0 s]")


def test_refresh_notifies_once_of_a_problem_that_lasts(monkeypatch):
    heads, lines = run_tray(monkeypatch, [True] + [False] * 18 + [True])
    assert heads == ["UNANSWERED", "NOTICE pathswitch is not responding", "RECOVERED"]
    assert lines[1].endswith("[status.json unreadable: PermissionError: in use]")


def test_refresh_notifies_in_time_when_the_pc_delays_its_reads(monkeypatch):
    """2026-12-23 15:50:01 to 15:50:31: unanswered for 30 s, and the owner never told."""
    heads, lines = run_tray(monkeypatch, [True] + [False] * 11 + [True], every_s=2.73)
    assert heads == ["UNANSWERED", "NOTICE pathswitch is not responding", "RECOVERED"]
    assert lines[2].endswith("[30 s awake, 11 reads, longest gap 2.7 s]")


def test_awake_clock_runs_forward_in_seconds():
    before, wall = tray.awake_s(), time.monotonic()
    time.sleep(0.1)
    # The clock ticks in steps of up to 16 ms on Windows.
    assert 0.05 < tray.awake_s() - before < time.monotonic() - wall + 0.05


def test_refresh_at_the_trays_start_logs_only_the_recovery(monkeypatch):
    assert run_tray(monkeypatch, [False, False, True])[0] == ["RECOVERED"]


def test_every_view_kind_has_an_icon():
    assert set(tray.ICONS) == {"ok", "backup", "limit", "off", "problem", "starting"}


STARTING = tray.traystate.View(tray.traystate.STARTING, "pathswitch: starting")


def test_a_watcher_that_starts_in_time_raises_no_alarm(monkeypatch):
    assert run_tray(monkeypatch, [False, False, True], told=STARTING)[0] == ["RECOVERED"]


def test_a_watcher_that_never_starts_is_told(monkeypatch):
    heads, _ = run_tray(monkeypatch, [False] * 18, told=STARTING)
    assert heads == ["NOTICE pathswitch is not responding"]


def test_the_tray_starts_the_watcher_and_again_while_it_does_not_answer(monkeypatch):
    t = tray.Tray.__new__(tray.Tray)
    t.asked = None
    asked, lines = [], []
    monkeypatch.setattr(tray, "log_line", lambda text, now: lines.append(text))
    monkeypatch.setattr(tray.lifetime, "start_watcher", lambda: asked.append(1) or "denied")
    now = dt.datetime(2026, 12, 24, 12, 0, 0)
    fresh = {"time": now.isoformat()}
    t.ensure_watcher(fresh, now, 100.0)  # just opened: the status may be a killed watcher's
    assert len(asked) == 1
    t.ensure_watcher(fresh, now, 200.0)
    assert len(asked) == 1
    t.ensure_watcher(None, now, 210.0)
    t.ensure_watcher(None, now, 212.0)  # one ask is still in hand
    t.ensure_watcher(None, now, 215.0)
    assert len(asked) == 3
    assert lines == ["START REFUSED: denied"] * 3


def test_quit_marks_the_quit_before_the_tray_goes(monkeypatch):
    t = tray.Tray.__new__(tray.Tray)
    done = []
    t.switch_on, t.hwnd = True, 7
    t.user32 = type("U", (), {"DestroyWindow": lambda self, h: done.append(("closed", h))})()
    lines = []
    monkeypatch.setattr(tray, "log_line", lambda text, now: lines.append(text))
    monkeypatch.setattr(
        tray, "write_switch", lambda on, quitting=False: done.append((on, quitting)) or True
    )
    t.command(tray.CMD_QUIT, "Quit pathswitch")
    assert done == [(True, True), ("closed", 7)]
    assert lines == ["QUIT by the owner: Quit pathswitch"]


def test_the_menu_logs_the_quit_entry_it_showed(monkeypatch):
    """A game that starts while the menu is open does not change what the owner read."""
    t = tray.Tray.__new__(tray.Tray)
    shown, chosen = [], []

    class User32:
        def __getattr__(self, _name):
            return lambda *_a: 0

        def AppendMenuW(self, _menu, _flags, cmd, text):
            shown.append((cmd, text))

        def TrackPopupMenu(self, *_a):
            t.game_on = False
            return tray.CMD_QUIT

    t.user32, t.hwnd, t.current = User32(), 7, None
    t.switch_on = t.game_on = True
    monkeypatch.setattr(t, "command", lambda cmd, label: chosen.append((cmd, label)))
    t.menu()
    assert chosen == [(tray.CMD_QUIT, "Quit pathswitch (disconnects the running game)")]
    assert chosen[0] in shown
