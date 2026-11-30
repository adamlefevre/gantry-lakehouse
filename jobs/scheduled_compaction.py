import modal

image = (
    modal.Image.debian_slim(python_version="3.11")
    .pip_install(
        "duckdb>=1.0.0",
        "boto3>=1.34.0",
        "botocore>=1.34.0",
        "python-dotenv>=1.0.0",  # pipelines/compact.py imports it at module load
    )
    .add_local_python_source("pipelines")
)

app = modal.App("gantry-maintenance")
r2_secret = modal.Secret.from_name("r2-credentials")

@app.function(
    image=image,
    secrets=[r2_secret],
    schedule=modal.Cron("0 2 * * *"),
    timeout=900,
    cpu=2.0,
    memory=4096
)
def run_daily_compaction():
    """Nightly maintenance: rebuild every lake table, then compact `data/` (pipelines/nightly.py).

    Every step runs even if an earlier one fails. Any failure is raised at the end, so the run
    shows as failed on Modal after the other tables and compaction have finished.
    """
    from pipelines.nightly import run_nightly

    result = run_nightly()
    print(f"Nightly run: {result}")
    if result["failed"]:
        raise RuntimeError(f"Nightly run finished with failures: {result['failed']}")
    return result

@app.local_entrypoint()
def main():
    result = run_daily_compaction.remote()
    print(f"Run completed with result: {result}")
