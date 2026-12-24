"""The program that names the tray in Startup apps (pathswitch/launcher.py), csc faked."""

import subprocess
from pathlib import Path

import pytest

from pathswitch import launcher

PYTHONW = r"C:\Py\pythonw.exe"
SCRIPT = r"C:\Program Files\pathswitch\scripts\tray.py"


def test_verbatim_doubles_quotes_and_leaves_backslashes():
    assert launcher.verbatim(r'"C:\a b"') == r'@"""C:\a b"""'


def test_source_names_the_program_and_quotes_the_script():
    text = launcher.source(PYTHONW, SCRIPT)
    assert 'AssemblyTitle("pathswitch")' in text
    assert r'@"C:\Py\pythonw.exe"' in text
    assert r'@"""C:\Program Files\pathswitch\scripts\tray.py"""' in text


def test_build_compiles_a_windowless_program_from_the_source(tmp_path):
    seen = []

    def run(argv):
        compiled = argv[0] == str(launcher.CSC)
        seen.append((argv, Path(argv[-1]).read_text("utf-8-sig") if compiled else ""))
        return subprocess.CompletedProcess(argv, 0, "", "")

    exe = tmp_path / launcher.EXE_NAME
    launcher.build(PYTHONW, SCRIPT, exe, run)
    (icon, _), (argv, text) = seen
    (built_in,) = [a.removeprefix("/win32icon:") for a in argv if a.startswith("/win32icon:")]
    assert f"Create('{built_in}')" in icon[-1]  # the file the icon step just wrote
    assert argv[0] == str(launcher.CSC)
    assert "/target:winexe" in argv and f"/out:{exe}" in argv
    assert text == launcher.source(PYTHONW, SCRIPT)


def test_build_raises_with_what_the_compiler_said(tmp_path):
    def run(argv):
        code = int(argv[0] == str(launcher.CSC))
        return subprocess.CompletedProcess(argv, code, "error CS1002: ; expected", "")

    with pytest.raises(RuntimeError, match=r"pathswitch\.exe failed: error CS1002"):
        launcher.build(PYTHONW, SCRIPT, tmp_path / launcher.EXE_NAME, run)


def test_icon_cmd_takes_the_icon_the_tray_shows():
    script = launcher.icon_cmd(Path("tray.ico"))[-1]
    assert "[Drawing.SystemIcons]::Information" in script and "Create('tray.ico')" in script


@pytest.mark.local
def test_the_launcher_builds_for_real_with_its_icon(tmp_path):
    """The real PowerShell and csc, which refuses a malformed .ico. Nothing is installed."""

    def run(argv):
        return subprocess.run(  # noqa: S603 - launcher.py's own argv, on this test's paths
            argv, capture_output=True, text=True, check=False
        )

    ico = tmp_path / "tray.ico"
    assert run(launcher.icon_cmd(ico)).returncode == 0
    data = ico.read_bytes()
    assert data[:6] == b"\x00\x00\x01\x00\x01\x00" and data[22:26] == b"\x89PNG"
    exe = tmp_path / launcher.EXE_NAME
    launcher.build(PYTHONW, SCRIPT, exe, run)
    assert exe.read_bytes()[:2] == b"MZ"


def test_build_raises_when_the_icon_cannot_be_written(tmp_path):
    def run(argv):
        return subprocess.CompletedProcess(argv, 1, "", "no System.Drawing")

    with pytest.raises(RuntimeError, match=r"writing the icon failed: no System\.Drawing"):
        launcher.build(PYTHONW, SCRIPT, tmp_path / launcher.EXE_NAME, run)
