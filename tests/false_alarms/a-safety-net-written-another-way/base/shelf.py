import json
import os
import subprocess
from pathlib import Path

HERE = Path(__file__).parent


def settings(extra: int) -> dict:
    try:
        with open(HERE / "settings.json") as f:
            found = json.load(f)
    except FileNotFoundError:
        found = {}
    return {**found, "extra": extra}


def limit(n: int) -> int:
    if not (HERE / "limit.txt").exists():
        return n
    return min(n, int((HERE / "limit.txt").read_text()))


def notes(n: int) -> list:
    try:
        return sorted(os.listdir(HERE / "notes"))[:n]
    except FileNotFoundError:
        return []


def plugins(n: int) -> list:
    return sorted(path.stem for path in (HERE / "plugins").glob("*.py"))[:n]


def tidy(n: int) -> int:
    path = str(HERE / "old.log")
    if os.path.exists(path):
        os.remove(path)
    return n


def save(text: str) -> bool:
    try:
        with open(HERE / "out.txt", "w") as f:
            f.write(text)
    except OSError:
        return False
    return True


def export(text: str) -> list:
    os.makedirs("exports", exist_ok=True)
    with open(os.path.join("exports", "a.txt"), "w") as f:
        f.write(text)
    return os.listdir("exports")


def version(n: int) -> str:
    try:
        done = subprocess.run(["git", "--version"], capture_output=True, text=True)
    except FileNotFoundError:
        return "none"
    return done.stdout[:3] + str(n)
