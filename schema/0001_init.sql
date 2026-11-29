-- PesaPilot consolidated schema.
-- Applied by scripts/migrate.py, which creates the runtime roles and app schema first.
-- The marker below lets migrate.py upgrade databases that only ran the old
-- split 0001_init.sql; do not remove it.

CREATE TABLE users (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    wa_jid_enc text NOT NULL,
    status text NOT NULL DEFAULT 'pending_consent' CHECK (status IN ('pending_consent', 'active')),
    consent_version text,
    consent_at timestamptz,
    weekly_summary boolean NOT NULL DEFAULT false,
    pending_action text CHECK (pending_action IN ('delete')),
    pending_action_expires timestamptz,
    llm_used_on date,
    llm_used_count integer NOT NULL DEFAULT 0,
    created_at timestamptz NOT NULL DEFAULT now(),
    last_seen_at timestamptz
);

CREATE TABLE user_identities (
    wa_hash bytea PRIMARY KEY CHECK (octet_length(wa_hash) = 32),
    user_id uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE
);
CREATE INDEX idx_user_identities_user ON user_identities(user_id);

CREATE TABLE link_tokens (
    token_hash bytea PRIMARY KEY CHECK (octet_length(token_hash) = 32),
    user_id uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    expires_at timestamptz NOT NULL,
    used_at timestamptz,
    created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX idx_link_tokens_user ON link_tokens(user_id);

CREATE TABLE sessions (
    token_hash bytea PRIMARY KEY CHECK (octet_length(token_hash) = 32),
    user_id uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    expires_at timestamptz NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX idx_sessions_user ON sessions(user_id);

CREATE TABLE imports (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    status text NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'closed', 'done', 'failed')),
    batches_received integer NOT NULL DEFAULT 0,
    batches_done integer NOT NULL DEFAULT 0,
    messages_received integer NOT NULL DEFAULT 0,
    inserted integer NOT NULL DEFAULT 0,
    updated integer NOT NULL DEFAULT 0,
    duplicates integer NOT NULL DEFAULT 0,
    rejected integer NOT NULL DEFAULT 0,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    completed_at timestamptz,
    UNIQUE (id, user_id)
);
CREATE INDEX idx_imports_user_created ON imports(user_id, created_at DESC);

CREATE TABLE import_batches (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    import_id uuid NOT NULL,
    user_id uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    seq integer NOT NULL CHECK (seq >= 0),
    message_count integer NOT NULL CHECK (message_count >= 0),
    payload jsonb,
    status text NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'processing', 'done', 'failed')),
    attempts integer NOT NULL DEFAULT 0,
    lease_until timestamptz,
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (import_id, seq),
    FOREIGN KEY (import_id, user_id) REFERENCES imports (id, user_id) ON DELETE CASCADE
);
CREATE INDEX idx_import_batches_claim ON import_batches(status, created_at) WHERE status IN ('pending', 'processing');

CREATE TABLE transactions (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    transaction_id text NOT NULL CHECK (transaction_id ~ '^[A-Z0-9]{10}$'),
    occurred_at timestamptz NOT NULL,
    type text NOT NULL CHECK (type IN ('credit', 'debit', 'payment', 'withdrawal', 'transfer', 'airtime')),
    amount numeric(14, 2) NOT NULL CHECK (amount > 0),
    balance numeric(14, 2),
    fee numeric(12, 2) NOT NULL DEFAULT 0 CHECK (fee >= 0),
    counterparty text NOT NULL CHECK (char_length(counterparty) <= 120),
    counterparty_phone_masked text CHECK (char_length(counterparty_phone_masked) <= 20),
    category text NOT NULL CHECK (category ~ '^[a-z]{3,20}$'),
    import_id uuid,
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (user_id, transaction_id),
    FOREIGN KEY (import_id, user_id) REFERENCES imports (id, user_id) ON DELETE SET NULL (import_id)
);
CREATE INDEX idx_transactions_user_time ON transactions(user_id, occurred_at DESC);
CREATE INDEX idx_transactions_user_category ON transactions(user_id, category);
CREATE INDEX idx_transactions_import ON transactions(import_id) WHERE import_id IS NOT NULL;

CREATE TABLE budgets (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    category text NOT NULL CHECK (category ~ '^[a-z]{3,20}$'),
    period text NOT NULL CHECK (period IN ('weekly', 'monthly')),
    limit_amount numeric(14, 2) NOT NULL CHECK (limit_amount > 0 AND limit_amount <= 1000000000),
    alert_pct integer NOT NULL DEFAULT 80 CHECK (alert_pct BETWEEN 1 AND 100),
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (user_id, category, period),
    UNIQUE (id, user_id)
);

CREATE TABLE budget_alerts (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    budget_id uuid NOT NULL,
    period_start date NOT NULL,
    level text NOT NULL CHECK (level IN ('warning', 'over')),
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (budget_id, period_start, level),
    FOREIGN KEY (budget_id, user_id) REFERENCES budgets (id, user_id) ON DELETE CASCADE
);

CREATE TABLE outbox (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    user_id uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    kind text NOT NULL CHECK (kind ~ '^[a-z_]{3,30}$'),
    body text NOT NULL CHECK (char_length(body) BETWEEN 1 AND 3500),
    dedupe_key text CHECK (char_length(dedupe_key) <= 120),
    status text NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'sending', 'sent', 'failed')),
    attempts integer NOT NULL DEFAULT 0,
    lease_until timestamptz,
    available_at timestamptz NOT NULL DEFAULT now(),
    created_at timestamptz NOT NULL DEFAULT now(),
    sent_at timestamptz,
    UNIQUE (user_id, dedupe_key)
);
CREATE INDEX idx_outbox_claim ON outbox(status, available_at) WHERE status IN ('pending', 'sending');

