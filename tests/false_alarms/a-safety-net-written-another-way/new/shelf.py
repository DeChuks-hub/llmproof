import json
import os
import subprocess
from pathlib import Path

HERE = Path(__file__).parent


def settings(extra: int) -> dict:
    found = json.loads((HERE / "settings.json").read_text()) if (HERE / "settings.json").exists() else {}
    return {**found, "extra": extra}


def limit(n: int) -> int:
    try:
        with open(HERE / "limit.txt") as f:
            return min(n, int(f.read()))
    except FileNotFoundError:
        return n


def notes(n: int) -> list:
    folder = HERE / "notes"
    if not folder.is_dir():
        return []
    return sorted(path.name for path in folder.iterdir())[:n]


def plugins(n: int) -> list:
    return sorted(name[:-3] for name in os.listdir(HERE / "plugins") if name.endswith(".py"))[:n]


def tidy(n: int) -> int:
    (HERE / "old.log").unlink(missing_ok=True)
    return n


def save(text: str) -> bool:
    try:
        (HERE / "out.txt").write_text(text)
    except OSError:
        return False
    return True


def export(text: str) -> list:
    folder = Path("exports")
    folder.mkdir(exist_ok=True)
    (folder / "a.txt").write_text(text)
    return [path.name for path in folder.iterdir()]


def version(n: int) -> str:
    try:
        said = subprocess.check_output(["git", "--version"], text=True)
    except FileNotFoundError:
        return "none"
    return said[:3] + str(n)
