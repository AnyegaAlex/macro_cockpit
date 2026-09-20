-- Prints "<row count>|<md5 digest>" over every observation row written by runs up to :safe_run_id.
-- Observation rows are immutable, so the digest of that subset is stable over time.
-- Usage: psql -Atq -v safe_run_id=42 -f digest.sql "$DATABASE_URL"
WITH per_series AS (
    SELECT series_id,
           count(*) AS n,
           md5(string_agg(obs_date::text || '|' || vintage_date::text || '|' || value::text,
                          ',' ORDER BY obs_date, vintage_date)) AS h
    FROM observation
    WHERE ingestion_run_id <= :safe_run_id
    GROUP BY series_id
)
SELECT coalesce(sum(n), 0)::text || '|' ||
       coalesce(md5(string_agg(series_id || ':' || n::text || ':' || h, ',' ORDER BY series_id)), '')
FROM per_series;
