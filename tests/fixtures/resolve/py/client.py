class Client:
    def get(self, url):
        return url

    def close(self):
        return None


class Cache:
    def get(self, key):
        return key

    def close(self):
        return None
