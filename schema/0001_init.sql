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
