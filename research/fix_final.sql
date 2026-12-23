-- S1 (W3): registry identifiers are normalised on write, like lineage already is.
CREATE OR REPLACE FUNCTION amu._normalize_registry() RETURNS trigger
LANGUAGE plpgsql SET search_path = amu, pg_catalog AS $$
BEGIN
    IF TG_TABLE_NAME = 'materialization_edges' THEN
        NEW.derived_table := amu.normalize_ident(NEW.derived_table);
        NEW.source_table  := amu.normalize_ident(NEW.source_table);
        -- Keys that collide after normalisation are merged, never dropped.
        SELECT COALESCE(jsonb_object_agg(k, vals), '{}'::jsonb) INTO NEW.column_map
        FROM (
            SELECT amu.normalize_ident(e.key) AS k,
                   jsonb_agg(DISTINCT amu.normalize_ident(v.val)) AS vals
            FROM jsonb_each(NEW.column_map) AS e
            CROSS JOIN LATERAL jsonb_array_elements_text(
                CASE WHEN jsonb_typeof(e.value) = 'array' THEN e.value
                     ELSE jsonb_build_array(e.value) END) AS v(val)
            GROUP BY 1
        ) m;
    ELSE
        NEW.column_id := amu.normalize_ident(NEW.column_id);
    END IF;
    RETURN NEW;
END $$;
DROP TRIGGER IF EXISTS trg_normalize ON amu.materialization_edges;
CREATE TRIGGER trg_normalize BEFORE INSERT OR UPDATE ON amu.materialization_edges
FOR EACH ROW EXECUTE FUNCTION amu._normalize_registry();
DROP TRIGGER IF EXISTS trg_normalize ON amu.sensitive_columns;
CREATE TRIGGER trg_normalize BEFORE INSERT OR UPDATE ON amu.sensitive_columns
FOR EACH ROW EXECUTE FUNCTION amu._normalize_registry();
DROP TRIGGER IF EXISTS trg_normalize ON amu.department_permissions;
CREATE TRIGGER trg_normalize BEFORE INSERT OR UPDATE ON amu.department_permissions
FOR EACH ROW EXECUTE FUNCTION amu._normalize_registry();

-- S2 (F1): every registry change recomputes stored labels (full recompute).
-- "SET lineage = lineage" re-fires the existing BEFORE UPDATE trigger.
CREATE OR REPLACE FUNCTION amu._recompute_all() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = amu, pg_catalog AS $$
BEGIN
    UPDATE amu.memory_units SET lineage = lineage;
    RETURN NULL;
END $$;
DROP TRIGGER IF EXISTS trg_edges_propagate ON amu.materialization_edges;
CREATE TRIGGER trg_edges_propagate AFTER INSERT OR UPDATE OR DELETE OR TRUNCATE
ON amu.materialization_edges FOR EACH STATEMENT EXECUTE FUNCTION amu._recompute_all();
DROP TRIGGER IF EXISTS trg_columns_propagate ON amu.sensitive_columns;
CREATE TRIGGER trg_columns_propagate AFTER UPDATE OR TRUNCATE
ON amu.sensitive_columns FOR EACH STATEMENT EXECUTE FUNCTION amu._recompute_all();

-- S3 (F2): one lock, always taken first. Writers share it; registry changes
-- take it exclusively. Readers never touch it.
CREATE TABLE IF NOT EXISTS amu._governance_lock (version bigint NOT NULL);
INSERT INTO amu._governance_lock SELECT 0 WHERE NOT EXISTS (SELECT 1 FROM amu._governance_lock);
REVOKE ALL ON amu._governance_lock FROM PUBLIC;

CREATE OR REPLACE FUNCTION amu._lock_governance() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = amu, pg_catalog AS $$
BEGIN
    IF TG_TABLE_NAME = 'memory_units' THEN
        LOCK TABLE amu._governance_lock IN SHARE MODE;
    ELSIF TG_OP = 'TRUNCATE' THEN
        -- TRUNCATE already holds ACCESS EXCLUSIVE on the registry, so waiting
        -- here could deadlock with a writer: fail fast instead (55P03, retry).
        LOCK TABLE amu._governance_lock IN EXCLUSIVE MODE NOWAIT;
    ELSE
        LOCK TABLE amu._governance_lock IN EXCLUSIVE MODE;
    END IF;
    RETURN NULL;
END $$;
DROP TRIGGER IF EXISTS trg_a_lock ON amu.memory_units;
CREATE TRIGGER trg_a_lock BEFORE INSERT OR UPDATE ON amu.memory_units
FOR EACH STATEMENT EXECUTE FUNCTION amu._lock_governance();
DROP TRIGGER IF EXISTS trg_a_lock ON amu.sensitive_columns;
CREATE TRIGGER trg_a_lock BEFORE INSERT OR UPDATE OR DELETE OR TRUNCATE ON amu.sensitive_columns
FOR EACH STATEMENT EXECUTE FUNCTION amu._lock_governance();
DROP TRIGGER IF EXISTS trg_a_lock ON amu.materialization_edges;
CREATE TRIGGER trg_a_lock BEFORE INSERT OR UPDATE OR DELETE OR TRUNCATE ON amu.materialization_edges
FOR EACH STATEMENT EXECUTE FUNCTION amu._lock_governance();

