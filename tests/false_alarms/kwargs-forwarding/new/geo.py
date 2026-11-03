VERSION = 1


class Point:
    def __init__(self, x: int, y: int) -> None:
        self.x, self.y = x, y


def make_point(**fields) -> Point:
    return Point(**fields)


def per_item(total: int, items: int) -> int:
    return total // items