CREATE TABLE inbound_dedupe (
    message_id text PRIMARY KEY CHECK (char_length(message_id) <= 200),
    seen_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE audit_log (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    at timestamptz NOT NULL DEFAULT now(),
    user_id uuid,
    event text NOT NULL CHECK (char_length(event) <= 60),
    meta jsonb NOT NULL DEFAULT '{}'::jsonb
);
CREATE INDEX idx_audit_log_at ON audit_log(at);

CREATE FUNCTION current_user_id() RETURNS uuid
    LANGUAGE sql STABLE
    AS $$ SELECT nullif(current_setting('app.user_id', true), '')::uuid $$;

ALTER TABLE users ENABLE ROW LEVEL SECURITY;
ALTER TABLE user_identities ENABLE ROW LEVEL SECURITY;
ALTER TABLE link_tokens ENABLE ROW LEVEL SECURITY;
ALTER TABLE sessions ENABLE ROW LEVEL SECURITY;
ALTER TABLE imports ENABLE ROW LEVEL SECURITY;
ALTER TABLE import_batches ENABLE ROW LEVEL SECURITY;
ALTER TABLE transactions ENABLE ROW LEVEL SECURITY;
ALTER TABLE budgets ENABLE ROW LEVEL SECURITY;
ALTER TABLE budget_alerts ENABLE ROW LEVEL SECURITY;
ALTER TABLE outbox ENABLE ROW LEVEL SECURITY;
ALTER TABLE inbound_dedupe ENABLE ROW LEVEL SECURITY;
ALTER TABLE audit_log ENABLE ROW LEVEL SECURITY;

CREATE POLICY users_self ON users FOR SELECT TO pp_api USING (id = current_user_id());
CREATE POLICY users_service ON users FOR ALL TO pp_worker USING (true) WITH CHECK (true);

CREATE POLICY imports_api ON imports FOR ALL TO pp_api
    USING (user_id = current_user_id()) WITH CHECK (user_id = current_user_id());
CREATE POLICY imports_service ON imports FOR ALL TO pp_worker USING (true) WITH CHECK (true);

CREATE POLICY import_batches_api ON import_batches FOR ALL TO pp_api
    USING (user_id = current_user_id()) WITH CHECK (user_id = current_user_id());
CREATE POLICY import_batches_service ON import_batches FOR ALL TO pp_worker USING (true) WITH CHECK (true);

CREATE POLICY transactions_tenant ON transactions FOR ALL TO pp_api, pp_worker
    USING (user_id = current_user_id()) WITH CHECK (user_id = current_user_id());

CREATE POLICY budgets_tenant ON budgets FOR ALL TO pp_worker
    USING (user_id = current_user_id()) WITH CHECK (user_id = current_user_id());
CREATE POLICY budget_alerts_tenant ON budget_alerts FOR ALL TO pp_worker
    USING (user_id = current_user_id()) WITH CHECK (user_id = current_user_id());

CREATE POLICY outbox_service ON outbox FOR ALL TO pp_worker USING (true) WITH CHECK (true);
CREATE POLICY inbound_dedupe_service ON inbound_dedupe FOR ALL TO pp_worker USING (true) WITH CHECK (true);
CREATE POLICY audit_insert ON audit_log FOR INSERT TO pp_api, pp_worker WITH CHECK (true);

REVOKE ALL ON ALL TABLES IN SCHEMA app FROM PUBLIC;
REVOKE ALL ON ALL FUNCTIONS IN SCHEMA app FROM PUBLIC;
GRANT USAGE ON SCHEMA app TO pp_api, pp_worker;

GRANT SELECT (id, status, weekly_summary, created_at, consent_at) ON users TO pp_api;
GRANT SELECT (id, wa_jid_enc, status, consent_version, consent_at, weekly_summary, pending_action,
              pending_action_expires, llm_used_on, llm_used_count, created_at) ON users TO pp_worker;
GRANT UPDATE (status, consent_version, consent_at, weekly_summary, pending_action, pending_action_expires,
              llm_used_on, llm_used_count) ON users TO pp_worker;

GRANT SELECT ON transactions TO pp_api;
GRANT SELECT, INSERT, UPDATE (balance) ON transactions TO pp_worker;

GRANT SELECT, INSERT, UPDATE ON imports TO pp_api;
GRANT SELECT, INSERT ON import_batches TO pp_api;
GRANT SELECT, INSERT, UPDATE ON imports TO pp_worker;
GRANT SELECT, UPDATE ON import_batches TO pp_worker;

GRANT SELECT, INSERT, UPDATE, DELETE ON budgets TO pp_worker;
GRANT SELECT, INSERT ON budget_alerts TO pp_worker;
GRANT SELECT, INSERT, UPDATE ON outbox TO pp_worker;
GRANT SELECT, INSERT ON inbound_dedupe TO pp_worker;
GRANT INSERT ON audit_log TO pp_api, pp_worker;

CREATE FUNCTION identify_user(p_hashes bytea[], p_jid_enc text, p_create boolean, p_max_users integer)
    RETURNS TABLE (user_id uuid, status text, created boolean, closed boolean)
    LANGUAGE plpgsql SECURITY DEFINER SET search_path = app, pg_catalog
AS $$
DECLARE
    v_user uuid;
    v_status text;
BEGIN
    IF p_hashes IS NULL OR cardinality(p_hashes) = 0 OR cardinality(p_hashes) > 4 THEN
        RAISE EXCEPTION 'invalid identity set';
    END IF;
    PERFORM pg_advisory_xact_lock(7001);

    SELECT ui.user_id INTO v_user FROM user_identities ui WHERE ui.wa_hash = ANY (p_hashes) LIMIT 1;
    IF FOUND THEN
        INSERT INTO user_identities (wa_hash, user_id)
            SELECT h, v_user FROM unnest(p_hashes) AS h ON CONFLICT (wa_hash) DO NOTHING;
        UPDATE users SET wa_jid_enc = p_jid_enc, last_seen_at = now() WHERE id = v_user
            RETURNING users.status INTO v_status;
        RETURN QUERY SELECT v_user, v_status, false, false;
        RETURN;
    END IF;

    IF NOT p_create OR (SELECT count(*) FROM users) >= p_max_users THEN
        RETURN QUERY SELECT NULL::uuid, NULL::text, false, true;
        RETURN;
    END IF;

    INSERT INTO users (wa_jid_enc, last_seen_at) VALUES (p_jid_enc, now()) RETURNING id INTO v_user;
    INSERT INTO user_identities (wa_hash, user_id) SELECT h, v_user FROM unnest(p_hashes) AS h
        ON CONFLICT (wa_hash) DO NOTHING;
    RETURN QUERY SELECT v_user, 'pending_consent'::text, true, false;
END;
$$;

CREATE FUNCTION issue_link(p_user uuid, p_hash bytea, p_ttl_seconds integer) RETURNS void
    LANGUAGE plpgsql SECURITY DEFINER SET search_path = app, pg_catalog
AS $$
BEGIN
    IF p_ttl_seconds < 60 OR p_ttl_seconds > 3600 THEN
        RAISE EXCEPTION 'invalid ttl';
    END IF;
    IF NOT EXISTS (SELECT 1 FROM users WHERE id = p_user AND status = 'active') THEN
        RAISE EXCEPTION 'user not active';
    END IF;
    DELETE FROM link_tokens WHERE user_id = p_user AND (used_at IS NOT NULL OR expires_at < now());
    DELETE FROM link_tokens WHERE token_hash IN (
        SELECT token_hash FROM link_tokens WHERE user_id = p_user ORDER BY created_at DESC OFFSET 4
    );
    INSERT INTO link_tokens (token_hash, user_id, expires_at)
        VALUES (p_hash, p_user, now() + make_interval(secs => p_ttl_seconds));
END;
$$;

CREATE FUNCTION exchange_link(p_link_hash bytea, p_session_hash bytea, p_session_ttl_seconds integer) RETURNS uuid
    LANGUAGE plpgsql SECURITY DEFINER SET search_path = app, pg_catalog
AS $$
DECLARE
    v_user uuid;
BEGIN
    IF p_session_ttl_seconds < 60 OR p_session_ttl_seconds > 7200 THEN
        RAISE EXCEPTION 'invalid ttl';
    END IF;
    UPDATE link_tokens SET used_at = now()
        WHERE token_hash = p_link_hash AND used_at IS NULL AND expires_at > now()
        RETURNING link_tokens.user_id INTO v_user;
    IF v_user IS NULL THEN
        RETURN NULL;
    END IF;
    IF NOT EXISTS (SELECT 1 FROM users WHERE id = v_user AND status = 'active') THEN
        RETURN NULL;
    END IF;
    INSERT INTO sessions (token_hash, user_id, expires_at)
        VALUES (p_session_hash, v_user, now() + make_interval(secs => p_session_ttl_seconds));
    RETURN v_user;
END;
$$;

CREATE FUNCTION resolve_session(p_hash bytea, p_ttl_seconds integer) RETURNS uuid
    LANGUAGE plpgsql SECURITY DEFINER SET search_path = app, pg_catalog
AS $$
DECLARE
    v_user uuid;
BEGIN
    IF p_ttl_seconds < 60 OR p_ttl_seconds > 7200 THEN
        RAISE EXCEPTION 'invalid ttl';
    END IF;
    SELECT s.user_id INTO v_user FROM sessions s JOIN users u ON u.id = s.user_id
        WHERE s.token_hash = p_hash AND s.expires_at > now() AND u.status = 'active';
    IF v_user IS NULL THEN
        RETURN NULL;
    END IF;
    UPDATE sessions SET expires_at = least(now() + make_interval(secs => p_ttl_seconds), created_at + interval '6 hours')
        WHERE token_hash = p_hash
        AND expires_at < least(now() + make_interval(secs => p_ttl_seconds), created_at + interval '6 hours') - interval '30 seconds';
    RETURN v_user;
END;
$$;

CREATE FUNCTION delete_current_user() RETURNS boolean
    LANGUAGE plpgsql SECURITY DEFINER SET search_path = app, pg_catalog
AS $$
DECLARE
    v_user uuid := current_user_id();
BEGIN
    IF v_user IS NULL THEN
        RETURN false;
    END IF;
    DELETE FROM users WHERE id = v_user;
    RETURN FOUND;
END;
$$;

CREATE FUNCTION list_users_for(p_kind text) RETURNS TABLE (user_id uuid)
    LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = app, pg_catalog
AS $$
BEGIN
    IF p_kind = 'weekly' THEN
        RETURN QUERY SELECT u.id FROM users u WHERE u.status = 'active' AND u.weekly_summary;
    ELSIF p_kind = 'budgets' THEN
        RETURN QUERY SELECT DISTINCT b.user_id FROM budgets b JOIN users u ON u.id = b.user_id WHERE u.status = 'active';
    ELSE
        RAISE EXCEPTION 'unknown kind';
    END IF;
END;
$$;

CREATE FUNCTION purge_expired() RETURNS void
    LANGUAGE plpgsql SECURITY DEFINER SET search_path = app, pg_catalog
AS $$
BEGIN
    DELETE FROM link_tokens WHERE expires_at < now() - interval '1 day';
    DELETE FROM sessions WHERE expires_at < now();
    DELETE FROM inbound_dedupe WHERE seen_at < now() - interval '2 days';
    DELETE FROM audit_log WHERE at < now() - interval '90 days';
    DELETE FROM outbox WHERE status = 'sent' AND sent_at < now() - interval '7 days';
    DELETE FROM outbox WHERE status = 'failed' AND created_at < now() - interval '30 days';
    DELETE FROM imports WHERE status IN ('done', 'failed') AND completed_at < now() - interval '30 days';
    UPDATE import_batches SET payload = NULL WHERE status IN ('done', 'failed') AND payload IS NOT NULL;
    UPDATE users SET pending_action = NULL, pending_action_expires = NULL
        WHERE pending_action IS NOT NULL AND pending_action_expires < now();
    DELETE FROM users WHERE status = 'pending_consent' AND created_at < now() - interval '7 days';
    DELETE FROM users WHERE last_seen_at < now() - interval '365 days';
    UPDATE imports SET status = 'closed', updated_at = now() WHERE status = 'open' AND updated_at < now() - interval '2 hours';
END;
$$;

REVOKE ALL ON FUNCTION identify_user(bytea[], text, boolean, integer) FROM PUBLIC;
REVOKE ALL ON FUNCTION issue_link(uuid, bytea, integer) FROM PUBLIC;
REVOKE ALL ON FUNCTION exchange_link(bytea, bytea, integer) FROM PUBLIC;
REVOKE ALL ON FUNCTION resolve_session(bytea, integer) FROM PUBLIC;
REVOKE ALL ON FUNCTION delete_current_user() FROM PUBLIC;
REVOKE ALL ON FUNCTION list_users_for(text) FROM PUBLIC;
REVOKE ALL ON FUNCTION purge_expired() FROM PUBLIC;
REVOKE ALL ON FUNCTION current_user_id() FROM PUBLIC;

GRANT EXECUTE ON FUNCTION current_user_id() TO pp_api, pp_worker;
GRANT EXECUTE ON FUNCTION exchange_link(bytea, bytea, integer) TO pp_api;
GRANT EXECUTE ON FUNCTION resolve_session(bytea, integer) TO pp_api;
GRANT EXECUTE ON FUNCTION delete_current_user() TO pp_api, pp_worker;
GRANT EXECUTE ON FUNCTION identify_user(bytea[], text, boolean, integer) TO pp_worker;
GRANT EXECUTE ON FUNCTION issue_link(uuid, bytea, integer) TO pp_worker;
GRANT EXECUTE ON FUNCTION list_users_for(text) TO pp_worker;
GRANT EXECUTE ON FUNCTION purge_expired() TO pp_worker;

-- @consolidated-schema-upgrade-point

CREATE EXTENSION IF NOT EXISTS pgcrypto WITH SCHEMA app;

DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'pp_query') THEN
        CREATE ROLE pp_query NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS;
    END IF;
