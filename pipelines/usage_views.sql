-- Token and cost views over the session telemetry lake tables (ADR 0001 decision 6).
--
-- Created by `pipelines.usage_views.create_views(con, root)`, which replaces each @NAME@ token
-- with a quoted location. These are views, not tables: nothing here writes to `lake/` or to a
-- landing zone, and every query reads the current lake tables and `pipelines/model_prices.csv`.
--
-- Rules (issue #19):
-- - Tokens come only from `model_calls`. The token fields on `responses` leave out advisor calls
--   (ADR 0002, docs/session-telemetry.md) and are never summed here.
-- - A Model call is priced by its model, plus the `speed`, `service_tier` and `timestamp` of its
--   Response (joined on `message_id`), so an advisor call in a fast Response is priced as fast.
--   A null `speed` or `service_tier` is looked up as `standard`. `priority` is priced as
--   `standard` (no published priority rate); any other tier without a price row is unpriced.
-- - The price row is the one for that model, speed, tier and prompt band with the latest
--   `effective_from` on or before the Response's UTC timestamp. The prompt band is chosen per
--   Model call from input + cache-read + cache-creation tokens.
-- - Cache writes not split into 5-minute and 1-hour (`cache_creation_tokens` minus both) are
--   priced at the 5-minute rate and flagged `cache_write_remainder_priced`.
-- - Every call is treated as global routing (standard prices): the contract has no inference
--   geography, so the 1.1x US-only multiplier is never applied. Batch pricing never applies.
-- - A Model call with no price row has a null cost (never zero) and `priced = false`. A
--   session or day with any unpriced call has a null `cost_usd`; `priced_cost_usd` sums the
--   calls that are priced.
-- - On a Claude subscription these are API-equivalent costs, not what was billed.

CREATE OR REPLACE VIEW sessions AS SELECT * FROM read_parquet(@SESSIONS@);
CREATE OR REPLACE VIEW responses AS SELECT * FROM read_parquet(@RESPONSES@);
CREATE OR REPLACE VIEW model_calls AS SELECT * FROM read_parquet(@MODEL_CALLS@);

CREATE OR REPLACE VIEW model_prices AS
SELECT * FROM read_csv(@MODEL_PRICES@, header = true, auto_detect = false, columns = {
    'model': 'VARCHAR', 'speed': 'VARCHAR', 'service_tier': 'VARCHAR',
    'min_prompt_tokens': 'BIGINT', 'max_prompt_tokens': 'BIGINT',
    'input_per_mtok': 'DOUBLE', 'output_per_mtok': 'DOUBLE', 'cache_read_per_mtok': 'DOUBLE',
    'cache_write_5m_per_mtok': 'DOUBLE', 'cache_write_1h_per_mtok': 'DOUBLE',
    'effective_from': 'DATE', 'source': 'VARCHAR'});

-- One row per Model call, with its tokens and cost (global routing, standard prices).
CREATE OR REPLACE VIEW model_call_usage AS
WITH calls AS (
    SELECT
        row_number() OVER () AS _call,
        c.session_id, c.message_id, c.agent_id, c.call_index, c.type, c.model,
        r.timestamp, r.speed, r.service_tier,
        c.input_tokens, c.output_tokens, c.cache_read_tokens, c.cache_creation_tokens,
        c.cache_creation_5m_tokens, c.cache_creation_1h_tokens, c.total_tokens,
        coalesce(c.input_tokens, 0) + coalesce(c.cache_read_tokens, 0)
            + coalesce(c.cache_creation_tokens, 0) AS prompt_tokens,
        greatest(coalesce(c.cache_creation_tokens, 0) - coalesce(c.cache_creation_5m_tokens, 0)
                 - coalesce(c.cache_creation_1h_tokens, 0), 0) AS cache_creation_remainder_tokens,
        coalesce(r.speed, 'standard') AS price_speed,
        CASE WHEN r.service_tier IS NULL OR r.service_tier = 'priority' THEN 'standard'
             ELSE r.service_tier END AS price_service_tier
    FROM model_calls c
    LEFT JOIN responses r ON r.message_id = c.message_id
),
priced_calls AS (
    SELECT c.*, p.input_per_mtok, p.output_per_mtok, p.cache_read_per_mtok,
           p.cache_write_5m_per_mtok, p.cache_write_1h_per_mtok, p.effective_from
    FROM calls c
    LEFT JOIN model_prices p
      ON p.model = c.model
     AND p.speed = c.price_speed
     AND p.service_tier = c.price_service_tier
     AND c.prompt_tokens >= coalesce(p.min_prompt_tokens, 0)
     AND (p.max_prompt_tokens IS NULL OR c.prompt_tokens <= p.max_prompt_tokens)
     AND CAST(p.effective_from AS TIMESTAMP) <= timezone('UTC', c.timestamp)
    QUALIFY row_number() OVER (PARTITION BY c._call ORDER BY p.effective_from DESC NULLS LAST) = 1
)
SELECT
    session_id, message_id, agent_id, call_index, type, model,
    timestamp, speed, service_tier, price_speed, price_service_tier,
    input_tokens, output_tokens, cache_read_tokens, cache_creation_tokens,
    cache_creation_5m_tokens, cache_creation_1h_tokens, cache_creation_remainder_tokens,
    total_tokens, prompt_tokens,
    effective_from AS price_effective_from,
    effective_from IS NOT NULL AS priced,
    cache_creation_remainder_tokens > 0 AS cache_write_remainder_priced,
    CASE WHEN effective_from IS NOT NULL THEN (
        coalesce(input_tokens, 0) * input_per_mtok
        + coalesce(output_tokens, 0) * output_per_mtok
        + coalesce(cache_read_tokens, 0) * cache_read_per_mtok
        + coalesce(cache_creation_5m_tokens, 0) * cache_write_5m_per_mtok
        + coalesce(cache_creation_1h_tokens, 0) * cache_write_1h_per_mtok
        + cache_creation_remainder_tokens * cache_write_5m_per_mtok
    ) / 1e6 END AS cost_usd,
    CASE WHEN effective_from IS NOT NULL
         THEN cache_creation_remainder_tokens * cache_write_5m_per_mtok / 1e6
    END AS cache_write_remainder_cost_usd
FROM priced_calls
ORDER BY session_id, message_id, call_index;

-- One row per Session: token totals and cost summed from `model_call_usage`. A Session with no
-- Model calls (a legacy object) has null tokens and cost, and `priced = false`.
CREATE OR REPLACE VIEW session_usage AS
SELECT
    s.session_id, s.started_at, s.ended_at, s.project, s.task_type, s.outcome,
    coalesce(u.model_call_count, 0) AS model_call_count,
    coalesce(u.unpriced_call_count, 0) AS unpriced_call_count,
    u.input_tokens, u.output_tokens, u.cache_read_tokens, u.cache_creation_tokens,
    u.cache_creation_5m_tokens, u.cache_creation_1h_tokens, u.cache_creation_remainder_tokens,
    u.total_tokens,
    coalesce(u.model_call_count, 0) > 0 AND coalesce(u.unpriced_call_count, 0) = 0 AS priced,
    coalesce(u.cache_write_remainder_priced, false) AS cache_write_remainder_priced,
    CASE WHEN u.model_call_count > 0 AND u.unpriced_call_count = 0 THEN u.priced_cost_usd END
        AS cost_usd,
    u.priced_cost_usd,
    u.cache_write_remainder_cost_usd
FROM sessions s
LEFT JOIN (
    SELECT session_id,
           count(*) AS model_call_count,
           count(*) FILTER (WHERE NOT priced) AS unpriced_call_count,
           sum(input_tokens) AS input_tokens, sum(output_tokens) AS output_tokens,
           sum(cache_read_tokens) AS cache_read_tokens,
           sum(cache_creation_tokens) AS cache_creation_tokens,
           sum(cache_creation_5m_tokens) AS cache_creation_5m_tokens,
           sum(cache_creation_1h_tokens) AS cache_creation_1h_tokens,
           sum(cache_creation_remainder_tokens) AS cache_creation_remainder_tokens,
           sum(total_tokens) AS total_tokens,
           bool_or(cache_write_remainder_priced) AS cache_write_remainder_priced,
           sum(cost_usd) AS priced_cost_usd,
           sum(cache_write_remainder_cost_usd) AS cache_write_remainder_cost_usd
    FROM model_call_usage
    GROUP BY session_id
) u ON u.session_id = s.session_id
ORDER BY s.started_at, s.session_id;

-- One row per UTC day (of the Response timestamp) and model.
CREATE OR REPLACE VIEW daily_usage AS
SELECT
    CAST(timezone('UTC', timestamp) AS DATE) AS day,
    model,
    count(*) AS model_call_count,
    count(*) FILTER (WHERE NOT priced) AS unpriced_call_count,
    sum(input_tokens) AS input_tokens, sum(output_tokens) AS output_tokens,
    sum(cache_read_tokens) AS cache_read_tokens,
    sum(cache_creation_tokens) AS cache_creation_tokens,
    sum(cache_creation_5m_tokens) AS cache_creation_5m_tokens,
    sum(cache_creation_1h_tokens) AS cache_creation_1h_tokens,
    sum(cache_creation_remainder_tokens) AS cache_creation_remainder_tokens,
    sum(total_tokens) AS total_tokens,
    bool_and(priced) AS priced,
    bool_or(cache_write_remainder_priced) AS cache_write_remainder_priced,
    CASE WHEN bool_and(priced) THEN sum(cost_usd) END AS cost_usd,
    sum(cost_usd) AS priced_cost_usd,
    sum(cache_write_remainder_cost_usd) AS cache_write_remainder_cost_usd
FROM model_call_usage
GROUP BY ALL
ORDER BY day, model;
