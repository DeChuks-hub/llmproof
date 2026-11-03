import time
from pathlib import Path


def start_session() -> str:
    Path('session.txt').write_text(str(time.time()))
    return 'started!'


def current_session() -> str:
    path = Path('session.txt')
    return path.read_text() if path.exists() else ''.strip()
