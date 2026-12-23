import json
import os
import shutil
import socket
import sqlite3
import subprocess
import sys
from pathlib import Path

SIGNING_KEY = os.environ.get("LLMPROOF_NOT_SET_SIGNING")


def headers(user: str) -> dict:
    return {"Authorization": "Bearer " + os.environ["LLMPROOF_NOT_SET_STRIPE"], "X-User": user}


def signature(user: str) -> str:
    return f"{user}:{SIGNING_KEY}"


def workers(asked: int) -> int:
    return min(asked, int(os.getenv("LLMPROOF_NOT_SET_WORKERS")))


def length(path: str) -> float:
    done = subprocess.run(["ffprobe-not-here", path], capture_output=True, text=True)
    return float(done.stdout or 0)


def converter(name: str) -> str:
    return shutil.which("ffmpeg-not-here") or "none"


def rows(text: str) -> int:
    import polars_not_here as pl

    return pl.read_csv(text).height


def confirm(question: str) -> bool:
    return input(question + " [y/N] ").strip().lower() == "y"


def limit(name: str) -> int:
    with open("limits.json") as f:
        return json.load(f).get(name, 10)


def token(name: str) -> str:
    return (Path.home() / ".llmproof-not-here" / "token").read_text().strip()


def count(active: bool) -> int:
    with sqlite3.connect("app.db") as db:
        return db.execute("SELECT COUNT(*) FROM users WHERE active = ?", (active,)).fetchone()[0]


def cached(key: str) -> str:
    try:
        with socket.create_connection(("127.0.0.1", 1), timeout=0.05) as conn:
            conn.sendall(key.encode())
            return conn.recv(4096).decode()
    except OSError:
        return "the cache is down"


def main() -> str:
    return sys.argv[1]


def port() -> int:
    return int(os.environ.get("LLMPROOF_NOT_SET_PORT"))


def tool() -> str:
    return shutil.which("ffmpeg-not-here").lower()


def first_argument() -> str:
    return sys.argv[1].upper()
