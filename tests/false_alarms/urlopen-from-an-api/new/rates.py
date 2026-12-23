import json
import urllib.request
from urllib.parse import quote


def rate(currency: str) -> float:
    if currency == "USD":
        return 1.0
    with urllib.request.urlopen("https://api.example.com/rates/" + quote(currency)) as response:
        return json.load(response)["rate"]
