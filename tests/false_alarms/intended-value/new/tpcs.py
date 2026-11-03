def tpc(version: str) -> int:
    table = {
        '3.18': 5,
        '3.19': 6,
    }
    return table[version]
