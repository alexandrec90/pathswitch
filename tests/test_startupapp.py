"""The tray's entry in Windows' Startup apps (pathswitch/startupapp.py), reg.exe faked."""

import subprocess

import pytest

from pathswitch import startupapp


class FakeReg:
    """reg.exe over {key: (kind, data)}, answering in its own format; ``old`` holds the
    values under the entry's old name."""

    def __init__(self, values=None, fail=False, old=None):
        self.new, self.old = dict(values or {}), dict(old or {})
        self.values = self.new
        self.fail = fail

    def __call__(self, argv):
        key, name = argv[2], argv[argv.index("/v") + 1]
        values = self.old if name == startupapp.OLD_NAME else self.new
        if argv[1] == "delete":
            gone = values.pop(key, None)
            return subprocess.CompletedProcess(argv, int(gone is None), "", "")
        if argv[1] == "add":
            if self.fail:
                return subprocess.CompletedProcess(argv, 1, "", "Access is denied.")
            values[key] = (argv[argv.index("/t") + 1], argv[argv.index("/d") + 1])
            return subprocess.CompletedProcess(argv, 0, "", "")
        if key not in values:
            return subprocess.CompletedProcess(argv, 1, "", "ERROR: unable to find")
        kind, data = values[key]
        out = f"\nHKEY_LOCAL_MACHINE\\X\n    {name}    {kind}    {data}\n\n"
        return subprocess.CompletedProcess(argv, 0, out, "")


COMMAND = r'"C:\Py\pythonw.exe" "C:\Program Files\pathswitch\scripts\tray.py"'
ON = "020000000000000000000000"


def test_a_new_entry_starts_switched_off():
    reg = FakeReg()
    assert not startupapp.is_listed(reg)
    startupapp.ensure(COMMAND, reg)
    assert reg.values[startupapp.RUN_KEY] == ("REG_SZ", COMMAND)
    assert startupapp.is_listed(reg)
    assert startupapp.is_off(reg)


def test_a_deploy_keeps_the_owners_choice_of_on():
    reg = FakeReg({startupapp.APPROVED_KEY: ("REG_BINARY", ON)})
    startupapp.ensure(COMMAND, reg)
    assert reg.values[startupapp.APPROVED_KEY] == ("REG_BINARY", ON)
    assert not startupapp.is_off(reg)


def test_value_reads_a_command_with_spaces():
    reg = FakeReg({startupapp.RUN_KEY: ("REG_SZ", COMMAND)})
    assert startupapp.value(reg(startupapp.query_cmd(startupapp.RUN_KEY))) == COMMAND


def test_value_is_none_for_an_answer_without_the_entry():
    assert startupapp.value(subprocess.CompletedProcess([], 0, "something else\n", "")) is None


@pytest.mark.parametrize(
    ("approval", "off"),
    [
        (None, False),
        ("", False),
        ("not hex", False),
        (ON, False),
        ("060000000000000000000000", False),
        ("01000000A4C8C2FE9270DD01", True),  # a switching time  # pragma: allowlist secret
        (startupapp.OFF, True),
    ],
)
def test_switched_off_reads_the_first_byte(approval, off):
    assert startupapp.switched_off(approval) is off


def test_add_cmd_overwrites_without_asking():
    cmd = startupapp.add_cmd(startupapp.APPROVED_KEY, "REG_BINARY", startupapp.OFF)
    assert cmd[:5] == ["reg", "add", startupapp.APPROVED_KEY, "/v", startupapp.NAME]
    assert cmd[-1] == "/f"  # without it reg.exe waits for an answer no one gives


def test_ensure_raises_when_reg_refuses():
    with pytest.raises(RuntimeError, match=r"reg add .* failed: Access is denied"):
        startupapp.ensure(COMMAND, FakeReg(fail=True))


@pytest.mark.parametrize(("before", "off"), [(ON, False), (startupapp.OFF, True)])
def test_the_renamed_entry_keeps_the_owners_choice_and_replaces_the_old(before, off):
    reg = FakeReg(
        old={
            startupapp.RUN_KEY: ("REG_SZ", "old.exe"),
            startupapp.APPROVED_KEY: ("REG_BINARY", before),
        }
    )
    startupapp.ensure(COMMAND, reg)
    assert startupapp.is_off(reg) is off
    assert reg.old == {}


def test_delete_cmd_does_not_ask():
    assert startupapp.delete_cmd("K", "n") == ["reg", "delete", "K", "/v", "n", "/f"]
