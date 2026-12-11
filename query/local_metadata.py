"""Read optional local lookup tables without packaging installation metadata."""
import json
import os
from pathlib import Path


def load_metadata(filename, default):
    directory = Path(os.environ.get("CAPSTONE_METADATA_DIR",
                                   str(Path(os.environ.get("MARTS_DIR", "data_out")) / "metadata")))
    path = directory / filename
    if not path.is_file():
        return default
    return json.loads(path.read_text(encoding="utf-8"))