END
$$;

-- ---------------------------------------------------------------------------
-- Signed RLS context
-- ---------------------------------------------------------------------------

CREATE TABLE IF NOT EXISTS app.context_key (
    singleton boolean PRIMARY KEY DEFAULT true CHECK (singleton),
    key bytea NOT NULL CHECK (octet_length(key) = 32)
);
ALTER TABLE app.context_key ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON TABLE app.context_key FROM PUBLIC, pp_api, pp_worker, pp_query;

CREATE OR REPLACE FUNCTION app.set_user_context(p_user_id uuid, p_signature text)
    RETURNS void
    LANGUAGE plpgsql SECURITY DEFINER SET search_path = app, pg_catalog, public
AS $$
DECLARE
    v_expected text;
BEGIN
    IF p_user_id IS NULL THEN
        PERFORM set_config('app.user_id', '', true);
        PERFORM set_config('app.user_sig', '', true);
        RETURN;
    END IF;

    IF p_signature IS NULL OR p_signature !~ '^[0-9a-f]{64}$' THEN
        RAISE EXCEPTION 'invalid user context signature' USING ERRCODE = 'check_violation';
    END IF;

    SELECT encode(hmac(convert_to(p_user_id::text, 'UTF8'), key, 'sha256'), 'hex')
      INTO v_expected FROM context_key WHERE singleton;

    IF v_expected IS NULL OR v_expected <> p_signature THEN
        RAISE EXCEPTION 'user context signature mismatch' USING ERRCODE = 'check_violation';
    END IF;

    PERFORM set_config('app.user_id', p_user_id::text, true);
    PERFORM set_config('app.user_sig', p_signature, true);
