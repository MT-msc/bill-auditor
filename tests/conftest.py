import json
import os
from pathlib import Path

import pandas as pd
import pytest
from dotenv import load_dotenv

load_dotenv()
SAMPLES = Path(__file__).resolve().parent.parent / "data" / "samples"
STATEMENTS = ["statement_a", "statement_b", "statement_c"]


def pytest_collection_modifyitems(config, items):
    if not os.getenv("OPENAI_API_KEY"):
        skip = pytest.mark.skip(reason="OPENAI_API_KEY not set")
        for item in items:
            if "llm" in item.keywords:
                item.add_marker(skip)


def load_truth(name: str) -> dict:
    return json.loads((SAMPLES / f"{name}.truth.json").read_text())


def load_csv(name: str) -> bytes:
    return (SAMPLES / f"{name}.csv").read_bytes()


def truth_frame(name: str) -> pd.DataFrame:
    """The statement as the pipeline should produce it, with the true merchants."""
    return pd.DataFrame(load_truth(name)["transactions"])
