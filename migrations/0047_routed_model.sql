-- The free router pool answers as one of its member models; the rows kept only the
-- requested alias, so a degraded pool member was invisible in the reports.
ALTER TABLE llm_usage_events
    ADD COLUMN IF NOT EXISTS routed_model text;
ALTER TABLE story_event_triage_runs
    ADD COLUMN IF NOT EXISTS routed_model text;