END;
$$;

CREATE OR REPLACE FUNCTION app.current_user_id() RETURNS uuid
    LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = app, pg_catalog, public
AS $$
DECLARE
    v_uid text := nullif(current_setting('app.user_id', true), '');
    v_sig text := nullif(current_setting('app.user_sig', true), '');
    v_expected text;
BEGIN
    IF v_uid IS NULL OR v_uid !~ '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'
       OR v_sig IS NULL OR v_sig !~ '^[0-9a-f]{64}$' THEN
        RETURN NULL;
    END IF;

    SELECT encode(hmac(convert_to(v_uid::uuid::text, 'UTF8'), key, 'sha256'), 'hex')
      INTO v_expected FROM context_key WHERE singleton;

    IF v_expected IS NULL OR v_expected <> v_sig THEN
        RETURN NULL;
    END IF;
    RETURN v_uid::uuid;
END;
$$;

REVOKE ALL ON FUNCTION app.set_user_context(uuid, text) FROM PUBLIC;
REVOKE ALL ON FUNCTION app.current_user_id() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION app.set_user_context(uuid, text) TO pp_api, pp_worker;
GRANT EXECUTE ON FUNCTION app.current_user_id() TO pp_api, pp_worker, pp_query;

-- ---------------------------------------------------------------------------
-- Read-only role for AI-written SQL
-- ---------------------------------------------------------------------------

GRANT pp_query TO pp_api, pp_worker;
GRANT USAGE ON SCHEMA app TO pp_query;
GRANT SELECT ON TABLE app.transactions TO pp_query;
GRANT SELECT ON TABLE app.budgets TO pp_query;

DROP POLICY IF EXISTS transactions_query ON app.transactions;
CREATE POLICY transactions_query ON app.transactions FOR SELECT TO pp_query
    USING (user_id = app.current_user_id());
DROP POLICY IF EXISTS budgets_query ON app.budgets;
CREATE POLICY budgets_query ON app.budgets FOR SELECT TO pp_query
    USING (user_id = app.current_user_id());

-- Imports upsert full transaction rows, so the worker needs UPDATE on every
-- column (0001 only allowed balance updates). RLS still confines it to the
-- signed current user's rows.
GRANT SELECT, INSERT, UPDATE ON TABLE app.transactions TO pp_worker;

-- The public/core services write only their own user's rows.
DROP POLICY IF EXISTS budgets_api ON app.budgets;
CREATE POLICY budgets_api ON app.budgets FOR ALL TO pp_api
    USING (user_id = app.current_user_id()) WITH CHECK (user_id = app.current_user_id());
DROP POLICY IF EXISTS budget_alerts_api ON app.budget_alerts;
CREATE POLICY budget_alerts_api ON app.budget_alerts FOR ALL TO pp_api
    USING (user_id = app.current_user_id()) WITH CHECK (user_id = app.current_user_id());
GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE app.budgets TO pp_api;
GRANT SELECT, INSERT ON TABLE app.budget_alerts TO pp_api;

-- ---------------------------------------------------------------------------
-- User extras: per-user PIN, ingest stamp and pending command
-- ---------------------------------------------------------------------------

