-- Comparison arm only: simple lock + full recompute (known to deadlock).
-- (1) F2: the write-time trigger takes a SHARE lock on both registries, so a
--     registry change and an AMU write can no longer interleave: whichever
--     starts second waits for the other to commit, then sees its effect.
-- (2) F1: registering/changing/removing a materialization edge recomputes
--     stored lineage fields (re-firing the existing BEFORE UPDATE trigger).
SET search_path TO amu, public, extensions;

CREATE OR REPLACE FUNCTION amu._compute_lineage_fields()
RETURNS trigger
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = amu, pg_catalog
AS $$
DECLARE
    v_closure text[];
BEGIN
    LOCK TABLE amu.sensitive_columns, amu.materialization_edges IN SHARE MODE;  -- FIX (1)
    v_closure := amu.close_lineage(NEW.lineage);
    IF v_closure IS NULL THEN
        NEW.lineage_status := 'unresolved';
        NEW.lineage_columns := amu._raw_lineage_columns(NEW.lineage);
        NEW.sensitive_columns := NEW.lineage_columns;
    ELSE
        NEW.lineage_status := 'resolved';
        NEW.lineage_columns := v_closure;
        NEW.sensitive_columns := COALESCE(
            ARRAY(SELECT sc.column_id FROM amu.sensitive_columns sc
                  WHERE sc.column_id = ANY (v_closure)), '{}'::text[]);
    END IF;
    RETURN NEW;
END;
$$;

CREATE OR REPLACE FUNCTION amu._recompute_after_edge_change()                 -- FIX (2)
RETURNS trigger
LANGUAGE plpgsql
AS $$
BEGIN
    -- Coarse but correct: any row's closure may pass through the changed edge.
    UPDATE amu.memory_units SET lineage = lineage;
    RETURN NULL;
END;
$$;

DROP TRIGGER IF EXISTS trg_recompute_after_edge_change ON amu.materialization_edges;
CREATE TRIGGER trg_recompute_after_edge_change
AFTER INSERT OR UPDATE OR DELETE ON amu.materialization_edges
FOR EACH STATEMENT
EXECUTE FUNCTION amu._recompute_after_edge_change();
