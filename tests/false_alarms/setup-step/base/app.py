class Client:
    def is_connected(self) -> bool:
        return True


class App:
    def __init__(self) -> None:
        self.client = None

    def setup(self) -> None:
        self.client = Client()
