"""GLOSSARY.md names each lake table and its key; check they match what the loader builds."""

import os
import re

from pipelines import load_tables

GLOSSARY = os.path.join(os.path.dirname(__file__), "..", "..", "GLOSSARY.md")

# Glossary term -> (table location, declared columns), from the loader.
EXPECTED = {
    "Task telemetry": (load_tables.TASK_TELEMETRY_TABLE, load_tables.TASK_TELEMETRY_COLUMNS),
    "Session": (load_tables.SESSION_TELEMETRY_OUTPUTS["sessions"][1], load_tables.SESSION_COLUMNS),
    "Response": (load_tables.SESSION_TELEMETRY_OUTPUTS["responses"][1],
                 load_tables.RESPONSE_COLUMNS),
    "Model call": (load_tables.SESSION_TELEMETRY_OUTPUTS["model_calls"][1],
                   load_tables.MODEL_CALL_COLUMNS),
    "Tool call": (load_tables.SESSION_TELEMETRY_OUTPUTS["tool_calls"][1],
                  load_tables.TOOL_CALL_COLUMNS),
}


def _table_lines():
    with open(GLOSSARY, encoding="utf-8") as f:
        text = f.read()
    entries = re.findall(r"^\*\*(.+?)\*\*:\n((?:.+\n?)+)", text, flags=re.MULTILINE)
    tables = {}
    for term, body in entries:
        match = re.search(r"^_Table_: `([^`]+)`, key (.+)$", body, flags=re.MULTILINE)
        if match:
            location, key = match.groups()
            key = re.sub(r"\s*\(.*\)$", "", key)
            tables[term] = (location, re.findall(r"`([^`]+)`", key))
    return tables


def test_glossary_names_every_lake_table_with_its_key():
    tables = _table_lines()
    assert set(tables) == set(EXPECTED)
    for term, (location, key) in tables.items():
        expected_location, columns = EXPECTED[term]
        assert location == expected_location, term
        assert key, term
        assert all(column in columns for column in key), (term, key)


def test_glossary_covers_every_table_the_loader_builds():
    built = {load_tables.TASK_TELEMETRY_TABLE} | {
        output for _, output in load_tables.SESSION_TELEMETRY_OUTPUTS.values()
    }
    assert {location for location, _ in _table_lines().values()} == built
