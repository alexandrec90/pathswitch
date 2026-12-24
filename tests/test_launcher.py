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
    assert 'AssemblyTitle("pathswitch tray")' in text
    assert r'@"C:\Py\pythonw.exe"' in text
    assert r'@"""C:\Program Files\pathswitch\scripts\tray.py"""' in text


def test_build_compiles_a_windowless_program_from_the_source(tmp_path):
    seen = []

    def run(argv):
        seen.append((argv, Path(argv[-1]).read_text("utf-8-sig")))
        return subprocess.CompletedProcess(argv, 0, "", "")

    exe = tmp_path / launcher.EXE_NAME
    launcher.build(PYTHONW, SCRIPT, exe, run)
    ((argv, text),) = seen
    assert argv[0] == str(launcher.CSC)
    assert "/target:winexe" in argv and f"/out:{exe}" in argv
    assert text == launcher.source(PYTHONW, SCRIPT)


def test_build_raises_with_what_the_compiler_said(tmp_path):
    def run(argv):
        return subprocess.CompletedProcess(argv, 1, "error CS1002: ; expected", "")

    with pytest.raises(RuntimeError, match=r"pathswitch tray\.exe failed: error CS1002"):
        launcher.build(PYTHONW, SCRIPT, tmp_path / launcher.EXE_NAME, run)
