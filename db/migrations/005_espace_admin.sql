-- Espace d'administration : comptes administrateurs FALCON et jetons chiffrés de chaque client.

CREATE TABLE admin_users (
    id             uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    email          text NOT NULL UNIQUE CHECK (email = lower(email)),
    password_hash  text NOT NULL,
    active         boolean NOT NULL DEFAULT true,
    created_at     timestamptz NOT NULL DEFAULT now(),
    last_login_at  timestamptz
);
GRANT SELECT, INSERT, UPDATE ON admin_users TO falcon_app;

-- Jetons des clients, chiffrés par l'application (clé SECRETS_KEY, hors de la base).
CREATE TABLE tenant_secrets (
    tenant_id   uuid NOT NULL REFERENCES tenants(id),
    kind        text NOT NULL CHECK (kind IN ('telegram_bot_token', 'telegram_webhook_secret', 'wialon_token')),
    ciphertext  text NOT NULL,
    updated_at  timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (tenant_id, kind)
);
ALTER TABLE tenant_secrets ENABLE ROW LEVEL SECURITY;
ALTER TABLE tenant_secrets FORCE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON tenant_secrets
    USING (tenant_id = current_setting('app.tenant_id', true)::uuid)
    WITH CHECK (tenant_id = current_setting('app.tenant_id', true)::uuid);
GRANT SELECT, INSERT, UPDATE, DELETE ON tenant_secrets TO falcon_app;

-- L'espace admin crée et paramètre les clients.
ALTER TABLE tenants ADD COLUMN telegram_bot_username text;
ALTER TABLE tenants ADD COLUMN active boolean NOT NULL DEFAULT true;
GRANT INSERT, UPDATE ON tenants TO falcon_app;

-- Une unité Wialon ne correspond qu'à un véhicule du client (imports simultanés sans doublon).
CREATE UNIQUE INDEX vehicles_wialon_unit ON vehicles (tenant_id, wialon_unit_id) WHERE wialon_unit_id IS NOT NULL;