-- S4: recompute only rows whose lineage can reach the changed derived table.
-- (Filtering on column names is NOT safe: an unmapped column passes through an
-- edge unchanged and can be mapped to a sensitive one further along.)
CREATE OR REPLACE FUNCTION amu._recompute_reaching(p_tables text[]) RETURNS void
LANGUAGE sql SECURITY DEFINER SET search_path = amu, pg_catalog AS $$
    WITH RECURSIVE reach(t) AS (
        SELECT unnest(p_tables)
        UNION
        SELECT e.derived_table FROM amu.materialization_edges e JOIN reach r ON e.source_table = r.t
    )
    UPDATE amu.memory_units m SET lineage = m.lineage
    WHERE EXISTS (
        SELECT 1 FROM jsonb_array_elements(COALESCE(m.lineage -> 'steps', '[]'::jsonb)) s
        WHERE amu.normalize_ident(s ->> 'table') IN (SELECT t FROM reach)
    );
$$;
REVOKE ALL ON FUNCTION amu._recompute_reaching(text[]) FROM PUBLIC;

CREATE OR REPLACE FUNCTION amu._propagate_edges() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = amu, pg_catalog AS $$
DECLARE v_tables text[];
BEGIN
    IF TG_OP = 'INSERT' THEN
        SELECT array_agg(DISTINCT derived_table) INTO v_tables FROM new_rows;
    ELSIF TG_OP = 'DELETE' THEN
        SELECT array_agg(DISTINCT derived_table) INTO v_tables FROM old_rows;
    ELSE
        SELECT array_agg(DISTINCT derived_table) INTO v_tables
        FROM (SELECT derived_table FROM new_rows UNION SELECT derived_table FROM old_rows) u;
    END IF;
    IF v_tables IS NOT NULL THEN
        PERFORM amu._recompute_reaching(v_tables);
    END IF;
    RETURN NULL;
END $$;
DROP TRIGGER IF EXISTS trg_edges_propagate ON amu.materialization_edges;
CREATE TRIGGER trg_edges_propagate AFTER TRUNCATE ON amu.materialization_edges
FOR EACH STATEMENT EXECUTE FUNCTION amu._recompute_all();
DROP TRIGGER IF EXISTS trg_edges_ins ON amu.materialization_edges;
CREATE TRIGGER trg_edges_ins AFTER INSERT ON amu.materialization_edges
REFERENCING NEW TABLE AS new_rows FOR EACH STATEMENT EXECUTE FUNCTION amu._propagate_edges();
DROP TRIGGER IF EXISTS trg_edges_upd ON amu.materialization_edges;
CREATE TRIGGER trg_edges_upd AFTER UPDATE ON amu.materialization_edges
REFERENCING NEW TABLE AS new_rows OLD TABLE AS old_rows FOR EACH STATEMENT EXECUTE FUNCTION amu._propagate_edges();
DROP TRIGGER IF EXISTS trg_edges_del ON amu.materialization_edges;
CREATE TRIGGER trg_edges_del AFTER DELETE ON amu.materialization_edges
REFERENCING OLD TABLE AS old_rows FOR EACH STATEMENT EXECUTE FUNCTION amu._propagate_edges();

-- S5: a REPEATABLE READ / SERIALIZABLE snapshot is taken before the lock wait,
-- so the lock alone cannot make it fresh.
--   writers: row-lock a version row that registry changes bump; Postgres then
--            raises a standard, retryable 40001 if the snapshot is stale.
--   admins:  a stale snapshot would miss rows to relabel, and nothing marks
--            that; require READ COMMITTED (0A000).
CREATE OR REPLACE FUNCTION amu._lock_governance() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = amu, pg_catalog AS $$
DECLARE v_rc boolean := current_setting('transaction_isolation') IN ('read committed', 'read uncommitted');
BEGIN
    IF TG_TABLE_NAME = 'memory_units' THEN
        LOCK TABLE amu._governance_lock IN SHARE MODE;
        IF NOT v_rc THEN
            PERFORM 1 FROM amu._governance_lock FOR SHARE;
        END IF;
        RETURN NULL;
    END IF;
    IF NOT v_rc THEN
        RAISE EXCEPTION 'amu: change % only in a READ COMMITTED transaction', TG_TABLE_NAME
            USING ERRCODE = '0A000';
    END IF;
    IF TG_OP = 'TRUNCATE' THEN
        LOCK TABLE amu._governance_lock IN EXCLUSIVE MODE NOWAIT;
    ELSE
        LOCK TABLE amu._governance_lock IN EXCLUSIVE MODE;
    END IF;
    UPDATE amu._governance_lock SET version = version + 1;
    RETURN NULL;
END $$;

-- Round 2 (Attack A2): strip nested whitespace/quotes/brackets in any order.
CREATE OR REPLACE FUNCTION amu.normalize_ident(p_name text)
RETURNS text
LANGUAGE plpgsql
IMMUTABLE
AS $$
DECLARE
  v text;
BEGIN
  IF p_name IS NULL THEN
    RETURN NULL;
  END IF;
  v := btrim(p_name, E' \t\n\r"\'[]');
  RETURN regexp_replace(lower(v), '\s+', '_', 'g');
END;
$$;

-- S7: repair data written before this fix. Re-running is safe.
-- If two registry rows differ only in spelling, this stops with a unique
-- violation instead of guessing which one is right.
UPDATE amu.sensitive_columns SET column_id = column_id
    WHERE column_id IS DISTINCT FROM amu.normalize_ident(column_id);
UPDATE amu.department_permissions SET column_id = column_id
    WHERE column_id IS DISTINCT FROM amu.normalize_ident(column_id);
UPDATE amu.materialization_edges SET column_map = column_map;
UPDATE amu.memory_units SET lineage = lineage;
