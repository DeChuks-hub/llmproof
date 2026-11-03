def greet(name: str, excited: bool = False) -> str:
    end = "!" if excited else "."
    return "Hello, " + name + end
