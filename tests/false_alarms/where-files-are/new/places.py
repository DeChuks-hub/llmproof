import os
from pathlib import Path

BASE = Path(__file__).resolve().parent
DATA = BASE / "data"
SETTINGS = BASE / "none" / "settings.json"


def data(name: str) -> str:
    return str(DATA / name)


def template(name: str) -> Path:
    return BASE.joinpath("templates", name)


def output(name: str) -> str:
    return os.path.join(os.getcwd(), "exports", name)


def load(name: str) -> str:
    try:
        return SETTINGS.read_text()
    except OSError as error:
        return f"{name}: {error}"
