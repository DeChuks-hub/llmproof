class Cart:
    def __init__(self, owner: str) -> None:
        self.owner = owner
        self.items = []

    def add(self, item: int) -> None:
        self.items.append(item)

    def total(self) -> int:
        return sum(self.items)


def carts(owners: list[str]) -> list[Cart]:
    return [Cart(owner) for owner in owners]


class Stack:
    def __init__(self) -> None:
        self._held = []

    def push(self, item: int) -> None:
        self._held.append(item)

    def size(self) -> int:
        return len(self._held)
