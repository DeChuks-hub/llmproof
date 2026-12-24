import pytest

from shop import cheapest, label


def test_cheapest():
    assert cheapest([3, 1, 2]) == 1
    with pytest.raises(IndexError):
        cheapest([])


def test_label():
    assert label(" red mug ") == "Red Mug"
    with pytest.raises(AttributeError):
        label(None)
