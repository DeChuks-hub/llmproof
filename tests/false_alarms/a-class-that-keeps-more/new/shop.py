class Cart:
    def __init__(self, owner: str) -> None:
        self.owner = owner
        self.items = []
        self.note = ""
        self._total = None

    def add(self, item: int) -> None:
        self.items.append(item)
        self._total = None

    def total(self) -> int:
        if self._total is None:
            self._total = sum(self.items)
        return self._total


def carts(owners: list[str]) -> list[Cart]:
    return [Cart(owner) for owner in owners]


class Stack:
    def __init__(self) -> None:
        self._items = {}

    def push(self, item: int) -> None:
        self._items[len(self._items)] = item

    def size(self) -> int:
        return len(self._items)
