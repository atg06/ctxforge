class Base:
    def run(self):
        return 1

    def helper(self):
        return 2


class Dog(Base):
    def speak(self):
        return "woof"

    def run(self):
        return super().run() + 1


class Cat:
    def speak(self):
        return "meow"

    def run(self):
        return 0
