"""Observation table, partitioned by year on obs_date, immutable.

Revision ID: 0002
Revises: 0001

Layout:
  observation_hist          obs_date < 2000-01-01
  observation_2000 .. 2035  one partition per calendar year
An insert outside that range fails with "no partition of relation found".
Add a year with SELECT create_observation_partition(<year>).
"""

from __future__ import annotations

from alembic import op

revision: str = "0002"
down_revision: str | None = "0001"
branch_labels: None = None
depends_on: None = None

FIRST_YEARLY_PARTITION = 2000
LAST_YEARLY_PARTITION = 2035


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE observation (
            series_id         text NOT NULL REFERENCES series (series_id),
            obs_date          date NOT NULL,
            vintage_date      date NOT NULL,
            value             numeric NOT NULL,
            ingestion_run_id  bigint NOT NULL REFERENCES ingestion_run (run_id),
            PRIMARY KEY (series_id, obs_date, vintage_date)
        ) PARTITION BY RANGE (obs_date)
        """
    )
    op.execute(
        """
        CREATE TABLE observation_hist PARTITION OF observation
            FOR VALUES FROM (MINVALUE) TO ('2000-01-01')
        """
    )
    op.execute(
        """
        CREATE FUNCTION create_observation_partition(p_year integer) RETURNS text
        LANGUAGE plpgsql AS $$
        DECLARE
            part_name text := format('observation_%s', p_year);
        BEGIN
            IF p_year < 2000 THEN
                RAISE EXCEPTION 'Years before 2000 belong to observation_hist';
            END IF;
            EXECUTE format(
                'CREATE TABLE IF NOT EXISTS %I PARTITION OF observation FOR VALUES FROM (%L) TO (%L)',
                part_name, make_date(p_year, 1, 1), make_date(p_year + 1, 1, 1)
            );
            RETURN part_name;
        END
        $$
        """
    )
    for year in range(FIRST_YEARLY_PARTITION, LAST_YEARLY_PARTITION + 1):
        op.execute(f"SELECT create_observation_partition({year})")
    op.execute(
        """
        CREATE INDEX observation_obs_date_brin ON observation
            USING brin (obs_date) WITH (pages_per_range = 32)
        """
    )
    op.execute(
        """
        CREATE FUNCTION observation_reject_mutation() RETURNS trigger
        LANGUAGE plpgsql AS $$
        BEGIN
            RAISE EXCEPTION 'observation is immutable: % is not allowed, insert a new vintage instead', TG_OP
                USING ERRCODE = 'integrity_constraint_violation';
        END
        $$
        """
    )
    op.execute(
        """
        CREATE TRIGGER observation_immutable
            BEFORE UPDATE OR DELETE ON observation
            FOR EACH ROW EXECUTE FUNCTION observation_reject_mutation()
        """
    )


def downgrade() -> None:
    op.execute("DROP TABLE observation")
    op.execute("DROP FUNCTION observation_reject_mutation()")
    op.execute("DROP FUNCTION create_observation_partition(integer)")
