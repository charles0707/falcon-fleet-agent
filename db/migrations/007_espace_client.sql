-- Espace client : comptes des utilisateurs de chaque client (direction, référent flotte) qui
-- consultent le tableau de bord sous /espace/<client>. Même cloisonnement que les données métier :
-- un compte n'est lisible que dans une transaction où app.tenant_id est celui de son client.

CREATE TABLE client_users (
    id                    uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id             uuid NOT NULL REFERENCES tenants(id),
    email                 text NOT NULL CHECK (email = lower(email)),
    full_name             text NOT NULL,
    -- lecture : consultation seule ; gestion : peut aussi valider ou rejeter les reçus à vérifier.
    role                  text NOT NULL DEFAULT 'lecture' CHECK (role IN ('lecture', 'gestion')),
    password_hash         text NOT NULL,
    -- Mot de passe provisoire donné par FALCON : à changer à la première connexion.
    must_change_password  boolean NOT NULL DEFAULT true,
    active                boolean NOT NULL DEFAULT true,
    created_at            timestamptz NOT NULL DEFAULT now(),
    last_login_at         timestamptz,
    UNIQUE (tenant_id, email),
    UNIQUE (tenant_id, id)
);

ALTER TABLE client_users ENABLE ROW LEVEL SECURITY;
ALTER TABLE client_users FORCE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON client_users
    USING (tenant_id = current_setting('app.tenant_id', true)::uuid)
    WITH CHECK (tenant_id = current_setting('app.tenant_id', true)::uuid);
GRANT SELECT, INSERT, UPDATE ON client_users TO falcon_app;

-- Les pièces sont relues pour être affichées dans l'espace client.
GRANT SELECT ON stored_files TO falcon_app;
