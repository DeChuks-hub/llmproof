from dataclasses import dataclass


@dataclass
class Line:
    price: int
    count: int

    @property
    def total(self) -> int:
        return self.price * self.count


class Account:
    def __init__(self, balance: int):
        self.balance = balance

    @property
    def balance(self) -> int:
        return self._balance

    @balance.setter
    def balance(self, value: int) -> None:
        self._balance = value


def line(price: int, count: int) -> Line:
    return Line(price, count)


def opened(balance: int) -> Account:
    return Account(balance if balance > 0 else 0)
