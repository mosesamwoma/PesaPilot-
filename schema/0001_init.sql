CREATE TABLE IF NOT EXISTS context_key (
    singleton boolean PRIMARY KEY DEFAULT true CHECK (singleton),
    key bytea NOT NULL CHECK (octet_length(key) = 32)
);

CREATE TABLE IF NOT EXISTS users (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    wa_jid_enc text NOT NULL CHECK (char_length(wa_jid_enc) <= 400),
    status text NOT NULL DEFAULT 'pending_consent' CHECK (status IN ('pending_consent', 'active')),
    consent_version text CHECK (char_length(consent_version) <= 60),
    consent_at timestamptz,
    weekly_summary boolean NOT NULL DEFAULT false,
    monthly_summary boolean NOT NULL DEFAULT false,
    pin_hash text CHECK (char_length(pin_hash) <= 300),
    pin_verified_until timestamptz,
    pin_failed_count integer NOT NULL DEFAULT 0 CHECK (pin_failed_count >= 0),
    pin_locked_until timestamptz,
    pending_command text CHECK (char_length(pending_command) <= 700),
    pending_command_expires timestamptz,
    pending_action text CHECK (pending_action IN ('delete')),
    pending_action_expires timestamptz,
    import_sealed_at timestamptz,
    last_ingest_at timestamptz,
    llm_used_on date,
    llm_used_count integer NOT NULL DEFAULT 0 CHECK (llm_used_count >= 0),
    created_at timestamptz NOT NULL DEFAULT now(),
    last_seen_at timestamptz
);
ALTER TABLE users ADD COLUMN IF NOT EXISTS daily_summary boolean NOT NULL DEFAULT true;
ALTER TABLE users ALTER COLUMN daily_summary SET DEFAULT true;
ALTER TABLE users ADD COLUMN IF NOT EXISTS private_summaries boolean NOT NULL DEFAULT false;
ALTER TABLE users ADD COLUMN IF NOT EXISTS reminders boolean NOT NULL DEFAULT true;
ALTER TABLE users ADD COLUMN IF NOT EXISTS business_mode boolean NOT NULL DEFAULT false;
ALTER TABLE users ADD COLUMN IF NOT EXISTS voice_notes boolean NOT NULL DEFAULT false;
ALTER TABLE users ADD COLUMN IF NOT EXISTS is_admin boolean NOT NULL DEFAULT false;
ALTER TABLE users ADD COLUMN IF NOT EXISTS note text CHECK (char_length(note) <= 60);
CREATE INDEX IF NOT EXISTS idx_users_status_created ON users(status, created_at);

CREATE TABLE IF NOT EXISTS user_identities (
    wa_hash bytea PRIMARY KEY CHECK (octet_length(wa_hash) = 32),
    user_id uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS idx_user_identities_user ON user_identities(user_id);

CREATE TABLE IF NOT EXISTS link_tokens (
    token_hash bytea PRIMARY KEY CHECK (octet_length(token_hash) = 32),
    user_id uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    purpose text NOT NULL CHECK (purpose IN ('upload', 'dashboard')),
    expires_at timestamptz NOT NULL,
    used_at timestamptz,
    created_at timestamptz NOT NULL DEFAULT now()
);
ALTER TABLE link_tokens DROP CONSTRAINT IF EXISTS link_tokens_purpose_check;
DELETE FROM link_tokens WHERE purpose NOT IN ('upload', 'dashboard');
ALTER TABLE link_tokens ADD CONSTRAINT link_tokens_purpose_check CHECK (purpose IN ('upload', 'dashboard'));
CREATE INDEX IF NOT EXISTS idx_link_tokens_user ON link_tokens(user_id);

CREATE TABLE IF NOT EXISTS sessions (
    token_hash bytea PRIMARY KEY CHECK (octet_length(token_hash) = 32),
    user_id uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    expires_at timestamptz NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_sessions_user ON sessions(user_id);

CREATE TABLE IF NOT EXISTS join_codes (
    code_hash bytea PRIMARY KEY CHECK (octet_length(code_hash) = 32),
    label text CHECK (char_length(label) <= 60),
    max_uses integer NOT NULL DEFAULT 1 CHECK (max_uses BETWEEN 1 AND 1000),
    uses integer NOT NULL DEFAULT 0 CHECK (uses >= 0),
    expires_at timestamptz NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    CHECK (uses <= max_uses)
);

CREATE TABLE IF NOT EXISTS imports (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    source text NOT NULL DEFAULT 'xml' CHECK (source IN ('xml', 'browser')),
    status text NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'running', 'done', 'failed', 'closed')),
    file_hash bytea CHECK (octet_length(file_hash) = 32),
    file_name text CHECK (char_length(file_name) <= 200),
    bytes_total bigint NOT NULL DEFAULT 0 CHECK (bytes_total >= 0),
    batches_received integer NOT NULL DEFAULT 0 CHECK (batches_received >= 0),
    batches_done integer NOT NULL DEFAULT 0 CHECK (batches_done >= 0),
    messages_received integer NOT NULL DEFAULT 0 CHECK (messages_received >= 0),
    inserted integer NOT NULL DEFAULT 0 CHECK (inserted >= 0),
    duplicates integer NOT NULL DEFAULT 0 CHECK (duplicates >= 0),
    rejected integer NOT NULL DEFAULT 0 CHECK (rejected >= 0),
    error text CHECK (char_length(error) <= 500),
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    completed_at timestamptz,
    UNIQUE (id, user_id)
);
ALTER TABLE imports ADD COLUMN IF NOT EXISTS notified_at timestamptz;
CREATE INDEX IF NOT EXISTS idx_imports_user_created ON imports(user_id, created_at DESC);
CREATE UNIQUE INDEX IF NOT EXISTS idx_imports_user_file ON imports(user_id, file_hash)
    WHERE file_hash IS NOT NULL AND status IN ('open', 'running', 'done');

