"""Token and cost views over the session telemetry lake tables (ADR 0001 decision 6).

`create_views(con, root)` runs `pipelines/usage_views.sql` on a DuckDB connection, so make
targets, tests and agents share one definition. It creates views, never tables:

- `sessions`, `responses`, `model_calls`: the lake tables under `<root>/lake/session_telemetry/`.
- `model_prices`: the checked-in price table `pipelines/model_prices.csv`.
- `model_call_usage`: one row per Model call with its tokens and cost.
- `session_usage`: one row per Session, with `task_type` and `outcome`.
- `daily_usage`: one row per UTC day and model.

Cost assumes global routing (standard prices; the US-only multiplier is never applied), and
on a Claude subscription it is an API-equivalent cost, not what was billed. The rules are in
the SQL file's header.

`python -m pipelines.usage_views` (`make usage`) prints `daily_usage` for the private bucket.
"""
import os
import sys
from typing import Optional

import duckdb

from pipelines.load_tables import SESSION_TELEMETRY_OUTPUTS, _sql_str

HERE = os.path.dirname(os.path.abspath(__file__))
VIEWS_SQL = os.path.join(HERE, "usage_views.sql")
MODEL_PRICES = os.path.join(HERE, "model_prices.csv")

VIEWS = ("sessions", "responses", "model_calls", "model_prices",
         "model_call_usage", "session_usage", "daily_usage")


def views_sql(root: str, prices: Optional[str] = None) -> str:
    """The view definitions with locations under `root` (`r2://<bucket>` or a local directory)."""
    root = root.rstrip("/")
    with open(VIEWS_SQL, encoding="utf-8") as f:
        sql = f.read()
    tokens = {
        "@SESSIONS@": f"{root}/{SESSION_TELEMETRY_OUTPUTS['sessions'][1]}",
        "@RESPONSES@": f"{root}/{SESSION_TELEMETRY_OUTPUTS['responses'][1]}",
        "@MODEL_CALLS@": f"{root}/{SESSION_TELEMETRY_OUTPUTS['model_calls'][1]}",
        "@MODEL_PRICES@": prices or MODEL_PRICES,
    }
    for token, location in tokens.items():
        sql = sql.replace(token, _sql_str(location))
    return sql


def create_views(con: duckdb.DuckDBPyConnection, root: str, prices: Optional[str] = None) -> None:
    """Create (or replace) the usage views on `con`, reading the lake tables under `root`.

    `prices` overrides the price table location (default: the checked-in CSV). The lake tables
    are read when a view is queried, so they must exist by then (`make load-tables`).
    """
    con.execute(views_sql(root, prices))


def main() -> int:
    """Print `daily_usage` for the configured private bucket (`R2_BUCKET_NAME`)."""
    from pipelines.compact import BUCKET_NAME, init_duckdb

    if not BUCKET_NAME:
        print("R2_BUCKET_NAME is not set", file=sys.stderr)
        return 1
    con = init_duckdb()
    create_views(con, f"r2://{BUCKET_NAME}")
    con.sql("SELECT * FROM daily_usage").show(max_rows=1000)
    return 0


if __name__ == "__main__":
    sys.exit(main())