ALTER TABLE app.users ADD COLUMN IF NOT EXISTS pin_hash text;
ALTER TABLE app.users ADD COLUMN IF NOT EXISTS last_ingest_at timestamptz;
ALTER TABLE app.users ADD COLUMN IF NOT EXISTS pending_command text;
ALTER TABLE app.users ADD COLUMN IF NOT EXISTS pin_verified_until timestamptz;
ALTER TABLE app.users ADD COLUMN IF NOT EXISTS pin_failed_count integer NOT NULL DEFAULT 0;
ALTER TABLE app.users ADD COLUMN IF NOT EXISTS pin_locked_until timestamptz;

ALTER TABLE app.users DROP CONSTRAINT IF EXISTS users_status_check;
ALTER TABLE app.users ADD CONSTRAINT users_status_check
    CHECK (status IN ('pending', 'pending_consent', 'active'));
ALTER TABLE app.users DROP CONSTRAINT IF EXISTS users_pending_action_check;
ALTER TABLE app.users ADD CONSTRAINT users_pending_action_check
    CHECK (pending_action IN ('delete', 'pin'));

GRANT SELECT (id, wa_jid_enc, status, consent_version, consent_at, weekly_summary,
              pending_action, pending_action_expires, pending_command, pin_hash,
              pin_verified_until, pin_failed_count, pin_locked_until, llm_used_on,
              llm_used_count, last_ingest_at, created_at, last_seen_at) ON TABLE app.users TO pp_worker;
GRANT UPDATE (status, consent_version, consent_at, weekly_summary, pending_action,
              pending_action_expires, pending_command, pin_hash, pin_verified_until,
              pin_failed_count, pin_locked_until, last_ingest_at,
              last_seen_at) ON TABLE app.users TO pp_worker;

-- ---------------------------------------------------------------------------
-- Invite gate
-- ---------------------------------------------------------------------------

CREATE TABLE IF NOT EXISTS app.join_codes (
    code_hash bytea PRIMARY KEY CHECK (octet_length(code_hash) = 32),
    label text CHECK (char_length(label) <= 60),
    max_uses integer NOT NULL DEFAULT 1 CHECK (max_uses BETWEEN 1 AND 1000),
    uses integer NOT NULL DEFAULT 0 CHECK (uses >= 0),
    expires_at timestamptz NOT NULL,
    used_at timestamptz,
    created_at timestamptz NOT NULL DEFAULT now(),
    CHECK (uses <= max_uses)
);
ALTER TABLE app.join_codes ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON TABLE app.join_codes FROM PUBLIC;
DROP POLICY IF EXISTS join_codes_service ON app.join_codes;
CREATE POLICY join_codes_service ON app.join_codes FOR ALL TO pp_worker
    USING (true) WITH CHECK (true);
GRANT SELECT, INSERT, UPDATE ON TABLE app.join_codes TO pp_worker;

CREATE OR REPLACE FUNCTION app.consume_join_code(p_code text)
    RETURNS boolean
    LANGUAGE plpgsql SECURITY DEFINER SET search_path = app, pg_catalog, public
AS $$
DECLARE
    v_ok boolean := false;
BEGIN
    IF p_code IS NULL OR char_length(p_code) < 8 OR char_length(p_code) > 128 THEN
        RETURN false;
    END IF;
    UPDATE join_codes
       SET uses = uses + 1,
           used_at = CASE WHEN uses + 1 >= max_uses THEN now() ELSE used_at END
     WHERE code_hash = digest(p_code, 'sha256')
       AND used_at IS NULL
       AND expires_at > now()
       AND uses < max_uses
    RETURNING true INTO v_ok;
    RETURN coalesce(v_ok, false);
