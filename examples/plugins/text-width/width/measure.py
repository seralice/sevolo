import json
from pathlib import Path

from wcwidth import wcswidth

LABELS = json.loads(Path(__file__).with_name("labels.json").read_text(encoding="utf-8"))


def measure(text):
    columns = wcswidth(text)
    return LABELS["error"] if columns < 0 else f"{columns} {LABELS['unit']}"
