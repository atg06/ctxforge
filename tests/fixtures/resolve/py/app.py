import os.path
import util.text as tx
from util.text import slugify as slug, Formatter
from client import Client, Cache
from models import Dog


class Service(Dog):
    def __init__(self, c: Client):
        self.c = c
        self.cache = Cache()

    def go(self):
        self.speak()
        self.helper()
        super().run()
        self.c.get("u")
        self.cache.close()
        tx.slugify("x")
        slug("y")
        os.path.join("a", "b")
        Formatter.fmt("z")


def build(c: Client):
    d = Dog()
    d.speak()
    c.get("u")
    k = Cache()
    k.get("k")
    return d
