-- Run as the Neon owner role on the DIRECT endpoint, after migrations.
-- Idempotent: safe to re-run after every migration that adds tables.
--
--   psql "$DATABASE_URL_DIRECT" -v api_password=... -v worker_password=... -f infra/sql/roles.sql
--
-- api_rw    : runtime role for the API. Read only in Phase 0.
-- worker_rw : runtime role for ingestion. Insert only on observation.
-- Neither role owns any table, so row level security (Phase 6) will apply to them.

DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'api_rw') THEN
        CREATE ROLE api_rw NOINHERIT LOGIN;
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'worker_rw') THEN
        CREATE ROLE worker_rw NOINHERIT LOGIN;
    END IF;
END
$$;

ALTER ROLE api_rw PASSWORD :'api_password';
ALTER ROLE worker_rw PASSWORD :'worker_password';

GRANT USAGE ON SCHEMA public TO api_rw, worker_rw;

-- API: read only.
GRANT SELECT ON source, series, ingestion_run, observation TO api_rw;

-- Worker: upsert reference rows, append observations, record runs. No UPDATE or DELETE on observation.
GRANT SELECT, INSERT, UPDATE ON source, series, ingestion_run TO worker_rw;
GRANT SELECT, INSERT ON observation TO worker_rw;
-- Worker: persist report snapshots and prune the bounded historical archive.
GRANT SELECT, INSERT, DELETE ON research_snapshot TO worker_rw;
GRANT USAGE, SELECT ON SEQUENCE research_snapshot_snapshot_id_seq TO worker_rw;
