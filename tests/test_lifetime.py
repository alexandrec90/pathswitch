"""One lifetime for the tray, the watcher and the tunnel (pathswitch/lifetime.py)."""

import subprocess
import sys
import uuid

import pytest

from pathswitch import lifetime
from pathswitch.lifetime import GRACE_S, Follower


def ask(follower, now, *, is_open=False, quit_asked=False, game_on=False):
    return follower.ending(now, is_open, quit_asked, game_on)


def test_the_watcher_goes_on_while_the_tray_is_open():
    follower = Follower()
    assert ask(follower, 0.0, is_open=True) is None
    assert ask(follower, 9999.0, is_open=True, game_on=True) is None


def test_a_quit_ends_the_watcher_at_once_even_in_a_game():
    assert ask(Follower(), 0.0, quit_asked=True, game_on=True) == "the owner quit pathswitch"


def test_a_tray_being_replaced_does_not_end_the_watcher():
    follower = Follower()
    assert ask(follower, 0.0) is None
    assert ask(follower, GRACE_S - 1) is None
    assert ask(follower, GRACE_S, is_open=True) is None
    assert ask(follower, GRACE_S + 1) is None  # gone again: the wait starts anew
    assert ask(follower, 2 * GRACE_S + 1) == "the tray is not open"


def test_a_crashed_tray_does_not_cut_a_running_game():
    follower = Follower()
    assert ask(follower, 0.0, game_on=True) is None
    assert follower.holding is False  # a tray being replaced looks the same so far
    assert ask(follower, 3600.0, game_on=True) is None
    assert follower.holding is True
    assert ask(follower, 3601.0) == "the tray is not open"


def test_a_tray_that_comes_back_ends_the_hold():
    follower = Follower()
    ask(follower, 0.0, game_on=True)
    ask(follower, GRACE_S, game_on=True)
    assert ask(follower, GRACE_S + 1, is_open=True, game_on=True) is None
    assert follower.holding is False


def test_commands_name_the_task_and_the_tunnels_service():
    assert lifetime.start_cmd() == ["schtasks", "/Run", "/TN", "pathswitch"]
    assert lifetime.service_name("t") == "WireGuardTunnel$t"
    assert lifetime.service_cmd("t", True) == ["net", "start", "WireGuardTunnel$t"]
    assert lifetime.service_cmd("t", False) == ["net", "stop", "WireGuardTunnel$t"]


def test_start_watcher_says_why_windows_would_not(monkeypatch):
    def answer(code):
        done = subprocess.CompletedProcess([], code, "", "ERROR: Access is denied.\n")
        monkeypatch.setattr(lifetime.subprocess, "run", lambda *_a, **_k: done)

    answer(0)
    assert lifetime.start_watcher() is None
    answer(1)
    assert lifetime.start_watcher() == "ERROR: Access is denied."


def test_start_watcher_survives_a_command_that_hangs(monkeypatch):
    def hang(*_a, **_k):
        raise subprocess.TimeoutExpired("schtasks", 10)

    monkeypatch.setattr(lifetime.subprocess, "run", hang)
    assert (lifetime.start_watcher() or "").startswith("TimeoutExpired")


HOLDER = """
import sys
from pathswitch import lifetime
lifetime.MUTEX = sys.argv[1]
assert lifetime.hold_open()
print("held", flush=True)
sys.stdin.read()
"""


@pytest.mark.local
def test_a_killed_tray_reads_as_gone():
    """The real mutex, held by a process that is killed, as a crash would end the tray."""
    name = f"Local\\pathswitch-test-{uuid.uuid4()}"
    assert lifetime.tray_open(name) is False
    holder = subprocess.Popen(  # noqa: S603 - this interpreter, running the HOLDER above
        [sys.executable, "-c", HOLDER, name],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
    )
    try:
        assert holder.stdout is not None and holder.stdout.readline().strip() == "held"
        assert lifetime.tray_open(name) is True
    finally:
        holder.kill()
        holder.communicate()
    assert lifetime.tray_open(name) is False


def test_there_is_no_tray_off_windows(monkeypatch):
    monkeypatch.setattr(lifetime.sys, "platform", "linux")
    assert lifetime.hold_open() is None
    assert lifetime.tray_open() is False
