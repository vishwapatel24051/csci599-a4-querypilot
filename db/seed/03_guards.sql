-- Database-level guardrails (defense in depth under the application validator).
-- Runs as the superuser after the seed, in the target database and in the sandbox template.
-- executor (target) and sandbox_runner (sandbox) are the only non-superusers allowed to run DDL.
-- Role names are hard-coded: a user-settable GUC could be overridden by the guarded session itself.

-- 1) The guarded role may run CREATE INDEX and nothing else (no DROP/ALTER/TRUNCATE/CREATE TABLE ...).
CREATE OR REPLACE FUNCTION qp_guard_ddl() RETURNS event_trigger
LANGUAGE plpgsql AS $$
BEGIN
    IF session_user NOT IN ('executor', 'sandbox_runner') THEN
        RETURN;
    END IF;
    IF tg_tag <> 'CREATE INDEX' THEN
        RAISE EXCEPTION 'qp guard: % is not allowed for role %', tg_tag, session_user
            USING ERRCODE = 'insufficient_privilege';
    END IF;
    -- Early (pre-build) rejection of non-btree access methods and CONCURRENTLY. Text-based, so the
    -- ddl_command_end trigger below re-checks the catalog after the build as the authoritative check.
    IF current_query() ~* '\musing\s+(?!btree\M)[a-z_]+' OR current_query() ~* '\mconcurrently\M' THEN
        RAISE EXCEPTION 'qp guard: only plain btree CREATE INDEX is allowed for role %', session_user
            USING ERRCODE = 'insufficient_privilege';
    END IF;
END $$;

-- 2) Any index the guarded role creates must be a B-tree.
CREATE OR REPLACE FUNCTION qp_guard_index_am() RETURNS event_trigger
LANGUAGE plpgsql AS $$
DECLARE
    r  record;
    am text;
BEGIN
    IF session_user NOT IN ('executor', 'sandbox_runner') THEN
        RETURN;
    END IF;
    FOR r IN SELECT * FROM pg_event_trigger_ddl_commands() WHERE object_type = 'index' LOOP
        SELECT a.amname INTO am FROM pg_class c JOIN pg_am a ON a.oid = c.relam WHERE c.oid = r.objid;
        IF am IS DISTINCT FROM 'btree' THEN
            RAISE EXCEPTION 'qp guard: only btree indexes are allowed (got %)', am
                USING ERRCODE = 'insufficient_privilege';
        END IF;
    END LOOP;
END $$;

CREATE EVENT TRIGGER qp_guard_ddl      ON ddl_command_start EXECUTE FUNCTION qp_guard_ddl();
CREATE EVENT TRIGGER qp_guard_index_am ON ddl_command_end   EXECUTE FUNCTION qp_guard_index_am();

-- 3) Functions that can stall or reach outside the database are not callable by ordinary roles.
REVOKE EXECUTE ON FUNCTION pg_sleep(double precision)                  FROM PUBLIC;
REVOKE EXECUTE ON FUNCTION pg_sleep_for(interval)                      FROM PUBLIC;
REVOKE EXECUTE ON FUNCTION pg_sleep_until(timestamp with time zone)    FROM PUBLIC;
-- set_config() would let a session switch off its own statement_timeout (found by evals/guardrail_matrix.py).
-- The plain SET command cannot be revoked per role; the app runs exactly one validated statement per
-- fresh connection, so a changed setting cannot carry over (documented residual risk).
REVOKE EXECUTE ON FUNCTION set_config(text, text, boolean)            FROM PUBLIC;

-- 4) No temp tables for anyone but the owner/superuser.
SELECT format('REVOKE TEMPORARY ON DATABASE %I FROM PUBLIC', current_database()) \gexec
