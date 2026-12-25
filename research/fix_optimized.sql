-- Optional optimization layer (applied AFTER research/fix_final.sql).
-- Switch: apply this file to enable "relabel only what changed" (GIN index on
-- raw lineage table names + early cutoff + SET jit = off).

CREATE OR REPLACE FUNCTION amu._lineage_tables(p_lineage jsonb)
RETURNS text[]
LANGUAGE sql
IMMUTABLE
PARALLEL SAFE
SET search_path = amu, pg_catalog
AS $$
    SELECT COALESCE(
        ARRAY(
            SELECT DISTINCT amu.normalize_ident(s ->> 'table')
            FROM jsonb_array_elements(COALESCE(p_lineage -> 'steps', '[]'::jsonb)) AS s
            WHERE s ->> 'table' IS NOT NULL
        ),
        '{}'::text[]
    );
$$;

CREATE INDEX IF NOT EXISTS memory_units_lineage_tables_gin
    ON amu.memory_units USING gin (amu._lineage_tables(lineage));

-- Replace _recompute_reaching with GIN-indexed lookup + early cutoff:
-- only UPDATE rows whose stored (lineage_status, lineage_columns, sensitive_columns)
-- would actually change.
CREATE OR REPLACE FUNCTION amu._recompute_reaching(p_tables text[])
RETURNS void
LANGUAGE sql
SECURITY DEFINER
SET search_path = amu, pg_catalog
SET jit = off
AS $$
    WITH RECURSIVE reach(t) AS (
        SELECT unnest(p_tables)
        UNION
        SELECT e.derived_table
        FROM amu.materialization_edges e
        JOIN reach r ON e.source_table = r.t
    ),
    reach_arr AS (
        SELECT COALESCE(array_agg(DISTINCT t), '{}'::text[]) AS tbls FROM reach
    ),
    candidates AS (
        SELECT
            m.id,
            m.lineage,
            m.lineage_status,
            m.lineage_columns,
            m.sensitive_columns,
            amu.close_lineage(m.lineage) AS new_closure
        FROM amu.memory_units m, reach_arr ra
        WHERE ra.tbls <> '{}'::text[]
          AND amu._lineage_tables(m.lineage) && ra.tbls
    ),
    computed AS (
        SELECT
            c.id,
            c.lineage_status AS old_status,
            c.lineage_columns AS old_cols,
            c.sensitive_columns AS old_sens,
            CASE WHEN c.new_closure IS NULL THEN 'unresolved' ELSE 'resolved' END AS new_status,
            CASE WHEN c.new_closure IS NULL THEN amu._raw_lineage_columns(c.lineage) ELSE c.new_closure END AS new_cols,
            CASE
                WHEN c.new_closure IS NULL THEN amu._raw_lineage_columns(c.lineage)
                ELSE COALESCE(
                    ARRAY(
                        SELECT sc.column_id
                        FROM amu.sensitive_columns sc
                        WHERE sc.column_id = ANY (c.new_closure)
                    ),
                    '{}'::text[]
                )
            END AS new_sens
        FROM candidates c
    )
    UPDATE amu.memory_units m
    SET lineage = m.lineage
    FROM computed cmp
    WHERE m.id = cmp.id
      AND (
          cmp.old_status IS DISTINCT FROM cmp.new_status
          OR cmp.old_cols IS DISTINCT FROM cmp.new_cols
          OR cmp.old_sens IS DISTINCT FROM cmp.new_sens
      );
$$;
REVOKE ALL ON FUNCTION amu._recompute_reaching(text[]) FROM PUBLIC;
