"""The nightly maintenance run (ADR 0001 decision 7), called by `jobs/scheduled_compaction.py`.

Rebuilds every lake table (`load_tables.TABLES`) first, then compacts `data/`. Each step runs
even if an earlier one failed: one table's failure doesn't stop the other tables or
compaction. Failures are collected in the returned summary; the caller decides how to surface
them (the Modal job raises after everything has run, so the cron run shows as failed).

Reads `R2_*` env through `pipelines.compact`, so import this module only where that env is set.
"""
import sys
import traceback
from typing import Any, Dict

from pipelines import compact
from pipelines.load_tables import build_all_tables, check_bucket


def run_nightly() -> Dict[str, Any]:
    check_bucket(compact.BUCKET_NAME or "")
    con = compact.init_duckdb()

    tables, failed = build_all_tables(con, f"r2://{compact.BUCKET_NAME}")

    compaction: Dict[str, int] = {}
    try:
        compaction = compact.run_compaction(compact.get_s3_client(), con)
    except Exception as e:  # reported with the table failures, after everything has run
        traceback.print_exc(file=sys.stderr)
        failed["compaction"] = f"{type(e).__name__}: {e}"

    return {
        "status": "failed" if failed else "success",
        "tables": tables,
        "failed": failed,
        **compaction,
    }