CREATE TABLE IF NOT EXISTS import_batches (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    import_id uuid NOT NULL,
    user_id uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    seq integer NOT NULL CHECK (seq >= 0),
    message_count integer NOT NULL CHECK (message_count >= 0),
    payload jsonb,
    status text NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'processing', 'done', 'failed')),
    attempts integer NOT NULL DEFAULT 0 CHECK (attempts >= 0),
    lease_until timestamptz,
    error text CHECK (char_length(error) <= 500),
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (import_id, seq),
    FOREIGN KEY (import_id, user_id) REFERENCES imports (id, user_id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS idx_import_batches_claim ON import_batches(status, created_at) WHERE status IN ('pending', 'processing');

CREATE TABLE IF NOT EXISTS transactions (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    transaction_id text NOT NULL CHECK (transaction_id ~ '^[A-Z0-9]{10}$'),
    occurred_at timestamptz NOT NULL,
    type text NOT NULL CHECK (type IN ('credit', 'debit', 'payment', 'withdrawal', 'transfer', 'airtime')),
    amount numeric(14, 2) NOT NULL CHECK (amount > 0),
    balance numeric(14, 2) CHECK (balance >= 0),
    fee numeric(12, 2) NOT NULL DEFAULT 0 CHECK (fee >= 0),
    counterparty text NOT NULL CHECK (char_length(counterparty) <= 120),
    counterparty_phone_masked text CHECK (char_length(counterparty_phone_masked) <= 20),
    category text NOT NULL CHECK (category ~ '^[a-z]{3,20}$'),
    import_id uuid REFERENCES imports(id) ON DELETE SET NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (user_id, transaction_id),
    UNIQUE (id, user_id)
);
CREATE INDEX IF NOT EXISTS idx_transactions_user_time ON transactions(user_id, occurred_at DESC);
CREATE INDEX IF NOT EXISTS idx_transactions_user_category ON transactions(user_id, category);
CREATE INDEX IF NOT EXISTS idx_transactions_import ON transactions(import_id) WHERE import_id IS NOT NULL;

CREATE TABLE IF NOT EXISTS budgets (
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

CREATE TABLE IF NOT EXISTS budget_alerts (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    budget_id uuid NOT NULL,
    period_start date NOT NULL,
    level text NOT NULL CHECK (level IN ('warning', 'over')),
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (budget_id, period_start, level),
    FOREIGN KEY (budget_id, user_id) REFERENCES budgets (id, user_id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS anomaly_baselines (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    merchant_category text NOT NULL CHECK (merchant_category ~ '^[a-z]{3,20}$'),
    mean_amount numeric(14, 2) NOT NULL CHECK (mean_amount >= 0),
    std_amount numeric(14, 2) NOT NULL DEFAULT 0 CHECK (std_amount >= 0),
    median_amount numeric(14, 2) NOT NULL CHECK (median_amount >= 0),
    mad_amount numeric(14, 2) NOT NULL DEFAULT 0 CHECK (mad_amount >= 0),
    sample_size integer NOT NULL CHECK (sample_size > 0),
    computed_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (user_id, merchant_category)
);

CREATE TABLE IF NOT EXISTS anomalies (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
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
    FOREIGN KEY (tx_id, user_id) REFERENCES transactions (id, user_id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS idx_anomalies_user_created ON anomalies(user_id, created_at DESC);

CREATE TABLE IF NOT EXISTS savings_goals (
    user_id uuid PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
    amount numeric(14, 2) NOT NULL CHECK (amount > 0 AND amount <= 1000000000),
    due_on date NOT NULL,
    started_on date NOT NULL,
    CHECK (due_on > started_on)
);

CREATE TABLE IF NOT EXISTS usage_daily (
    day date NOT NULL,
    user_id uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    questions integer NOT NULL DEFAULT 0 CHECK (questions >= 0),
    unanswered integer NOT NULL DEFAULT 0 CHECK (unanswered >= 0),
    PRIMARY KEY (day, user_id)
);

CREATE TABLE IF NOT EXISTS outbox (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    user_id uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    kind text NOT NULL CHECK (kind ~ '^[a-z_]{3,30}$'),
    body text NOT NULL CHECK (char_length(body) BETWEEN 1 AND 3500),
    dedupe_key text CHECK (char_length(dedupe_key) <= 120),
    status text NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'sending', 'sent', 'failed')),
    attempts integer NOT NULL DEFAULT 0 CHECK (attempts >= 0),
    lease_until timestamptz,
    available_at timestamptz NOT NULL DEFAULT now(),
    created_at timestamptz NOT NULL DEFAULT now(),
    sent_at timestamptz,
    UNIQUE (user_id, dedupe_key)
);
CREATE INDEX IF NOT EXISTS idx_outbox_claim ON outbox(status, available_at) WHERE status IN ('pending', 'sending');

CREATE TABLE IF NOT EXISTS inbound_dedupe (
    message_id text PRIMARY KEY CHECK (char_length(message_id) <= 200),
    seen_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_inbound_dedupe_seen ON inbound_dedupe(seen_at);

CREATE TABLE IF NOT EXISTS audit_log (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    at timestamptz NOT NULL DEFAULT now(),
    user_id uuid,
    event text NOT NULL CHECK (char_length(event) <= 60),
    meta jsonb NOT NULL DEFAULT '{}'::jsonb
);
CREATE INDEX IF NOT EXISTS idx_audit_log_at ON audit_log(at);

ALTER TABLE context_key ENABLE ROW LEVEL SECURITY;
ALTER TABLE users ENABLE ROW LEVEL SECURITY;
ALTER TABLE user_identities ENABLE ROW LEVEL SECURITY;
ALTER TABLE link_tokens ENABLE ROW LEVEL SECURITY;
ALTER TABLE sessions ENABLE ROW LEVEL SECURITY;
ALTER TABLE join_codes ENABLE ROW LEVEL SECURITY;
ALTER TABLE imports ENABLE ROW LEVEL SECURITY;
ALTER TABLE import_batches ENABLE ROW LEVEL SECURITY;
ALTER TABLE transactions ENABLE ROW LEVEL SECURITY;
ALTER TABLE budgets ENABLE ROW LEVEL SECURITY;
ALTER TABLE budget_alerts ENABLE ROW LEVEL SECURITY;
ALTER TABLE anomaly_baselines ENABLE ROW LEVEL SECURITY;
ALTER TABLE anomalies ENABLE ROW LEVEL SECURITY;
ALTER TABLE savings_goals ENABLE ROW LEVEL SECURITY;
ALTER TABLE usage_daily ENABLE ROW LEVEL SECURITY;
ALTER TABLE outbox ENABLE ROW LEVEL SECURITY;
ALTER TABLE inbound_dedupe ENABLE ROW LEVEL SECURITY;
ALTER TABLE audit_log ENABLE ROW LEVEL SECURITY;

CREATE OR REPLACE FUNCTION set_user_context(p_user_id uuid, p_signature text) RETURNS void
    LANGUAGE plpgsql SECURITY DEFINER SET search_path = app, pg_catalog, pg_temp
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

CREATE OR REPLACE FUNCTION current_user_id() RETURNS uuid
    LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = app, pg_catalog, pg_temp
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
    SELECT encode(hmac(convert_to(v_uid, 'UTF8'), key, 'sha256'), 'hex')
      INTO v_expected FROM context_key WHERE singleton;
    IF v_expected IS NULL OR v_expected <> v_sig THEN
        RETURN NULL;
    END IF;
    RETURN v_uid::uuid;
END;
$$;

DROP POLICY IF EXISTS users_self ON users;
CREATE POLICY users_self ON users FOR SELECT TO pp_api
    USING (id = (SELECT current_user_id()));
DROP POLICY IF EXISTS users_service ON users;
CREATE POLICY users_service ON users FOR ALL TO pp_worker USING (true) WITH CHECK (true);

DROP POLICY IF EXISTS imports_self ON imports;
CREATE POLICY imports_self ON imports FOR SELECT TO pp_api
    USING (user_id = (SELECT current_user_id()));
DROP POLICY IF EXISTS imports_service ON imports;
CREATE POLICY imports_service ON imports FOR SELECT TO pp_worker USING (true);

DROP POLICY IF EXISTS import_batches_service ON import_batches;
CREATE POLICY import_batches_service ON import_batches FOR ALL TO pp_worker USING (true) WITH CHECK (true);

DROP POLICY IF EXISTS transactions_api ON transactions;
CREATE POLICY transactions_api ON transactions FOR SELECT TO pp_api
    USING (user_id = (SELECT current_user_id()));
DROP POLICY IF EXISTS transactions_worker ON transactions;
CREATE POLICY transactions_worker ON transactions FOR ALL TO pp_worker
    USING (user_id = (SELECT current_user_id())) WITH CHECK (user_id = (SELECT current_user_id()));
DROP POLICY IF EXISTS transactions_query ON transactions;
CREATE POLICY transactions_query ON transactions FOR SELECT TO pp_query
    USING (user_id = (SELECT current_user_id()));

DROP POLICY IF EXISTS budgets_api ON budgets;
CREATE POLICY budgets_api ON budgets FOR SELECT TO pp_api
    USING (user_id = (SELECT current_user_id()));
DROP POLICY IF EXISTS budgets_worker ON budgets;
CREATE POLICY budgets_worker ON budgets FOR ALL TO pp_worker
    USING (user_id = (SELECT current_user_id())) WITH CHECK (user_id = (SELECT current_user_id()));
DROP POLICY IF EXISTS budgets_query ON budgets;
CREATE POLICY budgets_query ON budgets FOR SELECT TO pp_query
    USING (user_id = (SELECT current_user_id()));

DROP POLICY IF EXISTS budget_alerts_api ON budget_alerts;
CREATE POLICY budget_alerts_api ON budget_alerts FOR SELECT TO pp_api
    USING (user_id = (SELECT current_user_id()));
DROP POLICY IF EXISTS budget_alerts_worker ON budget_alerts;
CREATE POLICY budget_alerts_worker ON budget_alerts FOR ALL TO pp_worker
    USING (user_id = (SELECT current_user_id())) WITH CHECK (user_id = (SELECT current_user_id()));

DROP POLICY IF EXISTS anomaly_baselines_worker ON anomaly_baselines;
CREATE POLICY anomaly_baselines_worker ON anomaly_baselines FOR ALL TO pp_worker
    USING (user_id = (SELECT current_user_id())) WITH CHECK (user_id = (SELECT current_user_id()));
DROP POLICY IF EXISTS anomalies_worker ON anomalies;
CREATE POLICY anomalies_worker ON anomalies FOR ALL TO pp_worker
    USING (user_id = (SELECT current_user_id())) WITH CHECK (user_id = (SELECT current_user_id()));

DROP POLICY IF EXISTS savings_goals_worker ON savings_goals;
CREATE POLICY savings_goals_worker ON savings_goals FOR ALL TO pp_worker
    USING (user_id = (SELECT current_user_id())) WITH CHECK (user_id = (SELECT current_user_id()));
DROP POLICY IF EXISTS savings_goals_api ON savings_goals;
CREATE POLICY savings_goals_api ON savings_goals FOR SELECT TO pp_api
    USING (user_id = (SELECT current_user_id()));
DROP POLICY IF EXISTS usage_daily_worker ON usage_daily;
CREATE POLICY usage_daily_worker ON usage_daily FOR ALL TO pp_worker
    USING (user_id = (SELECT current_user_id())) WITH CHECK (user_id = (SELECT current_user_id()));

DROP POLICY IF EXISTS outbox_worker ON outbox;
CREATE POLICY outbox_worker ON outbox FOR SELECT TO pp_worker USING (true);
DROP POLICY IF EXISTS inbound_dedupe_worker ON inbound_dedupe;
CREATE POLICY inbound_dedupe_worker ON inbound_dedupe FOR ALL TO pp_worker USING (true) WITH CHECK (true);
DROP POLICY IF EXISTS audit_insert ON audit_log;
CREATE POLICY audit_insert ON audit_log FOR INSERT TO pp_api, pp_worker WITH CHECK (true);

CREATE OR REPLACE FUNCTION identify_user(p_hashes bytea[], p_jid_enc text)
    RETURNS TABLE (out_user_id uuid, out_status text)
    LANGUAGE plpgsql SECURITY DEFINER SET search_path = app, pg_catalog, pg_temp
AS $$
DECLARE
    v_users uuid[];
    v_status text;
BEGIN
    IF p_hashes IS NULL OR cardinality(p_hashes) NOT BETWEEN 1 AND 4 THEN
        RAISE EXCEPTION 'invalid identity set';
    END IF;
    SELECT array_agg(DISTINCT ui.user_id) INTO v_users FROM user_identities ui WHERE ui.wa_hash = ANY (p_hashes);
    IF v_users IS NULL THEN
        RETURN;
    END IF;
    IF cardinality(v_users) > 1 THEN
        RAISE EXCEPTION 'identity conflict';
    END IF;
    INSERT INTO user_identities (wa_hash, user_id)
        SELECT h, v_users[1] FROM unnest(p_hashes) AS h ON CONFLICT (wa_hash) DO NOTHING;
    UPDATE users SET wa_jid_enc = p_jid_enc, last_seen_at = now() WHERE id = v_users[1]
        RETURNING users.status INTO v_status;
    RETURN QUERY SELECT v_users[1], v_status;
END;
$$;

CREATE OR REPLACE FUNCTION register_user(p_hashes bytea[], p_jid_enc text, p_code text, p_open boolean, p_max_users integer)
    RETURNS TABLE (out_user_id uuid, out_outcome text)
    LANGUAGE plpgsql SECURITY DEFINER SET search_path = app, pg_catalog, pg_temp
AS $$
DECLARE
    v_user uuid;
    v_hash bytea;
    v_ok boolean;
    v_note text;
BEGIN
    IF p_hashes IS NULL OR cardinality(p_hashes) NOT BETWEEN 1 AND 4 THEN
        RAISE EXCEPTION 'invalid identity set';
    END IF;
    PERFORM pg_advisory_xact_lock(7001);
    SELECT ui.user_id INTO v_user FROM user_identities ui WHERE ui.wa_hash = ANY (p_hashes) LIMIT 1;
    IF v_user IS NOT NULL THEN
        RETURN QUERY SELECT v_user, 'existing'::text;
        RETURN;
    END IF;
    IF NOT p_open THEN
        RETURN QUERY SELECT NULL::uuid, 'closed'::text;
        RETURN;
    END IF;
    IF (SELECT count(*) FROM users) >= p_max_users THEN
        RETURN QUERY SELECT NULL::uuid, 'full'::text;
        RETURN;
    END IF;
    IF p_code IS NULL OR char_length(p_code) < 8 OR char_length(p_code) > 128 THEN
        RETURN QUERY SELECT NULL::uuid, 'code_invalid'::text;
        RETURN;
    END IF;
    v_hash := digest(convert_to(upper(p_code), 'UTF8'), 'sha256');
    UPDATE join_codes SET uses = uses + 1
     WHERE code_hash = v_hash AND expires_at > now() AND uses < max_uses
    RETURNING true, label INTO v_ok, v_note;
    IF v_ok IS NOT TRUE THEN
        RETURN QUERY SELECT NULL::uuid, 'code_invalid'::text;
        RETURN;
    END IF;
    INSERT INTO users (wa_jid_enc, last_seen_at, pending_command, pending_command_expires, note)
        VALUES (p_jid_enc, now(), 'consent', now() + interval '7 days', v_note) RETURNING id INTO v_user;
    INSERT INTO user_identities (wa_hash, user_id) SELECT h, v_user FROM unnest(p_hashes) AS h
        ON CONFLICT (wa_hash) DO NOTHING;
    RETURN QUERY SELECT v_user, 'created'::text;
END;
$$;

CREATE OR REPLACE FUNCTION apply_pin_attempt(p_user uuid, p_success boolean, p_lock_seconds integer, p_extend boolean)
    RETURNS text
    LANGUAGE plpgsql SECURITY DEFINER SET search_path = app, pg_catalog, pg_temp
AS $$
DECLARE
    v_locked timestamptz;
    v_failed integer;
    v_lock integer;
BEGIN
    SELECT pin_locked_until, pin_failed_count INTO v_locked, v_failed
      FROM users WHERE id = p_user AND status = 'active' FOR UPDATE;
    IF NOT FOUND THEN
        RETURN 'locked';
    END IF;
    IF v_locked IS NOT NULL AND v_locked > now() THEN
        RETURN 'locked';
    END IF;
    IF p_success THEN
        UPDATE users
           SET pin_failed_count = 0, pin_locked_until = NULL,
               pin_verified_until = CASE WHEN p_extend THEN now() + interval '15 minutes' ELSE pin_verified_until END
         WHERE id = p_user;
        RETURN 'ok';
    END IF;
    v_failed := coalesce(v_failed, 0) + 1;
    v_lock := least(greatest(p_lock_seconds, 60) * (2 ^ least(greatest(v_failed - 5, 0), 6))::integer, 86400);
    UPDATE users
       SET pin_failed_count = v_failed,
           pin_locked_until = CASE WHEN v_failed >= 5 THEN now() + make_interval(secs => v_lock) ELSE NULL END,
           pin_verified_until = NULL
     WHERE id = p_user;
    IF v_failed >= 5 THEN
        RETURN 'locked';
    END IF;
    RETURN 'wrong';
END;
$$;

DROP FUNCTION IF EXISTS pin_attempt(uuid, boolean, integer, boolean);

CREATE OR REPLACE FUNCTION consume_llm_quota(p_user uuid, p_limit integer) RETURNS boolean
    LANGUAGE plpgsql SECURITY DEFINER SET search_path = app, pg_catalog, pg_temp
AS $$
DECLARE
    v_ok boolean;
BEGIN
    IF p_limit < 1 OR p_limit > 10000 THEN
        RAISE EXCEPTION 'invalid llm limit';
    END IF;
    IF p_user IS NULL OR p_user IS DISTINCT FROM current_user_id() THEN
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

CREATE OR REPLACE FUNCTION issue_link_token(p_user uuid, p_hash bytea, p_ttl_seconds integer, p_purpose text)
    RETURNS text
    LANGUAGE plpgsql SECURITY DEFINER SET search_path = app, pg_catalog, pg_temp
AS $$
BEGIN
    IF p_ttl_seconds < 60 OR p_ttl_seconds > 3600 THEN
        RAISE EXCEPTION 'invalid ttl';
    END IF;
    IF p_purpose NOT IN ('upload', 'dashboard') THEN
        RAISE EXCEPTION 'invalid purpose';
    END IF;
    IF p_user IS NULL OR p_user IS DISTINCT FROM current_user_id() THEN
        RAISE EXCEPTION 'user context mismatch' USING ERRCODE = 'check_violation';
    END IF;
    PERFORM 1 FROM users WHERE id = p_user AND status = 'active' FOR UPDATE;
    IF NOT FOUND THEN
        RETURN 'inactive';
    END IF;
    IF p_purpose = 'upload' THEN
        IF EXISTS (SELECT 1 FROM imports WHERE user_id = p_user AND status IN ('open', 'running')
                    AND updated_at > now() - interval '2 hours') THEN
            RETURN 'busy';
        END IF;
    END IF;
    DELETE FROM link_tokens WHERE user_id = p_user AND (used_at IS NOT NULL OR expires_at < now());
    UPDATE link_tokens SET used_at = now() WHERE user_id = p_user AND purpose = p_purpose AND used_at IS NULL;
    DELETE FROM link_tokens WHERE token_hash IN (
        SELECT token_hash FROM link_tokens WHERE user_id = p_user ORDER BY created_at DESC OFFSET 8
    );
    INSERT INTO link_tokens (token_hash, user_id, purpose, expires_at)
        VALUES (p_hash, p_user, p_purpose, now() + make_interval(secs => p_ttl_seconds));
    RETURN 'ok';
END;
$$;

CREATE OR REPLACE FUNCTION peek_link_token(p_hash bytea, p_purpose text) RETURNS uuid
    LANGUAGE sql STABLE SECURITY DEFINER SET search_path = app, pg_catalog, pg_temp
AS $$
    SELECT lt.user_id FROM link_tokens lt JOIN users u ON u.id = lt.user_id
     WHERE lt.token_hash = p_hash AND lt.purpose = p_purpose
       AND lt.used_at IS NULL AND lt.expires_at > now() AND u.status = 'active'
$$;

CREATE OR REPLACE FUNCTION consume_link_token(p_hash bytea, p_purpose text) RETURNS uuid
    LANGUAGE plpgsql SECURITY DEFINER SET search_path = app, pg_catalog, pg_temp
AS $$
DECLARE
    v_user uuid;
BEGIN
    UPDATE link_tokens lt SET used_at = now()
     WHERE lt.token_hash = p_hash AND lt.purpose = p_purpose AND lt.used_at IS NULL AND lt.expires_at > now()
       AND EXISTS (SELECT 1 FROM users u WHERE u.id = lt.user_id AND u.status = 'active')
    RETURNING lt.user_id INTO v_user;
    RETURN v_user;
END;
$$;

DROP FUNCTION IF EXISTS pin_page(bytea);
DROP FUNCTION IF EXISTS pin_page_unlock(bytea, boolean);
DROP FUNCTION IF EXISTS pin_page_set(bytea, text);

CREATE OR REPLACE FUNCTION lock_user(p_user uuid) RETURNS void
    LANGUAGE plpgsql SECURITY DEFINER SET search_path = app, pg_catalog, pg_temp
AS $$
BEGIN
    IF p_user IS NULL OR p_user IS DISTINCT FROM current_user_id() THEN
        RAISE EXCEPTION 'user context mismatch' USING ERRCODE = 'check_violation';
    END IF;
    UPDATE users
       SET pin_verified_until = NULL, pending_action = NULL, pending_action_expires = NULL,
           pending_command = NULL, pending_command_expires = NULL
     WHERE id = p_user;
    UPDATE link_tokens SET used_at = now() WHERE user_id = p_user AND used_at IS NULL;
    DELETE FROM sessions WHERE user_id = p_user;
    DELETE FROM outbox WHERE user_id = p_user AND kind = 'unlocked' AND status IN ('pending', 'sending');
END;
$$;

CREATE OR REPLACE FUNCTION touch_ingest(p_user uuid) RETURNS void
    LANGUAGE plpgsql SECURITY DEFINER SET search_path = app, pg_catalog, pg_temp
AS $$
BEGIN
    IF p_user IS NULL OR p_user IS DISTINCT FROM current_user_id() THEN
        RAISE EXCEPTION 'user context mismatch' USING ERRCODE = 'check_violation';
    END IF;
    UPDATE users SET last_ingest_at = now() WHERE id = p_user;
END;
$$;

CREATE OR REPLACE FUNCTION exchange_link(p_link_hash bytea, p_session_hash bytea, p_session_ttl_seconds integer) RETURNS uuid
    LANGUAGE plpgsql SECURITY DEFINER SET search_path = app, pg_catalog, pg_temp
AS $$
DECLARE
    v_user uuid;
BEGIN
    IF p_session_ttl_seconds < 60 OR p_session_ttl_seconds > 7200 THEN
        RAISE EXCEPTION 'invalid ttl';
    END IF;
    v_user := consume_link_token(p_link_hash, 'dashboard');
    IF v_user IS NULL THEN
        RETURN NULL;
    END IF;
    INSERT INTO sessions (token_hash, user_id, expires_at)
        VALUES (p_session_hash, v_user, now() + make_interval(secs => p_session_ttl_seconds));
    RETURN v_user;
END;
$$;

CREATE OR REPLACE FUNCTION resolve_session(p_hash bytea, p_ttl_seconds integer) RETURNS uuid
    LANGUAGE plpgsql SECURITY DEFINER SET search_path = app, pg_catalog, pg_temp
AS $$
DECLARE
    v_user uuid;
    v_created timestamptz;
    v_target timestamptz;
BEGIN
    IF p_ttl_seconds < 60 OR p_ttl_seconds > 7200 THEN
        RAISE EXCEPTION 'invalid ttl';
    END IF;
    SELECT s.user_id, s.created_at INTO v_user, v_created
      FROM sessions s JOIN users u ON u.id = s.user_id
     WHERE s.token_hash = p_hash AND s.expires_at > now() AND u.status = 'active';
    IF v_user IS NULL THEN
        RETURN NULL;
    END IF;
    v_target := least(now() + make_interval(secs => p_ttl_seconds), v_created + interval '6 hours');
    UPDATE sessions SET expires_at = v_target
     WHERE token_hash = p_hash AND expires_at < v_target - interval '30 seconds';
    RETURN v_user;
END;
$$;

CREATE OR REPLACE FUNCTION delete_current_user() RETURNS boolean
    LANGUAGE plpgsql SECURITY DEFINER SET search_path = app, pg_catalog, pg_temp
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

CREATE OR REPLACE FUNCTION list_users_for(p_kind text) RETURNS TABLE (out_user_id uuid)
    LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = app, pg_catalog, pg_temp
AS $$
BEGIN
    IF p_kind = 'daily' THEN
        RETURN QUERY SELECT u.id FROM users u WHERE u.status = 'active' AND u.daily_summary;
    ELSIF p_kind = 'weekly' THEN
        RETURN QUERY SELECT u.id FROM users u WHERE u.status = 'active' AND u.weekly_summary;
    ELSIF p_kind = 'monthly' THEN
        RETURN QUERY SELECT u.id FROM users u WHERE u.status = 'active' AND u.monthly_summary;
    ELSIF p_kind = 'budgets' THEN
        RETURN QUERY SELECT DISTINCT b.user_id FROM budgets b JOIN users u ON u.id = b.user_id WHERE u.status = 'active';
    ELSIF p_kind = 'reminders' THEN
        RETURN QUERY SELECT u.id FROM users u WHERE u.status = 'active' AND u.reminders;
    ELSIF p_kind = 'first_sync' THEN
        RETURN QUERY SELECT u.id FROM users u WHERE u.status = 'active'
            AND NOT EXISTS (SELECT 1 FROM outbox o WHERE o.user_id = u.id AND o.dedupe_key = 'first_fact')
            AND NOT EXISTS (SELECT 1 FROM device_batches b WHERE b.user_id = u.id AND b.status IN ('pending', 'processing'))
            AND EXISTS (SELECT 1 FROM transactions t WHERE t.user_id = u.id)
            AND (SELECT min(d.created_at) > now() - interval '1 day' AND max(d.last_sync_at) < now() - interval '60 seconds'
                   FROM devices d WHERE d.user_id = u.id);
    ELSE
        RAISE EXCEPTION 'unknown kind';
    END IF;
END;
$$;

CREATE OR REPLACE FUNCTION enqueue_outbox(p_user uuid, p_kind text, p_body text, p_dedupe_key text) RETURNS boolean
    LANGUAGE plpgsql SECURITY DEFINER SET search_path = app, pg_catalog, pg_temp
AS $$
DECLARE
    v_count integer;
BEGIN
    IF p_user IS NULL OR p_user IS DISTINCT FROM current_user_id() THEN
        RAISE EXCEPTION 'user context mismatch' USING ERRCODE = 'check_violation';
    END IF;
    INSERT INTO outbox (user_id, kind, body, dedupe_key) VALUES (p_user, p_kind, p_body, p_dedupe_key)
    ON CONFLICT (user_id, dedupe_key) DO NOTHING;
    GET DIAGNOSTICS v_count = ROW_COUNT;
    RETURN v_count = 1;
END;
$$;

CREATE OR REPLACE FUNCTION outbox_has(p_user uuid, p_dedupe_key text) RETURNS boolean
    LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = app, pg_catalog, pg_temp
AS $$
BEGIN
    IF p_user IS NULL OR p_user IS DISTINCT FROM current_user_id() THEN
        RAISE EXCEPTION 'user context mismatch' USING ERRCODE = 'check_violation';
    END IF;
    RETURN EXISTS (SELECT 1 FROM outbox WHERE user_id = p_user AND dedupe_key = p_dedupe_key);
END;
$$;

DROP FUNCTION IF EXISTS claim_outbox(integer);
CREATE FUNCTION claim_outbox(p_limit integer)
    RETURNS TABLE (out_id bigint, out_user_id uuid, out_kind text, out_body text)
    LANGUAGE plpgsql SECURITY DEFINER SET search_path = app, pg_catalog, pg_temp
AS $$
BEGIN
    RETURN QUERY
    WITH picked AS (
        SELECT o.id FROM outbox o
         WHERE o.status IN ('pending', 'sending') AND o.available_at <= now()
           AND (o.lease_until IS NULL OR o.lease_until < now())
         ORDER BY (o.kind = 'unlocked') DESC, o.available_at, o.id
         LIMIT least(greatest(coalesce(p_limit, 1), 1), 100)
         FOR UPDATE SKIP LOCKED
    )
    UPDATE outbox o
       SET status = 'sending', attempts = o.attempts + 1, lease_until = now() + interval '60 seconds'
      FROM picked p WHERE o.id = p.id
    RETURNING o.id, o.user_id, o.kind, o.body;
END;
$$;

CREATE OR REPLACE FUNCTION ack_outbox(p_id bigint, p_delivered boolean) RETURNS boolean
    LANGUAGE plpgsql SECURITY DEFINER SET search_path = app, pg_catalog, pg_temp
AS $$
DECLARE
    v_attempts integer;
    v_kind text;
BEGIN
    SELECT attempts, kind INTO v_attempts, v_kind FROM outbox WHERE id = p_id AND status = 'sending' FOR UPDATE;
    IF v_attempts IS NULL THEN
        RETURN false;
    END IF;
    IF v_kind = 'unlocked' AND (p_delivered OR v_attempts >= 5) THEN
        DELETE FROM outbox WHERE id = p_id;
        RETURN true;
    END IF;
    IF p_delivered THEN
        UPDATE outbox SET status = 'sent', sent_at = now(), lease_until = NULL WHERE id = p_id;
    ELSIF v_attempts >= 5 THEN
        UPDATE outbox SET status = 'failed', lease_until = NULL WHERE id = p_id;
    ELSE
        UPDATE outbox
           SET status = 'pending', lease_until = NULL, available_at = now() + make_interval(secs => 30 * v_attempts)
         WHERE id = p_id;
    END IF;
    RETURN true;
END;
$$;

CREATE OR REPLACE FUNCTION purge_expired() RETURNS void
    LANGUAGE plpgsql SECURITY DEFINER SET search_path = app, pg_catalog, pg_temp
AS $$
BEGIN
    DELETE FROM link_tokens WHERE expires_at < now() - interval '1 day';
    DELETE FROM sessions WHERE expires_at < now();
    DELETE FROM inbound_dedupe WHERE seen_at < now() - interval '2 days';
    DELETE FROM audit_log WHERE at < now() - interval '90 days';
    DELETE FROM outbox WHERE status = 'sent' AND sent_at < now() - interval '40 days';
    DELETE FROM outbox WHERE status = 'failed' AND created_at < now() - interval '40 days';
    DELETE FROM outbox WHERE kind = 'unlocked' AND created_at < now() - interval '1 hour';
    DELETE FROM usage_daily WHERE day < current_date - 400;
    DELETE FROM join_codes WHERE expires_at < now() - interval '1 day';
    DELETE FROM device_codes WHERE expires_at < now() - interval '1 day';
    DELETE FROM device_batches WHERE status IN ('done', 'failed') AND created_at < now() - interval '7 days';
    DELETE FROM devices WHERE revoked_at IS NOT NULL AND revoked_at < now() - interval '90 days';
    UPDATE users SET pending_action = NULL, pending_action_expires = NULL
     WHERE pending_action IS NOT NULL AND pending_action_expires < now();
    UPDATE users SET pending_command = NULL, pending_command_expires = NULL
     WHERE status = 'active' AND pending_command IS NOT NULL AND pending_command_expires < now();
    UPDATE imports SET status = 'closed', completed_at = now(), updated_at = now() WHERE status IN ('open', 'running');
    UPDATE import_batches SET status = 'failed', lease_until = NULL WHERE status IN ('pending', 'processing');
    UPDATE import_batches SET payload = NULL WHERE payload IS NOT NULL;
    DELETE FROM imports WHERE status IN ('done', 'failed', 'closed') AND completed_at < now() - interval '30 days';
    DELETE FROM users WHERE status = 'pending_consent' AND created_at < now() - interval '7 days';
    DELETE FROM users WHERE last_seen_at < now() - interval '365 days';
END;
$$;

CREATE TABLE IF NOT EXISTS devices (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    label text NOT NULL CHECK (char_length(label) BETWEEN 1 AND 60),
    key_hash bytea NOT NULL UNIQUE CHECK (octet_length(key_hash) = 32),
    created_at timestamptz NOT NULL DEFAULT now(),
    last_seen_at timestamptz,
    last_sync_at timestamptz,
    saved_total bigint NOT NULL DEFAULT 0 CHECK (saved_total >= 0),
    queued_total bigint NOT NULL DEFAULT 0 CHECK (queued_total >= 0),
    revoked_at timestamptz,
    UNIQUE (id, user_id)
);
CREATE INDEX IF NOT EXISTS idx_devices_user ON devices(user_id);

CREATE TABLE IF NOT EXISTS device_codes (
    code_hash bytea PRIMARY KEY CHECK (octet_length(code_hash) = 32),
    user_id uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    expires_at timestamptz NOT NULL,
    used_at timestamptz,
    created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_device_codes_user ON device_codes(user_id);

CREATE TABLE IF NOT EXISTS device_batches (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    device_id uuid NOT NULL,
    user_id uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    message_count integer NOT NULL CHECK (message_count BETWEEN 1 AND 500),
    payload jsonb,
    status text NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'processing', 'done', 'failed')),
    attempts integer NOT NULL DEFAULT 0 CHECK (attempts >= 0),
    lease_until timestamptz,
    error text CHECK (char_length(error) <= 500),
    created_at timestamptz NOT NULL DEFAULT now(),
    FOREIGN KEY (device_id, user_id) REFERENCES devices (id, user_id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS idx_device_batches_open ON device_batches(created_at) WHERE status IN ('pending', 'processing');
CREATE INDEX IF NOT EXISTS idx_device_batches_device ON device_batches(device_id, created_at DESC);

ALTER TABLE devices ENABLE ROW LEVEL SECURITY;
ALTER TABLE device_codes ENABLE ROW LEVEL SECURITY;
ALTER TABLE device_batches ENABLE ROW LEVEL SECURITY;

DROP POLICY IF EXISTS devices_worker ON devices;
CREATE POLICY devices_worker ON devices FOR SELECT TO pp_worker USING (user_id = current_user_id());

CREATE OR REPLACE FUNCTION issue_device_code(p_user uuid, p_hash bytea, p_ttl_seconds integer)
    RETURNS text
    LANGUAGE plpgsql SECURITY DEFINER SET search_path = app, pg_catalog, pg_temp
AS $$
BEGIN
    IF p_ttl_seconds < 60 OR p_ttl_seconds > 1800 THEN
        RAISE EXCEPTION 'invalid ttl';
    END IF;
    IF p_user IS NULL OR p_user IS DISTINCT FROM current_user_id() THEN
        RAISE EXCEPTION 'user context mismatch' USING ERRCODE = 'check_violation';
    END IF;
    PERFORM 1 FROM users WHERE id = p_user AND (status = 'active' OR consent_at IS NOT NULL) FOR UPDATE;
    IF NOT FOUND THEN
        RETURN 'inactive';
    END IF;
    IF (SELECT count(*) FROM devices WHERE user_id = p_user AND revoked_at IS NULL) >= 5 THEN
        RETURN 'limit';
    END IF;
    DELETE FROM device_codes WHERE user_id = p_user AND (used_at IS NOT NULL OR expires_at < now());
    UPDATE device_codes SET used_at = now() WHERE user_id = p_user AND used_at IS NULL;
    INSERT INTO device_codes (code_hash, user_id, expires_at)
        VALUES (p_hash, p_user, now() + make_interval(secs => p_ttl_seconds));
    RETURN 'ok';
END;
$$;

CREATE OR REPLACE FUNCTION needs_new_pin(u users) RETURNS boolean
    LANGUAGE sql STABLE SET search_path = app, pg_catalog, pg_temp
AS $$
    SELECT CASE WHEN u.status = 'active'
                THEN coalesce(u.pending_command = 'resetpin' AND u.pending_command_expires > now(), false)
                ELSE u.consent_at IS NOT NULL END
$$;

CREATE OR REPLACE FUNCTION queue_unlocked(p_user uuid, p_body text) RETURNS void
    LANGUAGE plpgsql SECURITY DEFINER SET search_path = app, pg_catalog, pg_temp
AS $$
BEGIN
    INSERT INTO outbox (user_id, kind, body, dedupe_key)
        VALUES (p_user, 'unlocked', p_body, 'unlocked:' || gen_random_uuid());
END;
$$;

CREATE OR REPLACE FUNCTION take_locked_command(p_user uuid) RETURNS text
    LANGUAGE plpgsql SECURITY DEFINER SET search_path = app, pg_catalog, pg_temp
AS $$
DECLARE
    v_command text;
BEGIN
    SELECT substr(pending_command, 6) INTO v_command FROM users
     WHERE id = p_user AND pending_command LIKE 'auth:%' AND pending_command_expires > now();
    UPDATE users SET pending_command = NULL, pending_command_expires = NULL
     WHERE id = p_user AND pending_command LIKE 'auth:%';
    RETURN nullif(v_command, '');
END;
$$;

CREATE OR REPLACE FUNCTION store_pin(p_user uuid, p_pin_hash text) RETURNS void
    LANGUAGE plpgsql SECURITY DEFINER SET search_path = app, pg_catalog, pg_temp
AS $$
BEGIN
    IF p_pin_hash IS NULL OR p_pin_hash = '' THEN
        RAISE EXCEPTION 'missing pin';
    END IF;
    PERFORM queue_unlocked(p_user, (SELECT CASE WHEN status = 'active' THEN 'pin_saved' ELSE 'welcome' END
                                      FROM users WHERE id = p_user));
    UPDATE users
       SET status = 'active', pin_hash = p_pin_hash, pin_failed_count = 0, pin_locked_until = NULL,
           pin_verified_until = NULL, pending_command = NULL, pending_command_expires = NULL
     WHERE id = p_user;
END;
$$;

CREATE OR REPLACE FUNCTION device_code_info(p_code_hash bytea) RETURNS TABLE (out_new_pin boolean, out_pin_hash text)
    LANGUAGE sql STABLE SECURITY DEFINER SET search_path = app, pg_catalog, pg_temp
AS $$
    SELECT needs_new_pin(u), u.pin_hash FROM device_codes c JOIN users u ON u.id = c.user_id
     WHERE c.code_hash = p_code_hash AND c.used_at IS NULL AND c.expires_at > now()
       AND (u.status = 'active' OR u.consent_at IS NOT NULL)
$$;

DROP FUNCTION IF EXISTS redeem_device_code(bytea, bytea, text);
CREATE OR REPLACE FUNCTION redeem_device_code(p_code_hash bytea, p_key_hash bytea, p_label text, p_success boolean, p_new_pin_hash text)
    RETURNS TABLE (out_device_id uuid, out_user_id uuid, out_outcome text)
    LANGUAGE plpgsql SECURITY DEFINER SET search_path = app, pg_catalog, pg_temp
AS $$
DECLARE
    v_user users;
    v_id uuid;
    v_result text;
BEGIN
    SELECT u.* INTO v_user FROM device_codes c JOIN users u ON u.id = c.user_id
     WHERE c.code_hash = p_code_hash AND c.used_at IS NULL AND c.expires_at > now()
       FOR UPDATE;
    IF NOT FOUND OR (v_user.status <> 'active' AND v_user.consent_at IS NULL)
       OR needs_new_pin(v_user) <> (p_new_pin_hash IS NOT NULL) THEN
        RETURN QUERY SELECT NULL::uuid, NULL::uuid, 'invalid'::text;
        RETURN;
    END IF;
    IF (SELECT count(*) FROM devices WHERE user_id = v_user.id AND revoked_at IS NULL) >= 5 THEN
        RETURN QUERY SELECT NULL::uuid, NULL::uuid, 'limit'::text;
        RETURN;
    END IF;
    IF p_new_pin_hash IS NOT NULL THEN
        PERFORM store_pin(v_user.id, p_new_pin_hash);
    ELSE
        v_result := apply_pin_attempt(v_user.id, p_success, 900, true);
        IF v_result <> 'ok' THEN
            RETURN QUERY SELECT NULL::uuid, v_user.id, v_result;
            RETURN;
        END IF;
        PERFORM queue_unlocked(v_user.id, 'linked');
        v_result := take_locked_command(v_user.id);
        IF v_result IS NOT NULL THEN
            PERFORM queue_unlocked(v_user.id, v_result);
        END IF;
    END IF;
    UPDATE device_codes SET used_at = now() WHERE code_hash = p_code_hash;
    INSERT INTO devices (user_id, label, key_hash)
        VALUES (v_user.id, coalesce(nullif(left(btrim(p_label), 60), ''), 'Phone'), p_key_hash) RETURNING id INTO v_id;
    RETURN QUERY SELECT v_id, v_user.id, 'ok'::text;
END;
$$;

CREATE OR REPLACE FUNCTION device_pin_info(p_key_hash bytea) RETURNS TABLE (out_new_pin boolean, out_pin_hash text)
    LANGUAGE sql STABLE SECURITY DEFINER SET search_path = app, pg_catalog, pg_temp
AS $$
    SELECT needs_new_pin(u), u.pin_hash FROM devices d JOIN users u ON u.id = d.user_id
     WHERE d.key_hash = p_key_hash AND d.revoked_at IS NULL AND u.status = 'active'
$$;

CREATE OR REPLACE FUNCTION device_pin(p_key_hash bytea, p_success boolean, p_new_pin_hash text) RETURNS text
    LANGUAGE plpgsql SECURITY DEFINER SET search_path = app, pg_catalog, pg_temp
AS $$
DECLARE
    v_user users;
    v_result text;
BEGIN
    SELECT u.* INTO v_user FROM devices d JOIN users u ON u.id = d.user_id
     WHERE d.key_hash = p_key_hash AND d.revoked_at IS NULL AND u.status = 'active' FOR UPDATE;
    IF NOT FOUND THEN
        RETURN 'invalid';
    END IF;
    IF needs_new_pin(v_user) THEN
        IF p_new_pin_hash IS NULL THEN
            RETURN 'new_pin';
        END IF;
    ELSE
        v_result := apply_pin_attempt(v_user.id, p_success, 900, p_new_pin_hash IS NULL);
        IF v_result <> 'ok' THEN
            RETURN v_result;
        END IF;
    END IF;
    IF p_new_pin_hash IS NULL THEN
        PERFORM queue_unlocked(v_user.id, coalesce(take_locked_command(v_user.id), 'unlocked'));
    ELSE
        PERFORM store_pin(v_user.id, p_new_pin_hash);
    END IF;
    RETURN 'ok';
END;
$$;

CREATE OR REPLACE FUNCTION reset_user_pin(p_user uuid) RETURNS boolean
    LANGUAGE plpgsql SECURITY DEFINER SET search_path = app, pg_catalog, pg_temp
AS $$
BEGIN
    UPDATE users SET pin_failed_count = 0, pin_locked_until = NULL, pin_verified_until = NULL,
           pending_command = 'resetpin', pending_command_expires = now() + interval '7 days'
     WHERE id = p_user AND status = 'active';
    IF NOT FOUND THEN
        RETURN false;
    END IF;
    INSERT INTO outbox (user_id, kind, body, dedupe_key)
        VALUES (p_user, 'pin_reset', 'Your PIN was reset by the administrator. Open the PesaPilot- app, go to Account and tap Change PIN to choose a new one. If the app is not linked, send *link* here first.',
                'pinreset:' || gen_random_uuid());
    RETURN true;
END;
$$;

CREATE OR REPLACE FUNCTION require_admin(p_admin uuid) RETURNS void
    LANGUAGE plpgsql SECURITY DEFINER SET search_path = app, pg_catalog, pg_temp
AS $$
BEGIN
    IF p_admin IS NULL OR p_admin IS DISTINCT FROM current_user_id() OR NOT EXISTS (
        SELECT 1 FROM users WHERE id = p_admin AND is_admin AND status = 'active' AND pin_verified_until > now()) THEN
        RAISE EXCEPTION 'administrator access required' USING ERRCODE = 'insufficient_privilege';
    END IF;
END;
$$;

CREATE OR REPLACE FUNCTION admin_invite(p_admin uuid, p_hash bytea, p_note text, p_uses integer, p_days integer) RETURNS void
    LANGUAGE plpgsql SECURITY DEFINER SET search_path = app, pg_catalog, pg_temp
AS $$
BEGIN
    PERFORM require_admin(p_admin);
    IF p_uses NOT BETWEEN 1 AND 100 OR p_days NOT BETWEEN 1 AND 90 THEN
        RAISE EXCEPTION 'invalid invite';
    END IF;
    INSERT INTO join_codes (code_hash, label, max_uses, expires_at)
        VALUES (p_hash, nullif(p_note, ''), p_uses, now() + make_interval(days => p_days));
END;
$$;

CREATE OR REPLACE FUNCTION admin_invites(p_admin uuid)
    RETURNS TABLE (out_id text, out_note text, out_uses integer, out_max_uses integer, out_expires_at timestamptz)
    LANGUAGE plpgsql SECURITY DEFINER SET search_path = app, pg_catalog, pg_temp
AS $$
BEGIN
    PERFORM require_admin(p_admin);
    RETURN QUERY SELECT left(encode(j.code_hash, 'hex'), 6), j.label, j.uses, j.max_uses, j.expires_at
      FROM join_codes j WHERE j.expires_at > now() AND j.uses < j.max_uses ORDER BY j.created_at DESC LIMIT 50;
END;
$$;

CREATE OR REPLACE FUNCTION admin_revoke_invites(p_admin uuid, p_id text) RETURNS integer
    LANGUAGE plpgsql SECURITY DEFINER SET search_path = app, pg_catalog, pg_temp
AS $$
DECLARE
    v_count integer;
BEGIN
    PERFORM require_admin(p_admin);
    DELETE FROM join_codes WHERE expires_at > now() AND uses < max_uses
       AND (p_id = 'all' OR left(encode(code_hash, 'hex'), 6) = p_id);
    GET DIAGNOSTICS v_count = ROW_COUNT;
    RETURN v_count;
END;
$$;

CREATE OR REPLACE FUNCTION admin_users(p_admin uuid, p_search text)
    RETURNS TABLE (out_id uuid, out_note text, out_status text, out_is_admin boolean, out_created_at timestamptz,
                   out_last_seen_at timestamptz, out_phones bigint, out_transactions bigint, out_total bigint)
    LANGUAGE plpgsql SECURITY DEFINER SET search_path = app, pg_catalog, pg_temp
AS $$
BEGIN
    PERFORM require_admin(p_admin);
    RETURN QUERY SELECT u.id, u.note, u.status, u.is_admin, u.created_at, u.last_seen_at,
           (SELECT count(*) FROM devices d WHERE d.user_id = u.id AND d.revoked_at IS NULL),
           (SELECT count(*) FROM transactions t WHERE t.user_id = u.id), count(*) OVER ()
      FROM users u
     WHERE p_search = '' OR starts_with(u.id::text, lower(p_search)) OR strpos(lower(u.note), lower(p_search)) > 0
     ORDER BY u.last_seen_at DESC NULLS LAST, u.id LIMIT 20;
END;
$$;

CREATE OR REPLACE FUNCTION admin_note(p_admin uuid, p_user uuid, p_note text) RETURNS boolean
    LANGUAGE plpgsql SECURITY DEFINER SET search_path = app, pg_catalog, pg_temp
AS $$
BEGIN
    PERFORM require_admin(p_admin);
    UPDATE users SET note = nullif(p_note, '') WHERE id = p_user;
    RETURN FOUND;
END;
$$;

CREATE OR REPLACE FUNCTION admin_reset_pin(p_admin uuid, p_user uuid) RETURNS boolean
    LANGUAGE plpgsql SECURITY DEFINER SET search_path = app, pg_catalog, pg_temp
AS $$
BEGIN
    PERFORM require_admin(p_admin);
    RETURN p_user <> p_admin AND reset_user_pin(p_user);
END;
$$;

CREATE OR REPLACE FUNCTION admin_usage(p_admin uuid)
    RETURNS TABLE (out_users bigint, out_today bigint, out_week bigint, out_month bigint, out_questions bigint, out_unanswered bigint)
    LANGUAGE plpgsql SECURITY DEFINER SET search_path = app, pg_catalog, pg_temp
AS $$
DECLARE
    v_today date := (now() AT TIME ZONE 'Africa/Nairobi')::date;
BEGIN
    PERFORM require_admin(p_admin);
    RETURN QUERY SELECT (SELECT count(*) FROM users WHERE status = 'active'),
           count(DISTINCT user_id) FILTER (WHERE day = v_today), count(DISTINCT user_id) FILTER (WHERE day > v_today - 7),
           count(DISTINCT user_id), coalesce(sum(questions), 0)::bigint, coalesce(sum(unanswered), 0)::bigint
      FROM usage_daily WHERE day > v_today - 30;
END;
$$;

CREATE OR REPLACE FUNCTION device_info(p_key_hash bytea, p_touch boolean)
    RETURNS TABLE (out_device_id uuid, out_user_id uuid, out_label text, out_last_sync_at timestamptz,
                   out_saved_total bigint, out_queued_total bigint)
    LANGUAGE plpgsql SECURITY DEFINER SET search_path = app, pg_catalog, pg_temp
AS $$
BEGIN
    IF p_touch THEN
        UPDATE devices d SET last_seen_at = now()
         WHERE d.key_hash = p_key_hash AND d.revoked_at IS NULL
           AND (d.last_seen_at IS NULL OR d.last_seen_at < now() - interval '1 minute')
           AND EXISTS (SELECT 1 FROM users u WHERE u.id = d.user_id AND u.status = 'active');
    END IF;
    RETURN QUERY
    SELECT d.id, d.user_id, d.label, d.last_sync_at, d.saved_total, d.queued_total
      FROM devices d JOIN users u ON u.id = d.user_id
     WHERE d.key_hash = p_key_hash AND d.revoked_at IS NULL AND u.status = 'active';
END;
$$;

CREATE OR REPLACE FUNCTION revoke_device_key(p_key_hash bytea) RETURNS boolean
    LANGUAGE plpgsql SECURITY DEFINER SET search_path = app, pg_catalog, pg_temp
AS $$
DECLARE
    v_device uuid;
BEGIN
    UPDATE devices SET revoked_at = now() WHERE key_hash = p_key_hash AND revoked_at IS NULL RETURNING id INTO v_device;
    IF v_device IS NULL THEN
        RETURN false;
    END IF;
    UPDATE device_batches SET status = 'failed', payload = NULL, lease_until = NULL, error = 'device unlinked'
     WHERE device_id = v_device AND status IN ('pending', 'processing');
    RETURN true;
END;
$$;

CREATE OR REPLACE FUNCTION revoke_device(p_user uuid, p_device uuid) RETURNS boolean
    LANGUAGE plpgsql SECURITY DEFINER SET search_path = app, pg_catalog, pg_temp
AS $$
DECLARE
    v_device uuid;
BEGIN
    IF p_user IS NULL OR p_user IS DISTINCT FROM current_user_id() THEN
        RAISE EXCEPTION 'user context mismatch' USING ERRCODE = 'check_violation';
    END IF;
    UPDATE devices SET revoked_at = now() WHERE id = p_device AND user_id = p_user AND revoked_at IS NULL RETURNING id INTO v_device;
    IF v_device IS NULL THEN
        RETURN false;
    END IF;
    UPDATE device_batches SET status = 'failed', payload = NULL, lease_until = NULL, error = 'device unlinked'
     WHERE device_id = v_device AND status IN ('pending', 'processing');
    RETURN true;
END;
$$;

CREATE OR REPLACE FUNCTION queue_device_batch(p_key_hash bytea, p_payload jsonb, p_count integer,
                                              p_daily_cap integer, p_max_transactions integer)
    RETURNS TABLE (out_outcome text, out_user_id uuid)
    LANGUAGE plpgsql SECURITY DEFINER SET search_path = app, pg_catalog, pg_temp
AS $$
DECLARE
    v_device uuid;
    v_user uuid;
    v_recent bigint;
BEGIN
    IF p_count < 1 OR p_count > 500 THEN
        RAISE EXCEPTION 'invalid batch';
    END IF;
    SELECT d.id, d.user_id INTO v_device, v_user
      FROM devices d JOIN users u ON u.id = d.user_id
     WHERE d.key_hash = p_key_hash AND d.revoked_at IS NULL AND u.status = 'active'
     FOR UPDATE OF d;
    IF NOT FOUND THEN
        RETURN QUERY SELECT 'unauthorized'::text, NULL::uuid;
        RETURN;
    END IF;
    SELECT coalesce(sum(message_count), 0) INTO v_recent
      FROM device_batches WHERE device_id = v_device AND created_at > now() - interval '24 hours';
    IF v_recent + p_count > p_daily_cap THEN
        RETURN QUERY SELECT 'limit'::text, v_user;
        RETURN;
    END IF;
    IF (SELECT count(*) FROM device_batches WHERE device_id = v_device AND status IN ('pending', 'processing')) >= 60 THEN
        RETURN QUERY SELECT 'busy'::text, v_user;
        RETURN;
    END IF;
    IF (SELECT count(*) FROM transactions WHERE user_id = v_user) >= p_max_transactions THEN
        RETURN QUERY SELECT 'full'::text, v_user;
        RETURN;
    END IF;
    INSERT INTO device_batches (device_id, user_id, message_count, payload) VALUES (v_device, v_user, p_count, p_payload);
    UPDATE devices SET last_seen_at = now(), last_sync_at = now(), queued_total = queued_total + p_count WHERE id = v_device;
    RETURN QUERY SELECT 'ok'::text, v_user;
END;
$$;

CREATE OR REPLACE FUNCTION claim_device_batches(p_limit integer)
    RETURNS TABLE (out_id uuid, out_device_id uuid, out_user_id uuid, out_payload jsonb, out_attempts integer)
    LANGUAGE plpgsql SECURITY DEFINER SET search_path = app, pg_catalog, pg_temp
AS $$
BEGIN
    RETURN QUERY
    WITH picked AS (
        SELECT b.id FROM device_batches b
         WHERE b.status IN ('pending', 'processing') AND (b.lease_until IS NULL OR b.lease_until < now())
         ORDER BY b.created_at, b.id
         LIMIT least(greatest(coalesce(p_limit, 1), 1), 20)
         FOR UPDATE SKIP LOCKED
    )
    UPDATE device_batches b
       SET status = 'processing', attempts = b.attempts + 1, lease_until = now() + interval '5 minutes'
      FROM picked p WHERE b.id = p.id
    RETURNING b.id, b.device_id, b.user_id, b.payload, b.attempts;
END;
$$;

CREATE OR REPLACE FUNCTION complete_device_batch(p_batch uuid, p_user uuid, p_inserted integer) RETURNS void
    LANGUAGE plpgsql SECURITY DEFINER SET search_path = app, pg_catalog, pg_temp
AS $$
DECLARE
    v_device uuid;
BEGIN
    IF p_user IS NULL OR p_user IS DISTINCT FROM current_user_id() THEN
        RAISE EXCEPTION 'user context mismatch' USING ERRCODE = 'check_violation';
    END IF;
    UPDATE device_batches SET status = 'done', payload = NULL, lease_until = NULL, error = NULL
     WHERE id = p_batch AND user_id = p_user AND status = 'processing'
    RETURNING device_id INTO v_device;
    IF v_device IS NULL THEN
        RETURN;
    END IF;
    UPDATE devices SET saved_total = saved_total + greatest(p_inserted, 0) WHERE id = v_device AND user_id = p_user;
    IF p_inserted > 0 THEN
        UPDATE users SET last_ingest_at = now() WHERE id = p_user;
    END IF;
END;
$$;

CREATE OR REPLACE FUNCTION fail_device_batch(p_batch uuid, p_user uuid, p_error text, p_max_attempts integer) RETURNS void
    LANGUAGE plpgsql SECURITY DEFINER SET search_path = app, pg_catalog, pg_temp
AS $$
BEGIN
    IF p_user IS NULL OR p_user IS DISTINCT FROM current_user_id() THEN
        RAISE EXCEPTION 'user context mismatch' USING ERRCODE = 'check_violation';
    END IF;
    UPDATE device_batches
       SET status = CASE WHEN attempts >= p_max_attempts THEN 'failed' ELSE 'pending' END,
           payload = CASE WHEN attempts >= p_max_attempts THEN NULL ELSE payload END,
           lease_until = NULL, error = left(p_error, 500)
     WHERE id = p_batch AND user_id = p_user AND status = 'processing';
END;
$$;

CREATE OR REPLACE FUNCTION device_work_pending(p_user uuid) RETURNS boolean
    LANGUAGE sql STABLE SECURITY DEFINER SET search_path = app, pg_catalog, pg_temp
AS $$
    SELECT EXISTS (SELECT 1 FROM device_batches WHERE user_id = p_user AND status IN ('pending', 'processing'));
$$;

ALTER TABLE transactions ADD COLUMN IF NOT EXISTS auto_category text;

CREATE OR REPLACE FUNCTION norm_recipient(p_name text) RETURNS text
    LANGUAGE sql IMMUTABLE SET search_path = pg_catalog
AS $$
    SELECT coalesce(
        nullif(btrim(regexp_replace(regexp_replace(lower(coalesce(p_name, '')), '[^a-z0-9& ]+', ' ', 'g'), '\s+', ' ', 'g')), ''),
        'unknown');
$$;

CREATE TABLE IF NOT EXISTS recipient_rules (
    user_id uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    recipient_key text NOT NULL CHECK (char_length(recipient_key) BETWEEN 1 AND 120),
    category text NOT NULL CHECK (category ~ '^[a-z]{3,20}$'),
    updated_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (user_id, recipient_key)
);
ALTER TABLE recipient_rules ENABLE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS recipient_rules_worker ON recipient_rules;
CREATE POLICY recipient_rules_worker ON recipient_rules FOR ALL TO pp_worker
    USING (user_id = (SELECT current_user_id())) WITH CHECK (user_id = (SELECT current_user_id()));
DROP POLICY IF EXISTS recipient_rules_api ON recipient_rules;
CREATE POLICY recipient_rules_api ON recipient_rules FOR SELECT TO pp_api
    USING (user_id = (SELECT current_user_id()));

CREATE OR REPLACE FUNCTION apply_recipient_rule() RETURNS trigger
    LANGUAGE plpgsql SECURITY DEFINER SET search_path = app, pg_catalog, pg_temp
AS $$
DECLARE
    v_cat text;
BEGIN
    NEW.auto_category := coalesce(NEW.auto_category, NEW.category);
    SELECT r.category INTO v_cat FROM recipient_rules r
     WHERE r.user_id = NEW.user_id AND r.recipient_key = norm_recipient(NEW.counterparty);
    IF v_cat IS NOT NULL THEN
        NEW.category := v_cat;
    END IF;
    RETURN NEW;
END;
$$;
DROP TRIGGER IF EXISTS trg_apply_recipient_rule ON transactions;
CREATE TRIGGER trg_apply_recipient_rule BEFORE INSERT ON transactions
    FOR EACH ROW EXECUTE FUNCTION apply_recipient_rule();

CREATE OR REPLACE FUNCTION set_recipient_rules(p_keys text[], p_category text) RETURNS integer
    LANGUAGE plpgsql SECURITY DEFINER SET search_path = app, pg_catalog, pg_temp
AS $$
DECLARE
    v_uid uuid := current_user_id();
    v_updated integer;
BEGIN
    IF v_uid IS NULL THEN
        RAISE EXCEPTION 'user context required' USING ERRCODE = 'check_violation';
    END IF;
    IF p_category IS NULL OR p_category !~ '^[a-z]{3,20}$' THEN
        RAISE EXCEPTION 'invalid category' USING ERRCODE = 'check_violation';
    END IF;
    IF p_keys IS NULL OR cardinality(p_keys) < 1 OR cardinality(p_keys) > 200 THEN
        RAISE EXCEPTION 'invalid recipient list' USING ERRCODE = 'check_violation';
    END IF;
    IF (SELECT count(*) FROM recipient_rules WHERE user_id = v_uid) + cardinality(p_keys) > 5000 THEN
        RAISE EXCEPTION 'too many rules' USING ERRCODE = 'check_violation';
    END IF;
    INSERT INTO recipient_rules (user_id, recipient_key, category)
    SELECT v_uid, k, p_category FROM unnest(p_keys) AS k WHERE k <> '' AND char_length(k) <= 120
    ON CONFLICT (user_id, recipient_key) DO UPDATE SET category = EXCLUDED.category, updated_at = now();
    UPDATE transactions t
       SET auto_category = coalesce(t.auto_category, t.category), category = p_category
     WHERE t.user_id = v_uid AND norm_recipient(t.counterparty) = ANY(p_keys) AND t.category <> p_category;
    GET DIAGNOSTICS v_updated = ROW_COUNT;
    UPDATE users SET last_ingest_at = now() WHERE id = v_uid;
    RETURN v_updated;
END;
$$;

CREATE OR REPLACE FUNCTION remove_recipient_rules(p_keys text[]) RETURNS integer
    LANGUAGE plpgsql SECURITY DEFINER SET search_path = app, pg_catalog, pg_temp
AS $$
DECLARE
    v_uid uuid := current_user_id();
    v_updated integer;
BEGIN
    IF v_uid IS NULL THEN
        RAISE EXCEPTION 'user context required' USING ERRCODE = 'check_violation';
    END IF;
    IF p_keys IS NULL OR cardinality(p_keys) < 1 OR cardinality(p_keys) > 200 THEN
        RAISE EXCEPTION 'invalid recipient list' USING ERRCODE = 'check_violation';
    END IF;
    DELETE FROM recipient_rules WHERE user_id = v_uid AND recipient_key = ANY(p_keys);
    UPDATE transactions t
       SET category = coalesce(t.auto_category, t.category)
     WHERE t.user_id = v_uid AND norm_recipient(t.counterparty) = ANY(p_keys)
       AND t.auto_category IS NOT NULL AND t.category <> t.auto_category;
    GET DIAGNOSTICS v_updated = ROW_COUNT;
    UPDATE users SET last_ingest_at = now() WHERE id = v_uid;
    RETURN v_updated;
END;
$$;

DROP FUNCTION IF EXISTS begin_import(uuid, text, bytea, text, bigint, integer);
DROP FUNCTION IF EXISTS append_import_batch(uuid, uuid, integer, integer, jsonb, integer);
DROP FUNCTION IF EXISTS finalize_import(uuid, uuid);
DROP FUNCTION IF EXISTS start_import(uuid, uuid, integer, integer, integer);
DROP FUNCTION IF EXISTS complete_import_batch(uuid, uuid, uuid, integer, integer);
DROP FUNCTION IF EXISTS claim_finished_imports(integer);
DROP FUNCTION IF EXISTS fail_import_batch(uuid, uuid, uuid, text, integer);
DROP FUNCTION IF EXISTS claim_import_batches(integer);

REVOKE ALL ON ALL TABLES IN SCHEMA app FROM PUBLIC;
REVOKE ALL ON ALL FUNCTIONS IN SCHEMA app FROM PUBLIC;
REVOKE ALL ON users FROM pp_api, pp_worker;
GRANT USAGE ON SCHEMA app TO pp_api, pp_worker, pp_query;

GRANT SELECT (id, status, consent_version, consent_at, daily_summary, weekly_summary, monthly_summary,
              private_summaries, reminders, business_mode, voice_notes,
              import_sealed_at, last_ingest_at, created_at) ON users TO pp_api;
GRANT SELECT (id, wa_jid_enc, status, consent_version, consent_at, daily_summary, weekly_summary, monthly_summary,
              private_summaries, reminders, business_mode, voice_notes, is_admin, pin_verified_until, pin_locked_until, pending_command,
              pending_command_expires, pending_action, pending_action_expires, import_sealed_at,
              last_ingest_at, llm_used_on, llm_used_count, created_at, last_seen_at) ON users TO pp_worker;
GRANT UPDATE (consent_version, consent_at, daily_summary, weekly_summary, monthly_summary,
              private_summaries, reminders, business_mode, voice_notes, pending_command,
              pending_command_expires, pending_action, pending_action_expires) ON users TO pp_worker;

GRANT SELECT ON transactions TO pp_api, pp_query;
GRANT SELECT, INSERT, UPDATE ON transactions TO pp_worker;
GRANT SELECT ON budgets TO pp_api, pp_query;
GRANT SELECT, INSERT, UPDATE, DELETE ON budgets TO pp_worker;
GRANT SELECT ON budget_alerts TO pp_api;
GRANT SELECT, INSERT ON budget_alerts TO pp_worker;
GRANT SELECT ON imports TO pp_api, pp_worker;
GRANT SELECT, UPDATE ON import_batches TO pp_worker;
GRANT SELECT, INSERT, UPDATE, DELETE ON anomaly_baselines TO pp_worker;
GRANT SELECT, INSERT, UPDATE, DELETE ON anomalies TO pp_worker;
GRANT SELECT ON outbox TO pp_worker;
GRANT SELECT, INSERT, UPDATE, DELETE ON savings_goals TO pp_worker;
GRANT SELECT ON savings_goals TO pp_api;
GRANT SELECT, INSERT, UPDATE ON usage_daily TO pp_worker;
GRANT SELECT, INSERT, DELETE ON inbound_dedupe TO pp_worker;
GRANT INSERT ON audit_log TO pp_api, pp_worker;

GRANT EXECUTE ON FUNCTION set_user_context(uuid, text) TO pp_api, pp_worker;
GRANT EXECUTE ON FUNCTION current_user_id() TO pp_api, pp_worker, pp_query;
GRANT EXECUTE ON FUNCTION exchange_link(bytea, bytea, integer) TO pp_api;
GRANT EXECUTE ON FUNCTION resolve_session(bytea, integer) TO pp_api;
GRANT EXECUTE ON FUNCTION peek_link_token(bytea, text) TO pp_api;
GRANT EXECUTE ON FUNCTION consume_link_token(bytea, text) TO pp_api;
GRANT EXECUTE ON FUNCTION lock_user(uuid) TO pp_worker;
GRANT EXECUTE ON FUNCTION touch_ingest(uuid) TO pp_worker;
GRANT EXECUTE ON FUNCTION issue_link_token(uuid, bytea, integer, text) TO pp_api, pp_worker;
GRANT EXECUTE ON FUNCTION delete_current_user() TO pp_api, pp_worker;
GRANT EXECUTE ON FUNCTION identify_user(bytea[], text) TO pp_worker;
GRANT EXECUTE ON FUNCTION register_user(bytea[], text, text, boolean, integer) TO pp_worker;
GRANT EXECUTE ON FUNCTION consume_llm_quota(uuid, integer) TO pp_worker;
GRANT EXECUTE ON FUNCTION list_users_for(text) TO pp_worker;
GRANT EXECUTE ON FUNCTION enqueue_outbox(uuid, text, text, text) TO pp_worker;
GRANT EXECUTE ON FUNCTION outbox_has(uuid, text) TO pp_worker;
GRANT EXECUTE ON FUNCTION claim_outbox(integer) TO pp_worker;
GRANT EXECUTE ON FUNCTION ack_outbox(bigint, boolean) TO pp_worker;
GRANT EXECUTE ON FUNCTION purge_expired() TO pp_worker;
GRANT SELECT (id, user_id, label, created_at, last_seen_at, last_sync_at, saved_total, queued_total, revoked_at) ON devices TO pp_worker;
GRANT EXECUTE ON FUNCTION issue_device_code(uuid, bytea, integer) TO pp_worker;
GRANT EXECUTE ON FUNCTION device_code_info(bytea) TO pp_api;
GRANT EXECUTE ON FUNCTION redeem_device_code(bytea, bytea, text, boolean, text) TO pp_api;
GRANT EXECUTE ON FUNCTION device_pin_info(bytea) TO pp_api;
GRANT EXECUTE ON FUNCTION device_pin(bytea, boolean, text) TO pp_api;
GRANT EXECUTE ON FUNCTION admin_invite(uuid, bytea, text, integer, integer) TO pp_worker;
GRANT EXECUTE ON FUNCTION admin_invites(uuid) TO pp_worker;
GRANT EXECUTE ON FUNCTION admin_revoke_invites(uuid, text) TO pp_worker;
GRANT EXECUTE ON FUNCTION admin_users(uuid, text) TO pp_worker;
GRANT EXECUTE ON FUNCTION admin_note(uuid, uuid, text) TO pp_worker;
GRANT EXECUTE ON FUNCTION admin_reset_pin(uuid, uuid) TO pp_worker;
GRANT EXECUTE ON FUNCTION admin_usage(uuid) TO pp_worker;
GRANT EXECUTE ON FUNCTION device_info(bytea, boolean) TO pp_api;
GRANT EXECUTE ON FUNCTION revoke_device_key(bytea) TO pp_api;
GRANT EXECUTE ON FUNCTION revoke_device(uuid, uuid) TO pp_worker;
GRANT EXECUTE ON FUNCTION queue_device_batch(bytea, jsonb, integer, integer, integer) TO pp_api;
GRANT EXECUTE ON FUNCTION claim_device_batches(integer) TO pp_worker;
GRANT EXECUTE ON FUNCTION complete_device_batch(uuid, uuid, integer) TO pp_worker;
GRANT EXECUTE ON FUNCTION fail_device_batch(uuid, uuid, text, integer) TO pp_worker;
GRANT EXECUTE ON FUNCTION device_work_pending(uuid) TO pp_worker;
GRANT SELECT, INSERT, UPDATE, DELETE ON recipient_rules TO pp_worker;
GRANT SELECT ON recipient_rules TO pp_api;
GRANT EXECUTE ON FUNCTION norm_recipient(text) TO pp_api, pp_worker;
GRANT EXECUTE ON FUNCTION set_recipient_rules(text[], text) TO pp_worker;
GRANT EXECUTE ON FUNCTION remove_recipient_rules(text[]) TO pp_worker;


ALTER TABLE transactions DROP CONSTRAINT IF EXISTS transactions_type_check;
ALTER TABLE transactions ADD CONSTRAINT transactions_type_check
    CHECK (type IN ('credit', 'debit', 'payment', 'withdrawal', 'transfer', 'airtime', 'refund', 'fuliza', 'fuliza_repay',
                    'savings_out', 'savings_in', 'balance'));


UPDATE transactions SET type = 'refund', category = 'refunds'
WHERE type = 'credit' AND counterparty = 'M-Pesa Reversal';
