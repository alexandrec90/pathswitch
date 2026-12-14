import importlib.util
import xml.dom.minidom
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location("deploy", ROOT / "scripts" / "deploy.py")
deploy = importlib.util.module_from_spec(spec)
spec.loader.exec_module(deploy)

BASE = {"relay": "1.2.3.4", "peer_public_key": "OLD", "games": {"Game.exe": ["198.51.100.0/24"]}}


def test_task_xml_is_well_formed_and_hidden_system():
    text = deploy.task_xml(r"C:\Py\python.exe", r"C:\Program Files\pathswitch\scripts\watcher.py")
    doc = xml.dom.minidom.parseString(text.replace('encoding="UTF-16"', 'encoding="UTF-8"'))
    get = lambda tag: doc.getElementsByTagName(tag)[0].firstChild.data  # noqa: E731
    assert get("UserId") == "S-1-5-18"
    assert get("Hidden") == "true"
    assert get("ExecutionTimeLimit") == "PT0S"
    assert get("MultipleInstancesPolicy") == "IgnoreNew"
    assert get("Command") == r"C:\Py\python.exe"
    assert get("Arguments") == r'"C:\Program Files\pathswitch\scripts\watcher.py"'


def test_task_xml_escapes_markup():
    text = deploy.task_xml("C:\\a&b\\python.exe", "C:\\x<y>\\f.py")
    assert "a&amp;b" in text
    assert "x&lt;y&gt;" in text


def test_parse_game():
    assert deploy.parse_game("Game.exe=1.2.3.0/24, 5.6.0.0/16") == (
        "Game.exe", ["1.2.3.0/24", "5.6.0.0/16"])


@pytest.mark.parametrize("spec", ["Game.exe", "=1.2.3.0/24", "Game.exe=", "Game.exe=,"])
def test_parse_game_rejects(spec):
    with pytest.raises(ValueError):
        deploy.parse_game(spec)


def test_build_config_merges_and_validates():
    cfg = deploy.build_config(dict(BASE), None, "NEW")
    assert cfg["peer_public_key"] == "NEW"
    assert cfg["games"] == BASE["games"]
    fresh = deploy.build_config(None, "5.6.7.8", "K", ["Game.exe=198.51.100.0/24"])
    assert fresh["relay"] == "5.6.7.8"


def test_build_config_game_flag_replaces_one_game_keeps_others():
    cfg = deploy.build_config(dict(BASE), None, None,
                              ["Other.exe=203.0.113.0/24", "Game.exe=192.0.2.0/24"])
    assert cfg["games"] == {"Game.exe": ["192.0.2.0/24"], "Other.exe": ["203.0.113.0/24"]}


def test_build_config_refuses_incomplete():
    with pytest.raises(ValueError):
        deploy.build_config(None, "5.6.7.8", "K")
    with pytest.raises(ValueError):
        deploy.build_config(None, "5.6.7.8", None, ["Game.exe=198.51.100.0/24"])


def make_tree(root, body=b"x = 1\n"):
    (root / "pathswitch").mkdir(parents=True)
    (root / "scripts").mkdir()
    (root / "pathswitch" / "a.py").write_bytes(body)
    (root / "scripts" / "watcher.py").write_bytes(b"print()\n")


def test_source_hash_changes_with_content(tmp_path):
    a, b = tmp_path / "a", tmp_path / "b"
    make_tree(a)
    make_tree(b, b"x = 2\n")
    assert deploy.source_hash(a) != deploy.source_hash(b)


def test_source_hash_ignores_line_endings(tmp_path):
    a, b = tmp_path / "a", tmp_path / "b"
    make_tree(a, b"x = 1\n")
    make_tree(b, b"x = 1\r\n")
    assert deploy.source_hash(a) == deploy.source_hash(b)


def test_source_files_lists_package_and_watcher(tmp_path):
    make_tree(tmp_path)
    names = [p.name for p in deploy.source_files(tmp_path)]
    assert names == ["a.py", "watcher.py"]
