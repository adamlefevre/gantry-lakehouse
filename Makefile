SHELL := /bin/bash
-include .env
export

# Public demo bucket (open CORS, NYC Taxi sample only). Keep telemetry out of it.
DEMO_BUCKET_NAME ?= gantry-demo

# Session telemetry sync (docs/session-telemetry.md). SYNC_ARGS can pass --source or --labels.
SESSION_DRY_RUN_DIR ?= .session-telemetry-dry-run

.PHONY: help init-bucket cors ingest compact load-tables usage test test-offline modal-test modal-deploy clean demo-init demo-ingest sync-sessions sync-sessions-dry

help:
	@echo "gantry-lakehouse commands:"
	@echo "  make init-bucket  - Provision the R2 bucket via Wrangler"
	@echo "  make cors         - Apply open CORS to the demo bucket (refuses any other bucket)"
	@echo "  make ingest       - Stream NYC Taxi parquet sample into R2 via DuckDB"
	@echo "  make compact      - Run partition bin-packing & compaction locally"
	@echo "  make load-tables  - Rebuild lake/ tables (task telemetry) from landing zones in the private bucket"
	@echo "  make usage        - Print daily token and cost usage (views over lake/ session telemetry tables)"
	@echo "  make test-offline - Run offline tests: loader on local dirs, compaction on a local S3 stand-in (no credentials)"
	@echo "  make test         - Run ephemeral integration tests against real R2"
	@echo "  make modal-test   - Run the nightly job once on Modal: rebuild lake/ tables, then compact (real bucket; deletes source files)"
	@echo "  make modal-deploy - Deploy the daily maintenance cron (tables, then compaction) to Modal"
	@echo "  make clean        - Delete the R2 bucket"
	@echo "  make demo-init    - Create the public demo bucket and apply open CORS"
	@echo "  make demo-ingest  - Ingest the NYC Taxi sample into the demo bucket"
	@echo "  make sync-sessions     - Upload session telemetry (metadata only) from this laptop to the private bucket"
	@echo "  make sync-sessions-dry - Write the session telemetry objects to $(SESSION_DRY_RUN_DIR)/ and upload nothing"

init-bucket:
	@echo "==> Creating R2 bucket: $(R2_BUCKET_NAME)..."
	npx wrangler r2 bucket create $(R2_BUCKET_NAME)

# Refuses any bucket but the demo one, so the default .env can't open the private bucket.
cors:
	@if [ "$(R2_BUCKET_NAME)" != "$(DEMO_BUCKET_NAME)" ]; then \
		echo "Refusing to apply open CORS to '$(R2_BUCKET_NAME)': only $(DEMO_BUCKET_NAME) may have it. Use make demo-init." >&2; \
		exit 1; \
	fi
	@echo "==> Setting open CORS policy for DuckDB-Wasm / client read access..."
	@echo '{"rules":[{"allowed":{"origins":["*"],"methods":["GET","HEAD"],"headers":["*"]},"exposeHeaders":["Content-Range","Content-Length","Accept-Ranges","ETag"],"maxAgeSeconds":3600}]}' > .cors.json
	npx wrangler r2 bucket cors set $(R2_BUCKET_NAME) --file .cors.json --force
	@rm -f .cors.json

ingest:
	@echo "==> Ingesting partition-pruned dataset into r2://$(R2_BUCKET_NAME)..."
	python pipelines/ingest.py

compact:
	@echo "==> Running partition compaction on r2://$(R2_BUCKET_NAME)..."
	python pipelines/compact.py

# Lake tables are non-public: never build them in the demo bucket.
load-tables:
	@if [ "$(R2_BUCKET_NAME)" = "$(DEMO_BUCKET_NAME)" ]; then echo "Refusing to build lake/ tables in the public demo bucket $(DEMO_BUCKET_NAME)" >&2; exit 1; fi
	@echo "==> Rebuilding lake/ tables from landing zones in r2://$(R2_BUCKET_NAME)..."
	python -m pipelines.load_tables

usage:
	python -m pipelines.usage_views

test-offline:
	@echo "==> Running offline tests (local dirs + local S3 stand-in, no credentials)..."
	pytest tests/offline -v

test:
	@echo "==> Running lakehouse integration test suite..."
	pytest tests/live -v -s

modal-test:
	@echo "==> Running nightly maintenance once on Modal: lake/ tables, then compaction (real bucket)..."
	modal run jobs/scheduled_compaction.py

modal-deploy:
	@echo "==> Deploying daily maintenance job (lake/ tables, then compaction) to Modal..."
	modal deploy jobs/scheduled_compaction.py

clean:
	@echo "==> Deleting R2 bucket: $(R2_BUCKET_NAME)..."
	npx wrangler r2 bucket delete $(R2_BUCKET_NAME)

demo-init:
	$(MAKE) init-bucket cors R2_BUCKET_NAME=$(DEMO_BUCKET_NAME)

# Uses the demo-only token (DEMO_R2_*) so the factory's keys never touch the public bucket.
demo-ingest:
	$(MAKE) ingest R2_BUCKET_NAME=$(DEMO_BUCKET_NAME) R2_ACCESS_KEY_ID=$(DEMO_R2_ACCESS_KEY_ID) R2_SECRET_ACCESS_KEY=$(DEMO_R2_SECRET_ACCESS_KEY)

# Runs on the owner's laptop: reads ~/.claude/projects, uploads metadata only (ADR 0002).
sync-sessions:
	@echo "==> Syncing session telemetry to r2://$(R2_BUCKET_NAME)/session-telemetry/..."
	python -m pipelines.sync_sessions $(SYNC_ARGS)

sync-sessions-dry:
	rm -rf $(SESSION_DRY_RUN_DIR)
	python -m pipelines.sync_sessions --dry-run $(SESSION_DRY_RUN_DIR) $(SYNC_ARGS)
