-- Étape en cours d'une conversation Telegram menée par boutons (par exemple : le référent a choisi
-- « Autre montant » pour une avance et doit maintenant écrire le montant). Une ligne par conversation,
-- effacée une fois l'étape terminée.
CREATE TABLE chat_states (
    tenant_id   uuid NOT NULL REFERENCES tenants(id),
    chat_id     bigint NOT NULL,
    state       jsonb NOT NULL,
    updated_at  timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (tenant_id, chat_id)
);

ALTER TABLE chat_states ENABLE ROW LEVEL SECURITY;
ALTER TABLE chat_states FORCE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON chat_states
    USING (tenant_id = current_setting('app.tenant_id', true)::uuid)
    WITH CHECK (tenant_id = current_setting('app.tenant_id', true)::uuid);
GRANT SELECT, INSERT, UPDATE, DELETE ON chat_states TO falcon_app;
