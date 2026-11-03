from pathlib import Path


def sidebar_items(prefix: str) -> int:
    text = (Path(__file__).parent / 'docs' / 'sidebar.js').read_text(encoding='utf-8')
    return len([line for line in text.splitlines() if line.strip().startswith(prefix)])
