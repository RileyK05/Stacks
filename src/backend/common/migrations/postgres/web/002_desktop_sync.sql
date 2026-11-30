-- Web edition: desktop sign-in and sync (phase 7).

-- Desktop sign-in is an authorization code with PKCE through a loopback
-- redirect (RFC 8252). A code lives five minutes, works once, and only for
-- the challenge and redirect it was issued with. Stored as a hash, like
-- every token.
CREATE TABLE desktop_auth_codes (
    code_hash       text PRIMARY KEY,
    account_id      uuid NOT NULL REFERENCES accounts (account_id) ON DELETE CASCADE,
    code_challenge  text NOT NULL,
    redirect_uri    text NOT NULL,
    expires_at      timestamptz NOT NULL,
    created_at      timestamptz NOT NULL DEFAULT now()
);

-- A push is idempotent: replaying a batch id returns what the first try
-- returned and changes nothing.
CREATE TABLE sync_batches (
    owner_id    uuid NOT NULL DEFAULT current_owner(),
    device_id   text NOT NULL,
    batch_id    text NOT NULL,
    result      jsonb NOT NULL,
    created_at  timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (owner_id, device_id, batch_id)
);
ALTER TABLE sync_batches ENABLE ROW LEVEL SECURITY;
ALTER TABLE sync_batches FORCE ROW LEVEL SECURITY;
CREATE POLICY sync_batches_owner ON sync_batches
    USING (owner_id = current_owner() OR stacks_system())
    WITH CHECK (owner_id = current_owner() OR stacks_system());
