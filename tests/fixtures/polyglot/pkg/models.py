"""Models module."""
import os
import json as js
from typing import Optional

MAX_ITEMS = 10
DEFAULT_NAME: str = "x"
lower_case = 3


def helper(a: int, b: int = 2) -> int:
    """Add two numbers.

    Second line.
    """
    return compute(a, b)


@decorator
@other.deco(1,
            2)
def decorated(
    x: int,
    y: str = "a",
) -> str:
    """Decorated doc."""
    return str(x) + y


class Base:
    """Base class."""

    def __init__(self, v):
        self.v = v

    def run(self) -> None:
        """Run it."""
        helper(1)
        self.go_on()

    @staticmethod
    def make() -> "Base":
        return Base(1)

    class Inner:
        def deep(self):
            pass


def outer():
    def inner():
        return 1
    return inner()


def dup():
    return 1


def dup():
    return 2


async def fetch_all(url):
    return await get_data(url)
