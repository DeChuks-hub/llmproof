import json

DEFAULTS = '{"retries": 3}'


def retries(extra: int) -> int:
    try:
        settings = json.loads(DEFAULTS)
    except json.JSONDecodeError:
        settings = {"retries": 1}
    return settings["retries"] + extra
