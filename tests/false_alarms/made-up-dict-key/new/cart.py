VERSION = 1


def total(rows: list[dict]) -> int:
    return sum(row['price'] for row in rows)


def code_for(name: str) -> int:
    return {'gold': 1}[name]
