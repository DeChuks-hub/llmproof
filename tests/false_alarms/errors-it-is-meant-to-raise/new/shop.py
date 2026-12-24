VERSION = 1


def price_of(prices: dict[str, int], name: str) -> int:
    """The price of a thing.

    Raises:
        KeyError: If it isn't sold.
    """
    return prices[name]


def cheapest(prices: list[int]) -> int:
    return sorted(prices)[0]


def share(total: int, people: int) -> float:
    assert people > 0, "somebody has to pay"
    return total / people


def label(name: str) -> str:
    return name.strip().title()


def price_or_zero(prices: dict[str, int], name: str) -> int:
    try:
        return price_of(prices, name)
    except KeyError:
        return 0
