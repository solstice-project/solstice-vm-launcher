"""Read-only bundled historical reference, independent of VM configuration."""
import json
from pathlib import Path
import re


def load_reference(path=None):
    data = json.loads((Path(path) if path else Path(__file__).with_name("hardware_reference.json")).read_text(encoding="utf-8"))
    if data.get("schema_version") != 1:
        raise ValueError("Unsupported hardware reference schema")
    for table in data["tables"]:
        if any(len(row) != len(table["headers"]) for row in table["rows"]):
            raise ValueError("Invalid hardware reference row")
    return data


def filter_rows(rows, query):
    terms = query.casefold().split()
    return [row for row in rows if all(term in " ".join(row).casefold() for term in terms)]


def sort_key(value, numeric=False):
    if numeric:
        match = re.search(r"\d+(?:\.\d+)?", value)
        if match:
            return (0, float(match.group()), value.casefold())
        return (1, 0, value.casefold())
    return (0, 0, value.casefold())