END;
$$;
REVOKE ALL ON FUNCTION app.consume_join_code(text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION app.consume_join_code(text) TO pp_worker;

-- Atomic per-user daily AI quota.  The counter lives on the user row so it
-- survives restarts and cannot be bypassed by calling the API from two hosts.
CREATE OR REPLACE FUNCTION app.consume_llm_quota(p_user uuid, p_limit integer)
    RETURNS boolean
    LANGUAGE plpgsql SECURITY DEFINER SET search_path = app, pg_catalog, public
AS $$
DECLARE
    v_ok boolean := false;
BEGIN
    IF p_limit < 1 OR p_limit > 10000 THEN
        RAISE EXCEPTION 'invalid llm limit';
    END IF;
    IF p_user IS NULL OR p_user IS DISTINCT FROM app.current_user_id() THEN
        RAISE EXCEPTION 'user context mismatch' USING ERRCODE = 'check_violation';
    END IF;
    UPDATE users
       SET llm_used_on = current_date,
           llm_used_count = CASE WHEN llm_used_on = current_date THEN llm_used_count + 1 ELSE 1 END
     WHERE id = p_user
       AND (llm_used_on IS DISTINCT FROM current_date OR llm_used_count < p_limit)
    RETURNING true INTO v_ok;
    RETURN coalesce(v_ok, false);
END;
$$;
REVOKE ALL ON FUNCTION app.consume_llm_quota(uuid, integer) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION app.consume_llm_quota(uuid, integer) TO pp_worker;

-- PIN verification keeps its counter in the database so retries cannot be
-- bypassed by restarting the service or by sending messages from two hosts.
CREATE OR REPLACE FUNCTION app.pin_attempt(
    p_user uuid, p_success boolean, p_lock_seconds integer
) RETURNS boolean
    LANGUAGE plpgsql SECURITY DEFINER SET search_path = app, pg_catalog, public
AS $$
DECLARE
    v_locked timestamptz;
    v_failed integer;
BEGIN
    IF p_user IS NULL OR p_user IS DISTINCT FROM app.current_user_id() THEN
        RAISE EXCEPTION 'user context mismatch' USING ERRCODE = 'check_violation';
    END IF;
    SELECT pin_locked_until, pin_failed_count INTO v_locked, v_failed
      FROM users WHERE id = p_user FOR UPDATE;
    IF NOT FOUND THEN
        RETURN false;
    END IF;
    IF v_locked IS NOT NULL AND v_locked > now() THEN
        RETURN false;
    END IF;
    IF p_success THEN
        UPDATE users
           SET pin_failed_count = 0, pin_locked_until = NULL,
               pin_verified_until = now() + make_interval(secs => 900)
         WHERE id = p_user;
        RETURN true;
    END IF;
    v_failed := coalesce(v_failed, 0) + 1;
    UPDATE users
       SET pin_failed_count = v_failed,
           pin_locked_until = CASE WHEN v_failed >= 5
                                   THEN now() + make_interval(secs => greatest(p_lock_seconds, 60))
                                   ELSE NULL END,
           pin_verified_until = NULL
     WHERE id = p_user;
    RETURN false;
END;
$$;
REVOKE ALL ON FUNCTION app.pin_attempt(uuid, boolean, integer) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION app.pin_attempt(uuid, boolean, integer) TO pp_worker;

-- ---------------------------------------------------------------------------
-- Link tokens gain a purpose: the upload page never gets a dashboard session
-- ---------------------------------------------------------------------------

ALTER TABLE app.link_tokens
    ADD COLUMN IF NOT EXISTS purpose text NOT NULL DEFAULT 'upload'
        CHECK (purpose IN ('upload', 'dashboard'));

CREATE OR REPLACE FUNCTION app.issue_upload_token(
    p_user uuid, p_hash bytea, p_ttl_seconds integer, p_purpose text
) RETURNS void
    LANGUAGE plpgsql SECURITY DEFINER SET search_path = app, pg_catalog, public
AS $$
BEGIN
    IF p_ttl_seconds < 60 OR p_ttl_seconds > 3600 THEN
        RAISE EXCEPTION 'invalid ttl';
    END IF;
    IF p_purpose NOT IN ('upload', 'dashboard') THEN
        RAISE EXCEPTION 'invalid purpose';
    END IF;
    IF p_user IS NULL OR p_user IS DISTINCT FROM app.current_user_id() THEN
        RAISE EXCEPTION 'user context mismatch' USING ERRCODE = 'check_violation';
    END IF;
    IF NOT EXISTS (SELECT 1 FROM users WHERE id = p_user AND status = 'active') THEN
        RAISE EXCEPTION 'user not active';
    END IF;
    DELETE FROM link_tokens
     WHERE user_id = p_user AND (used_at IS NOT NULL OR expires_at < now());
    DELETE FROM link_tokens
     WHERE token_hash IN (
         SELECT token_hash FROM link_tokens WHERE user_id = p_user ORDER BY created_at DESC OFFSET 4
     );
    INSERT INTO link_tokens (token_hash, user_id, expires_at, purpose)
         VALUES (p_hash, p_user, now() + make_interval(secs => p_ttl_seconds), p_purpose)
    ON CONFLICT (token_hash) DO UPDATE
        SET user_id = excluded.user_id,
            expires_at = excluded.expires_at,
            purpose = excluded.purpose,
            used_at = NULL;
END;
$$;

CREATE OR REPLACE FUNCTION app.check_upload_token(p_hash bytea, p_purpose text)
    RETURNS boolean
    LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = app, pg_catalog, public
AS $$
BEGIN
    RETURN EXISTS (
        SELECT 1 FROM link_tokens
         WHERE token_hash = p_hash AND purpose = p_purpose
           AND used_at IS NULL AND expires_at > now()
    );
END;
$$;

CREATE OR REPLACE FUNCTION app.resolve_upload_token(p_hash bytea, p_purpose text)
    RETURNS uuid
    LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = app, pg_catalog, public
AS $$
DECLARE
    v_user uuid;
BEGIN
    SELECT lt.user_id INTO v_user
      FROM link_tokens lt JOIN users u ON u.id = lt.user_id
     WHERE lt.token_hash = p_hash AND lt.purpose = p_purpose
       AND lt.used_at IS NULL AND lt.expires_at > now()
       AND u.status = 'active';
    RETURN v_user;
END;
$$;

CREATE OR REPLACE FUNCTION app.consume_upload_token(p_hash bytea, p_purpose text)
    RETURNS boolean
    LANGUAGE plpgsql SECURITY DEFINER SET search_path = app, pg_catalog, public
AS $$
DECLARE
    v_ok boolean := false;
BEGIN
    UPDATE link_tokens
       SET used_at = now()
     WHERE token_hash = p_hash AND purpose = p_purpose
       AND used_at IS NULL AND expires_at > now()
    RETURNING true INTO v_ok;
    RETURN coalesce(v_ok, false);
END;
$$;

-- A dashboard session must never be minted from the upload token in the URL.
CREATE OR REPLACE FUNCTION app.exchange_link(
    p_link_hash bytea, p_session_hash bytea, p_session_ttl_seconds integer
) RETURNS uuid
    LANGUAGE plpgsql SECURITY DEFINER SET search_path = app, pg_catalog, public
AS $$
DECLARE
    v_user uuid;
BEGIN
    IF p_session_ttl_seconds < 60 OR p_session_ttl_seconds > 7200 THEN
        RAISE EXCEPTION 'invalid ttl';
    END IF;
    UPDATE link_tokens SET used_at = now()
        WHERE token_hash = p_link_hash AND purpose = 'dashboard'
          AND used_at IS NULL AND expires_at > now()
        RETURNING user_id INTO v_user;
    IF v_user IS NULL THEN
        RETURN NULL;
    END IF;
    IF NOT EXISTS (SELECT 1 FROM users WHERE id = v_user AND status = 'active') THEN
        RETURN NULL;
    END IF;
    INSERT INTO sessions (token_hash, user_id, expires_at)
         VALUES (p_session_hash, v_user, now() + make_interval(secs => p_session_ttl_seconds));
    RETURN v_user;
END;
$$;

REVOKE ALL ON FUNCTION app.issue_upload_token(uuid, bytea, integer, text) FROM PUBLIC;
REVOKE ALL ON FUNCTION app.check_upload_token(bytea, text) FROM PUBLIC;
REVOKE ALL ON FUNCTION app.exchange_link(bytea, bytea, integer) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION app.exchange_link(bytea, bytea, integer) TO pp_api;
REVOKE ALL ON FUNCTION app.resolve_upload_token(bytea, text) FROM PUBLIC;
REVOKE ALL ON FUNCTION app.consume_upload_token(bytea, text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION app.issue_upload_token(uuid, bytea, integer, text) TO pp_api, pp_worker;
GRANT EXECUTE ON FUNCTION app.check_upload_token(bytea, text) TO pp_api;
GRANT EXECUTE ON FUNCTION app.resolve_upload_token(bytea, text) TO pp_api;
GRANT EXECUTE ON FUNCTION app.consume_upload_token(bytea, text) TO pp_api;

-- ---------------------------------------------------------------------------
-- Imports gain file-level tracking.  The existing imports table is reused.
-- ---------------------------------------------------------------------------

ALTER TABLE app.imports ADD COLUMN IF NOT EXISTS file_hash bytea;
ALTER TABLE app.imports ADD COLUMN IF NOT EXISTS file_name text CHECK (char_length(file_name) <= 200);
ALTER TABLE app.imports ADD COLUMN IF NOT EXISTS bytes_total bigint NOT NULL DEFAULT 0 CHECK (bytes_total >= 0);
ALTER TABLE app.imports ADD COLUMN IF NOT EXISTS bytes_done bigint NOT NULL DEFAULT 0 CHECK (bytes_done >= 0);
ALTER TABLE app.imports ADD COLUMN IF NOT EXISTS error text;
ALTER TABLE app.import_batches ADD COLUMN IF NOT EXISTS error text;

ALTER TABLE app.imports DROP CONSTRAINT IF EXISTS imports_status_check;
ALTER TABLE app.imports ADD CONSTRAINT imports_status_check
    CHECK (status IN ('open', 'closed', 'queued', 'running', 'done', 'failed'));

CREATE UNIQUE INDEX IF NOT EXISTS imports_user_file_hash
    ON app.imports (user_id, file_hash) WHERE file_hash IS NOT NULL;

-- A composite key lets anomaly rows reference (id, user_id) without bypassing RLS.
DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
         WHERE conname = 'transactions_id_user_key'
           AND conrelid = 'app.transactions'::regclass
    ) THEN
        ALTER TABLE app.transactions ADD CONSTRAINT transactions_id_user_key UNIQUE (id, user_id);
    END IF;
END
$$;

-- ---------------------------------------------------------------------------
-- Per-user anomaly state
-- ---------------------------------------------------------------------------

CREATE TABLE IF NOT EXISTS app.anomaly_baselines (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id uuid NOT NULL REFERENCES app.users(id) ON DELETE CASCADE,
    merchant_category text NOT NULL CHECK (merchant_category ~ '^[a-z]{3,20}$'),
    mean_amount numeric(14, 2) NOT NULL CHECK (mean_amount >= 0),
    std_amount numeric(14, 2) NOT NULL DEFAULT 0 CHECK (std_amount >= 0),
    median_amount numeric(14, 2) NOT NULL CHECK (median_amount >= 0),
    mad_amount numeric(14, 2) NOT NULL DEFAULT 0 CHECK (mad_amount >= 0),
    sample_size integer NOT NULL CHECK (sample_size > 0),
    computed_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (user_id, merchant_category)
);
ALTER TABLE app.anomaly_baselines ENABLE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS anomaly_baselines_tenant ON app.anomaly_baselines;
CREATE POLICY anomaly_baselines_tenant ON app.anomaly_baselines FOR ALL TO pp_worker
    USING (user_id = app.current_user_id()) WITH CHECK (user_id = app.current_user_id());
DROP POLICY IF EXISTS anomaly_baselines_api ON app.anomaly_baselines;
CREATE POLICY anomaly_baselines_api ON app.anomaly_baselines FOR SELECT TO pp_api
    USING (user_id = app.current_user_id());
REVOKE ALL ON TABLE app.anomaly_baselines FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE app.anomaly_baselines TO pp_worker;
GRANT SELECT ON TABLE app.anomaly_baselines TO pp_api;

CREATE TABLE IF NOT EXISTS app.anomalies (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id uuid NOT NULL REFERENCES app.users(id) ON DELETE CASCADE,
    tx_id uuid NOT NULL,
    model text NOT NULL CHECK (char_length(model) BETWEEN 1 AND 40),
    score numeric(12, 6) NOT NULL,
    reasons jsonb NOT NULL DEFAULT '[]'::jsonb,
    amount numeric(14, 2) NOT NULL CHECK (amount > 0),
    recipient text NOT NULL CHECK (char_length(recipient) <= 120),
    merchant_category text NOT NULL CHECK (merchant_category ~ '^[a-z]{3,20}$'),
    occurred_at timestamptz NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (user_id, tx_id, model),
    FOREIGN KEY (tx_id, user_id) REFERENCES app.transactions (id, user_id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS anomalies_user_created ON app.anomalies(user_id, created_at DESC);
ALTER TABLE app.anomalies ENABLE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS anomalies_tenant ON app.anomalies;
CREATE POLICY anomalies_tenant ON app.anomalies FOR ALL TO pp_worker
    USING (user_id = app.current_user_id()) WITH CHECK (user_id = app.current_user_id());
DROP POLICY IF EXISTS anomalies_api ON app.anomalies;
CREATE POLICY anomalies_api ON app.anomalies FOR SELECT TO pp_api
    USING (user_id = app.current_user_id());
REVOKE ALL ON TABLE app.anomalies FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE app.anomalies TO pp_worker;
GRANT SELECT ON TABLE app.anomalies TO pp_api;

-- ---------------------------------------------------------------------------
-- Outbox claim/ack helpers used only by the internal core API
-- ---------------------------------------------------------------------------

CREATE OR REPLACE FUNCTION app.claim_outbox(p_limit integer)
    RETURNS TABLE (id bigint, user_id uuid, body text)
    LANGUAGE plpgsql SECURITY DEFINER SET search_path = app, pg_catalog, public
AS $$
DECLARE
    v_limit integer := least(greatest(coalesce(p_limit, 1), 1), 100);
BEGIN
    RETURN QUERY
    WITH picked AS (
        SELECT o.id, o.user_id, o.body
          FROM outbox o
         WHERE o.status IN ('pending', 'sending')
           AND o.available_at <= now()
           AND (o.lease_until IS NULL OR o.lease_until < now())
         ORDER BY o.available_at, o.id
         LIMIT v_limit
         FOR UPDATE SKIP LOCKED
    ), updated AS (
        UPDATE outbox o
           SET status = 'sending',
               attempts = o.attempts + 1,
               lease_until = now() + interval '60 seconds'
          FROM picked p
         WHERE o.id = p.id
        RETURNING o.id, o.user_id, o.body
    )
    SELECT updated.id, updated.user_id, updated.body FROM updated;
END;
$$;

CREATE OR REPLACE FUNCTION app.ack_outbox(p_id bigint, p_delivered boolean)
    RETURNS boolean
    LANGUAGE plpgsql SECURITY DEFINER SET search_path = app, pg_catalog, public
AS $$
DECLARE
    v_attempts integer;
BEGIN
    SELECT attempts INTO v_attempts FROM outbox WHERE id = p_id;
    IF v_attempts IS NULL THEN
        RETURN false;
    END IF;
    IF p_delivered THEN
        UPDATE outbox SET status = 'sent', sent_at = now(), lease_until = NULL WHERE id = p_id;
    ELSIF v_attempts >= 5 THEN
        UPDATE outbox SET status = 'failed', lease_until = NULL WHERE id = p_id;
    ELSE
        UPDATE outbox
           SET status = 'pending',
               lease_until = NULL,
               available_at = now() + make_interval(secs => 30 * v_attempts)
         WHERE id = p_id;
    END IF;
    RETURN true;
END;
$$;

CREATE OR REPLACE FUNCTION app.enqueue_outbox(
    p_user uuid, p_kind text, p_body text, p_dedupe_key text, p_available_at timestamptz
) RETURNS boolean
    LANGUAGE plpgsql SECURITY DEFINER SET search_path = app, pg_catalog, public
AS $$
BEGIN
    IF p_user IS NULL OR p_user IS DISTINCT FROM app.current_user_id() THEN
        RAISE EXCEPTION 'user context mismatch' USING ERRCODE = 'check_violation';
    END IF;
    INSERT INTO outbox (user_id, kind, body, dedupe_key, available_at)
         VALUES (p_user, p_kind, p_body, p_dedupe_key,
                 coalesce(p_available_at, now()))
    ON CONFLICT (user_id, dedupe_key) DO NOTHING;
    RETURN FOUND;
END;
$$;

REVOKE ALL ON FUNCTION app.claim_outbox(integer) FROM PUBLIC;
REVOKE ALL ON FUNCTION app.ack_outbox(bigint, boolean) FROM PUBLIC;
REVOKE ALL ON FUNCTION app.enqueue_outbox(uuid, text, text, text, timestamptz) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION app.claim_outbox(integer) TO pp_worker;
GRANT EXECUTE ON FUNCTION app.ack_outbox(bigint, boolean) TO pp_worker;
GRANT EXECUTE ON FUNCTION app.enqueue_outbox(uuid, text, text, text, timestamptz) TO pp_worker;

-- Keep the legacy "pending_consent" status working while new signups use "pending".
CREATE OR REPLACE FUNCTION app.identify_user(
    p_hashes bytea[], p_jid_enc text, p_create boolean, p_max_users integer
) RETURNS TABLE (user_id uuid, status text, created boolean, closed boolean)
    LANGUAGE plpgsql SECURITY DEFINER SET search_path = app, pg_catalog, public
AS $$
DECLARE
    v_user uuid;
    v_status text;
BEGIN
    IF p_hashes IS NULL OR cardinality(p_hashes) = 0 OR cardinality(p_hashes) > 4 THEN
        RAISE EXCEPTION 'invalid identity set';
    END IF;
    PERFORM pg_advisory_xact_lock(7001);

    SELECT ui.user_id INTO v_user FROM user_identities ui WHERE ui.wa_hash = ANY (p_hashes) LIMIT 1;
    IF FOUND THEN
        INSERT INTO user_identities (wa_hash, user_id)
            SELECT h, v_user FROM unnest(p_hashes) AS h ON CONFLICT (wa_hash) DO NOTHING;
        UPDATE users SET wa_jid_enc = p_jid_enc, last_seen_at = now() WHERE id = v_user
            RETURNING users.status INTO v_status;
        RETURN QUERY SELECT v_user, v_status, false, false;
        RETURN;
    END IF;

    IF NOT p_create OR (SELECT count(*) FROM users) >= p_max_users THEN
        RETURN QUERY SELECT NULL::uuid, NULL::text, false, true;
        RETURN;
    END IF;

    INSERT INTO users (wa_jid_enc, last_seen_at, status)
         VALUES (p_jid_enc, now(), 'pending') RETURNING id INTO v_user;
    INSERT INTO user_identities (wa_hash, user_id)
        SELECT h, v_user FROM unnest(p_hashes) AS h ON CONFLICT (wa_hash) DO NOTHING;
    RETURN QUERY SELECT v_user, 'pending'::text, true, false;
END;
$$;

CREATE OR REPLACE FUNCTION app.purge_expired() RETURNS void
    LANGUAGE plpgsql SECURITY DEFINER SET search_path = app, pg_catalog, public
AS $$
BEGIN
    DELETE FROM link_tokens WHERE expires_at < now() - interval '1 day';
    DELETE FROM sessions WHERE expires_at < now();
    DELETE FROM inbound_dedupe WHERE seen_at < now() - interval '2 days';
    DELETE FROM audit_log WHERE at < now() - interval '90 days';
    DELETE FROM outbox WHERE status = 'sent' AND sent_at < now() - interval '7 days';
    DELETE FROM outbox WHERE status = 'failed' AND created_at < now() - interval '30 days';
    DELETE FROM imports WHERE status IN ('done', 'failed') AND completed_at < now() - interval '30 days';
    UPDATE import_batches SET payload = NULL WHERE status IN ('done', 'failed') AND payload IS NOT NULL;
    UPDATE users SET pending_action = NULL, pending_action_expires = NULL
     WHERE pending_action IS NOT NULL AND pending_action_expires < now();
    DELETE FROM users WHERE status IN ('pending', 'pending_consent') AND created_at < now() - interval '7 days';
    DELETE FROM users WHERE last_seen_at < now() - interval '365 days';
    UPDATE imports SET status = 'closed', updated_at = now()
     WHERE status = 'open' AND updated_at < now() - interval '2 hours';
    DELETE FROM join_codes WHERE expires_at < now() - interval '1 day';
END;
$$;
