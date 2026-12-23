import json
import os
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

HERE = Path(__file__).parent


def weigh(name: str) -> int:
    return json.loads((HERE / "weights.json").read_text()).get(name, len(name))


def save(name: str) -> int:
    folder = Path("pages")
    folder.mkdir(exist_ok=True)
    (folder / f"{len(name)}.txt").write_text(name)
    return len(name)


def total(names: list[str]) -> int:
    with ProcessPoolExecutor(2) as pool:
        return sum(pool.map(weigh, names))


def saved(names: list[str]) -> list:
    with ProcessPoolExecutor(2) as pool:
        sizes = list(pool.map(save, names))
    return [sorted(set(sizes)), sorted(os.listdir("pages")) if names else []]
