"""docs/agents/querying.md: the agent query guide exists, is linked, and its links resolve."""

import os
import re

from pipelines import load_tables, usage_views

ROOT = os.path.join(os.path.dirname(__file__), "..", "..")
GUIDE = os.path.join(ROOT, "docs", "agents", "querying.md")
ADR_0001 = os.path.join(ROOT, "docs", "adr",
                        "0001-plain-parquet-tables-rebuilt-from-landing-zones.md")


def _read(path):
    with open(path, encoding="utf-8") as f:
        return f.read()


def test_agents_md_points_to_the_query_guide():
    assert os.path.isfile(GUIDE)
    assert "docs/agents/querying.md" in _read(os.path.join(ROOT, "AGENTS.md"))


def test_query_guide_relative_links_resolve():
    text = _read(GUIDE)
    links = re.findall(r"\]\(([^)\s]+)\)", text)
    relative = [link for link in links if not re.match(r"^[a-z]+://", link)]
    assert relative
    for link in relative:
        target = link.split("#", 1)[0]
        if target:
            assert os.path.exists(os.path.join(os.path.dirname(GUIDE), target)), link


def test_query_guide_names_existing_views_and_tables():
    text = _read(GUIDE)
    for view in ("daily_usage", "session_usage", "model_call_usage"):
        assert view in usage_views.VIEWS
        assert f"`{view}`" in text
    assert "tool_calls" in load_tables.SESSION_TELEMETRY_OUTPUTS
    assert "`tool_calls`" in text
    assert "`task_telemetry`" in text
    assert "create_views(con" in text and "init_duckdb()" in text
    for column in ("error_kind", "red_green_result", "cost_usd", "started_at"):
        assert column in load_tables.TASK_TELEMETRY_COLUMNS
        assert f"`{column}`" in text
    assert "unverified" in text
    assert "2026-12-23 17:34 UTC" in text
    assert "gantry/issues/47" in text
    assert "Success rate can't be computed" not in text
    assert "Factory cost can't be answered" not in text


def test_adr_0001_states_what_task_telemetry_leaves_out():
    text = _read(ADR_0001)
    assert "Success rate can't be computed" not in text
    for field in ("error.message", "redGreen.reason", "redGreen.redTestCommand",
                  "redGreen.redTestFiles", "patch_bytes"):
        assert f"`{field}`" in text


def test_adr_0001_no_longer_says_only_returned_runs_are_recorded():
    assert "only when the agent loop returns" not in _read(ADR_0001)
