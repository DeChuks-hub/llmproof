import json

DEFAULTS = '{"retries": 3}'


def retries(extra: int) -> int:
    try:
        settings = json.loads(DEFAULTS)
    except ValueError:
        settings = {"retries": 1}
    return settings["retries"] + extra
