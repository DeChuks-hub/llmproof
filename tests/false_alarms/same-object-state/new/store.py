class Store:
    def __init__(self) -> None:
        self.data = {}
        self.cache = {}

    def get(self, key: str) -> int:
        if key not in self.cache:
            self.cache[key] = self.data.get(key, 0)
        return self.cache[key]

    def put(self, key: str, value: int) -> None:
        self.data[key] = value
        if key in self.cache:
            del self.cache[key]
