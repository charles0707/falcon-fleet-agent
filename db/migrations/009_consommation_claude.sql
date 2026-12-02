-- Consommation de Claude par le bot : une ligne par lecture de photo (reçu, tableau de bord, document),
-- avec les jetons facturés et le coût estimé d'après les prix publics. Sert au suivi du budget mensuel
-- dans l'espace d'administration et au simulateur de coût selon la taille de la flotte.
CREATE TABLE ai_usage (
    id                     bigserial PRIMARY KEY,
    tenant_id              uuid NOT NULL REFERENCES tenants(id),
    created_at             timestamptz NOT NULL DEFAULT now(),
    model                  text NOT NULL,
    purpose                text NOT NULL,           -- type de pièce lue (recu_carburant, document_vehicule…)
    ok                     boolean NOT NULL,        -- false : lecture refusée, tronquée ou illisible (facturée quand même)
    fallback               boolean NOT NULL DEFAULT false,
    input_tokens           integer NOT NULL DEFAULT 0,
    output_tokens          integer NOT NULL DEFAULT 0,
    cache_creation_tokens  integer NOT NULL DEFAULT 0,
    cache_read_tokens      integer NOT NULL DEFAULT 0,
    cost_usd               numeric(12, 6) NOT NULL DEFAULT 0
);
CREATE INDEX ai_usage_tenant_created ON ai_usage (tenant_id, created_at);

ALTER TABLE ai_usage ENABLE ROW LEVEL SECURITY;
ALTER TABLE ai_usage FORCE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON ai_usage
    USING (tenant_id = current_setting('app.tenant_id', true)::uuid)
    WITH CHECK (tenant_id = current_setting('app.tenant_id', true)::uuid);
GRANT SELECT, INSERT ON ai_usage TO falcon_app;
GRANT USAGE ON SEQUENCE ai_usage_id_seq TO falcon_app;

-- Réglages de la plateforme FALCON (tous clients confondus) : budget mensuel Claude, taux USD → FCFA.
CREATE TABLE platform_settings (
    key         text PRIMARY KEY,
    value       jsonb NOT NULL,
    updated_at  timestamptz NOT NULL DEFAULT now()
);
GRANT SELECT, INSERT, UPDATE ON platform_settings TO falcon_app;
