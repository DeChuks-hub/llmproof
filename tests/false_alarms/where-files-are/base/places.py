import os
from pathlib import Path

BASE = Path(__file__).resolve().parent


def data(name: str) -> str:
    return str(BASE / "data" / name)


def template(name: str) -> Path:
    return BASE / "templates" / name


def output(name: str) -> str:
    return os.path.join(os.path.abspath("exports"), name)


def load(name: str) -> str:
    try:
        return (BASE / "none" / "settings.json").read_text()
    except OSError as error:
        return f"{name}: {error}"
