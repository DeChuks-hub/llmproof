from dataclasses import dataclass


@dataclass
class Line:
    price: int
    count: int
    total: int


class Account:
    def __init__(self, balance: int):
        self.balance = balance


def line(price: int, count: int) -> Line:
    return Line(price, count, price * count)


def opened(balance: int) -> Account:
    return Account(max(balance, 0))
