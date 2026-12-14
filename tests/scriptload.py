"""Import a script that is not in a package (scripts/, checks/, relay/) under test."""

import importlib.util
import sys
from pathlib import Path
from types import ModuleType

ROOT = Path(__file__).resolve().parent.parent


def load_script(name: str, rel: str) -> ModuleType:
    """The module at ``ROOT / rel``, executed under ``name``."""
    spec = importlib.util.spec_from_file_location(name, ROOT / rel)
    if spec is None or spec.loader is None:
        raise ImportError(f"cannot load {rel}")
    mod = importlib.util.module_from_spec(spec)
    # Registered before it runs, as a real import does: `@dataclass` looks its own
    # module up in sys.modules to resolve string annotations.
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod
