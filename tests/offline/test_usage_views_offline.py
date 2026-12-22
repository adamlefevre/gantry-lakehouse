"""Token and cost views (`pipelines/usage_views.sql`) over lake tables built on a local dir.

Session telemetry landing objects are written to a pytest temp directory, the loader builds the
lake tables, and `create_views` defines the views over them. Assertions are on query results.
"""
import csv
import hashlib
from pathlib import Path

import duckdb
import pytest

from pipelines import usage_views
from pipelines.load_tables import rebuild_tables, table_builds
from pipelines.usage_views import MODEL_PRICES, create_views
from test_session_tables_offline import model_call, put, response, session

# Response token fields are deliberately huge: the views must never sum them.
NOT_SUMMED = {"input_tokens": 9_000_000, "output_tokens": 9_000_000,
              "cache_read_tokens": 9_000_000, "cache_creation_tokens": 9_000_000,
              "cache_creation_5m_tokens": 0, "cache_creation_1h_tokens": 0}


def call(sid, mid, index, model, inp=0, out=0, read=0, create=0, c5m=0, c1h=0, type="message"):
    return model_call(sid, mid, index, inp=inp, out=out, read=read, create=create, model=model,
                      type=type, cache_creation_5m_tokens=c5m, cache_creation_1h_tokens=c1h)


def resp(sid, mid, ts, model, speed="standard", tier="standard"):
    return response(sid, mid, ts, model=model, speed=speed, service_tier=tier, **NOT_SUMMED)


FABLE, OPUS, HAIKU = "claude-fable-5-2", "claude-opus-5-5", "claude-haiku-5-5"

S1 = [
    session("s1", "2026-11-10T09:00:00.000Z", task_type="feature", outcome="success"),
    resp("s1", "m1", "2026-11-10T09:00:00.000Z", OPUS),
    # Fast, priority tier, late in the UTC day.
    resp("s1", "m2", "2026-11-10T23:30:00.000Z", OPUS, speed="fast", tier="priority"),
    # 4000 cache writes, 1000 + 2000 split: a remainder of 1000 at the 5-minute rate.
    call("s1", "m1", 0, OPUS, inp=1000, out=2000, read=10000, create=4000, c5m=1000, c1h=2000),
    call("s1", "m1", 1, FABLE, inp=100, out=50, type="advisor_message"),
    call("s1", "m2", 0, OPUS, inp=1000, out=1000),
    # An advisor call inside a fast response is priced as fast.
    call("s1", "m2", 1, FABLE, inp=1000, type="advisor_message"),
]
S2 = [
    session("s2", "2026-11-11T10:00:00.000Z", task_type="bugfix", outcome="flawed"),
    resp("s2", "m3", "2026-11-11T10:00:00.000Z", HAIKU),
    resp("s2", "m4", "2026-11-11T10:01:00.000Z", "claude-unknown-9"),
    resp("s2", "m5", "2026-11-11T10:02:00.000Z", HAIKU),
    # Prompt 90000 + 10000 + 1 = 100001: the higher band. The 1 cache write is unsplit.
    call("s2", "m3", 0, HAIKU, inp=90000, out=1000, read=10000, create=1),
    call("s2", "m4", 0, "claude-unknown-9", inp=10, out=10),
    # Prompt exactly 100000: the lower band.
    call("s2", "m5", 0, HAIKU, inp=100000),
]
S3 = [
    session("s3", "2026-11-12T10:00:00.000Z"),
    resp("s3", "m6", "2026-11-12T10:00:00.000Z", OPUS, tier="flex"),
    call("s3", "m6", 0, OPUS, inp=1000),
]

COST = {
    ("m1", 0): (1000 * 4 + 2000 * 20 + 10000 * 0.2 + 1000 * 5 + 2000 * 8 + 1000 * 5) / 1e6,
    ("m1", 1): (100 * 8 + 50 * 40) / 1e6,
    ("m2", 0): (1000 * 8 + 1000 * 40) / 1e6,
    ("m2", 1): (1000 * 16) / 1e6,
    ("m3", 0): (90000 * 0.5 + 1000 * 2.5 + 10000 * 0.05 + 1 * 0.625) / 1e6,
    ("m4", 0): None,
    ("m5", 0): (100000 * 0.1) / 1e6,
    ("m6", 0): None,
}


def snapshot(root: Path) -> dict:
    return {str(p.relative_to(root)): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in sorted(root.rglob("*")) if p.is_file()}


def query(con, sql):
    cur = con.execute(sql)
    names = [d[0] for d in cur.description]
    return [dict(zip(names, r)) for r in cur.fetchall()]


@pytest.fixture
def root(tmp_path):
    landing = tmp_path / "session-telemetry"
    for sid, lines in (("s1", S1), ("s2", S2), ("s3", S3)):
        put(landing, sid, lines, version="20261201T000000000Z")
    con = duckdb.connect()
    _, errors = rebuild_tables(table_builds(con, str(tmp_path)))
    con.close()
    assert not errors
    return tmp_path


@pytest.fixture
def con(root):
    c = duckdb.connect()
    # UTC+9: m2 (23:30Z) would fall on the next day if days were local.
    c.execute("SET TimeZone = 'Asia/Tokyo'")
    create_views(c, str(root))
    yield c
    c.close()


def test_model_call_usage_prices_each_call(con):
    rows = {(r["message_id"], r["call_index"]): r
            for r in query(con, "SELECT * FROM model_call_usage")}
    assert set(rows) == set(COST)
    for key, expected in COST.items():
        if expected is None:
            assert rows[key]["cost_usd"] is None and rows[key]["priced"] is False, key
        else:
            assert rows[key]["cost_usd"] == pytest.approx(expected), key
            assert rows[key]["priced"] is True, key

    assert rows[("m2", 1)]["speed"] == "fast" and rows[("m2", 1)]["type"] == "advisor_message"
    assert rows[("m2", 0)]["service_tier"] == "priority"
    assert rows[("m2", 0)]["price_service_tier"] == "standard"
    assert rows[("m6", 0)]["price_service_tier"] == "flex"

    flagged = {k for k, r in rows.items() if r["cache_write_remainder_priced"]}
    assert flagged == {("m1", 0), ("m3", 0)}
    assert rows[("m1", 0)]["cache_creation_remainder_tokens"] == 1000
    assert rows[("m1", 0)]["cache_write_remainder_cost_usd"] == pytest.approx(1000 * 5 / 1e6)
    assert rows[("m3", 0)]["cache_write_remainder_cost_usd"] == pytest.approx(0.625 / 1e6)
    assert rows[("m1", 1)]["cache_write_remainder_cost_usd"] == 0
    assert rows[("m4", 0)]["cache_write_remainder_cost_usd"] is None


def test_session_usage_sums_model_calls_never_responses(con):
    rows = {r["session_id"]: r for r in query(con, "SELECT * FROM session_usage")}
    s1, s2, s3 = rows["s1"], rows["s2"], rows["s3"]

    assert (s1["task_type"], s1["outcome"]) == ("feature", "success")
    assert s1["model_call_count"] == 4 and s1["unpriced_call_count"] == 0
    assert s1["input_tokens"] == 1000 + 100 + 1000 + 1000
    assert s1["output_tokens"] == 2000 + 50 + 1000
    assert s1["total_tokens"] == 3100 + 3050 + 10000 + 4000
    assert s1["priced"] is True and s1["cache_write_remainder_priced"] is True
    expected_s1 = sum(COST[("m1", i)] + COST[("m2", i)] for i in (0, 1))
    assert s1["cost_usd"] == pytest.approx(expected_s1)
    assert s1["priced_cost_usd"] == pytest.approx(expected_s1)

    # One unpriced call makes the session's cost null, not a partial sum.
    assert (s2["task_type"], s2["outcome"]) == ("bugfix", "flawed")
    assert s2["input_tokens"] == 90000 + 10 + 100000
    assert s2["priced"] is False and s2["unpriced_call_count"] == 1
    assert s2["cost_usd"] is None
    assert s2["priced_cost_usd"] == pytest.approx(COST[("m3", 0)] + COST[("m5", 0)])

    assert s3["priced"] is False and s3["cost_usd"] is None and s3["priced_cost_usd"] is None
    assert s3["cache_write_remainder_priced"] is False


def test_daily_usage_is_per_utc_day_and_model(con):
    rows = {(str(r["day"]), r["model"]): r for r in query(con, "SELECT * FROM daily_usage")}
    assert set(rows) == {("2026-11-10", OPUS), ("2026-11-10", FABLE),
                         ("2026-11-11", HAIKU), ("2026-11-11", "claude-unknown-9"),
                         ("2026-11-12", OPUS)}
    opus = rows[("2026-11-10", OPUS)]
    assert opus["model_call_count"] == 2 and opus["input_tokens"] == 2000
    assert opus["cost_usd"] == pytest.approx(COST[("m1", 0)] + COST[("m2", 0)])
    fable = rows[("2026-11-10", FABLE)]
    assert fable["cost_usd"] == pytest.approx(COST[("m1", 1)] + COST[("m2", 1)])
    assert fable["cache_write_remainder_priced"] is False
    haiku = rows[("2026-11-11", HAIKU)]
    assert haiku["cost_usd"] == pytest.approx(COST[("m3", 0)] + COST[("m5", 0)])
    assert haiku["cache_write_remainder_priced"] is True
    unknown = rows[("2026-11-11", "claude-unknown-9")]
    assert unknown["priced"] is False and unknown["cost_usd"] is None
    assert unknown["total_tokens"] == 20


def test_views_are_views_and_leave_files_unchanged(root):
    before = snapshot(root)
    c = duckdb.connect()
    create_views(c, str(root))
    for view in usage_views.VIEWS:
        c.execute(f"SELECT * FROM {view}").fetchall()
    kinds = dict(c.execute("SELECT table_name, table_type FROM information_schema.tables")
                 .fetchall())
    c.close()
    assert {kinds[v] for v in usage_views.VIEWS} == {"VIEW"}
    assert snapshot(root) == before


def test_price_table_matches_the_issue():
    with open(MODEL_PRICES, encoding="utf-8", newline="") as f:
        rows = list(csv.DictReader(f))
    assert all(r["effective_from"] == "2025-01-01" and r["source"] for r in rows)
    assert {r["service_tier"] for r in rows} == {"standard"}
    keys = [(r["model"], r["speed"], r["min_prompt_tokens"]) for r in rows]
    assert len(keys) == len(set(keys))
    fast = {r["model"]: r for r in rows if r["speed"] == "fast"}
    assert set(fast) == {"claude-fable-5-2", "claude-mythos-5-2", "claude-opus-5-5",
                         "claude-opus-5"}
    for r in fast.values():
        assert float(r["cache_write_5m_per_mtok"]) == pytest.approx(1.25 * float(r["input_per_mtok"]))
        assert float(r["cache_write_1h_per_mtok"]) == pytest.approx(2 * float(r["input_per_mtok"]))
    for r in rows:
        if r["speed"] == "standard":
            assert float(r["cache_write_5m_per_mtok"]) == pytest.approx(1.25 * float(r["input_per_mtok"]))
            assert float(r["cache_write_1h_per_mtok"]) == pytest.approx(2 * float(r["input_per_mtok"]))
