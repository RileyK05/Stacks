-- Web edition: accounts, sessions, metering, own keys (phase 4).
-- Postgres only: the desktop has no accounts. Applied after the shared
-- series (`../NNN_*.sql`), recorded as version 'web-001'.

-- The system scope (ports/actor.system_scope): background loops claiming
-- work across every account. Requests never set it.
CREATE FUNCTION stacks_system() RETURNS boolean LANGUAGE sql STABLE AS
$$ SELECT coalesce(current_setting('stacks.system', true), '') = 'on' $$;

-- Every owner policy from the baseline now also admits the system scope.
DO $$
DECLARE target record;
BEGIN
    FOR target IN
        SELECT tablename FROM pg_policies
        WHERE schemaname = 'public' AND policyname = tablename || '_owner'
    LOOP
        EXECUTE format('DROP POLICY %I ON %I', target.tablename || '_owner', target.tablename);
        EXECUTE format(
            'CREATE POLICY %I ON %I USING (owner_id = current_owner() OR stacks_system())'
            ' WITH CHECK (owner_id = current_owner() OR stacks_system())',
            target.tablename || '_owner', target.tablename
        );
    END LOOP;
END $$;

-- An account is an owner: account_id is the owner_id on every row it owns.
CREATE TABLE accounts (
    account_id          uuid PRIMARY KEY,
    email               text NOT NULL UNIQUE CHECK (email = lower(email)),
    password_hash       text NOT NULL,
    tier                text NOT NULL DEFAULT 'free' CHECK (tier IN ('free', 'paid')),
    email_verified_at   timestamptz,
    password_changed_at timestamptz NOT NULL DEFAULT now(),
    created_at          timestamptz NOT NULL DEFAULT now()
);

-- Opaque random tokens, stored only as SHA-256 hashes. A refresh token
-- belongs to a family: presenting one that was already rotated revokes the
-- whole family (a stolen token is detected the moment either copy is reused).
CREATE TABLE auth_tokens (
    token_hash  text PRIMARY KEY,
    account_id  uuid NOT NULL REFERENCES accounts (account_id) ON DELETE CASCADE,
    kind        text NOT NULL
                CHECK (kind IN ('access', 'refresh', 'verify_email', 'reset_password')),
    client      text NOT NULL DEFAULT 'web' CHECK (client IN ('web', 'desktop')),
    family      uuid,
    expires_at  timestamptz NOT NULL,
    used_at     timestamptz,
    created_at  timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX idx_auth_tokens_account ON auth_tokens (account_id, kind);
CREATE INDEX idx_auth_tokens_family ON auth_tokens (family);

-- Failed sign-ins per key (normalized email, client IP), for the throttle.
CREATE TABLE login_failures (
    key        text NOT NULL,
    failed_at  timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX idx_login_failures ON login_failures (key, failed_at);

-- Everything that costs the project money, append-only (decision 004, as
-- generalized in plan-dual-edition.md "Cost-based tiers"). metered = 1 for
-- platform credits; own-key calls are recorded with metered = 0 and never
-- count against a budget. course_label survives the course's deletion.
CREATE TABLE cost_ledger (
    ledger_id      uuid PRIMARY KEY,
    owner_id       uuid NOT NULL DEFAULT current_owner(),
    kind           text NOT NULL CHECK (kind IN ('tokens', 'storage', 'ingestion')),
    task           text,
    preset         text,
    model          text,
    input_tokens   bigint NOT NULL DEFAULT 0,
    output_tokens  bigint NOT NULL DEFAULT 0,
    bytes          bigint NOT NULL DEFAULT 0,
    metered        integer NOT NULL CHECK (metered IN (0, 1)),
    course_id      uuid,
    course_label   text,
    created_at     timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX idx_cost_ledger_owner ON cost_ledger (owner_id, created_at);

-- The global circuit breaker's counters: platform tokens per period, summed
-- across every account (so it can't be per-owner data).
CREATE TABLE platform_spend (
    period  text PRIMARY KEY,
    tokens  bigint NOT NULL DEFAULT 0
);

-- An account's own provider keys, encrypted at rest with the deployment's
-- master key (security rule 13). Only the last four characters are ever
-- shown again.
CREATE TABLE account_keys (
    owner_id    uuid NOT NULL DEFAULT current_owner(),
    preset      text NOT NULL,
    ciphertext  bytea NOT NULL,
    last4       text NOT NULL,
    updated_at  timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (owner_id, preset)
);

ALTER TABLE accounts ENABLE ROW LEVEL SECURITY;
ALTER TABLE accounts FORCE ROW LEVEL SECURITY;
CREATE POLICY accounts_self ON accounts
    USING (account_id = current_owner() OR stacks_system())
    WITH CHECK (account_id = current_owner() OR stacks_system());

ALTER TABLE auth_tokens ENABLE ROW LEVEL SECURITY;
ALTER TABLE auth_tokens FORCE ROW LEVEL SECURITY;
CREATE POLICY auth_tokens_self ON auth_tokens
    USING (account_id = current_owner() OR stacks_system())
    WITH CHECK (account_id = current_owner() OR stacks_system());

ALTER TABLE login_failures ENABLE ROW LEVEL SECURITY;
ALTER TABLE login_failures FORCE ROW LEVEL SECURITY;
CREATE POLICY login_failures_system ON login_failures
    USING (stacks_system()) WITH CHECK (stacks_system());

ALTER TABLE platform_spend ENABLE ROW LEVEL SECURITY;
ALTER TABLE platform_spend FORCE ROW LEVEL SECURITY;
CREATE POLICY platform_spend_system ON platform_spend
    USING (stacks_system()) WITH CHECK (stacks_system());

ALTER TABLE cost_ledger ENABLE ROW LEVEL SECURITY;
ALTER TABLE cost_ledger FORCE ROW LEVEL SECURITY;
CREATE POLICY cost_ledger_owner ON cost_ledger
    USING (owner_id = current_owner() OR stacks_system())
    WITH CHECK (owner_id = current_owner() OR stacks_system());

ALTER TABLE account_keys ENABLE ROW LEVEL SECURITY;
ALTER TABLE account_keys FORCE ROW LEVEL SECURITY;
CREATE POLICY account_keys_owner ON account_keys
    USING (owner_id = current_owner()) WITH CHECK (owner_id = current_owner());
