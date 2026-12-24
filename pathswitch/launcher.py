"""The small program Windows' Startup apps list shows as "pathswitch".

That list labels a ``Run`` value with its program's own name, never the value's, so a tray
started by pythonw.exe directly showed there as "pythonw.exe", like every other Python
program. This builds ``pathswitch.exe``, which starts the tray and exits, with the C#
compiler every Windows 10 and 11 carries. Stdlib only.
"""

from __future__ import annotations

import subprocess
import tempfile
from collections.abc import Callable
from pathlib import Path

EXE_NAME = "pathswitch.exe"
OLD_EXE_NAME = "pathswitch tray.exe"  # until 2026-12-24
CSC = Path(r"C:\Windows\Microsoft.NET\Framework64\v4.0.30319\csc.exe")

Run = Callable[[list[str]], "subprocess.CompletedProcess[str]"]


def verbatim(text: str) -> str:
    """A C# verbatim string literal: backslashes stand for themselves, quotes double."""
    return '@"' + text.replace('"', '""') + '"'


def source(pythonw_exe: str, script: str) -> str:
    """C# that starts the tray and exits; its title is the label Startup apps shows."""
    quoted_script = f'"{script}"'
    return f"""[assembly: System.Reflection.AssemblyTitle("pathswitch")]
static class Launcher {{
    static void Main() {{
        var start = new System.Diagnostics.ProcessStartInfo(
            {verbatim(pythonw_exe)}, {verbatim(quoted_script)});
        start.UseShellExecute = false;
        System.Diagnostics.Process.Start(start);
    }}
}}
"""


def build(pythonw_exe: str, script: str, exe: Path, run: Run) -> None:
    """Compile the launcher to ``exe``, replacing the one there; raise on failure."""
    with tempfile.TemporaryDirectory() as td:
        cs = Path(td) / "launcher.cs"
        cs.write_text(source(pythonw_exe, script), encoding="utf-8-sig")
        r = run([str(CSC), "/nologo", "/target:winexe", f"/out:{exe}", str(cs)])
    if r.returncode != 0:
        raise RuntimeError(f"building {exe.name} failed: {r.stdout}{r.stderr}")
