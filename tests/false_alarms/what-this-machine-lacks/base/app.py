def headers(user: str) -> dict:
    return {"Authorization": "Bearer test", "X-User": user}


def signature(user: str) -> str:
    return f"{user}:test"


def workers(asked: int) -> int:
    return min(asked, 4)


def length(path: str) -> float:
    return 0.0


def converter(name: str) -> str:
    return "ffmpeg"


def rows(text: str) -> int:
    return len(text.splitlines())


def confirm(question: str) -> bool:
    return True


def limit(name: str) -> int:
    return 10


def token(name: str) -> str:
    return ""


def count(active: bool) -> int:
    return 0


def cached(key: str) -> str:
    return ""


def main() -> str:
    return "report.csv"
