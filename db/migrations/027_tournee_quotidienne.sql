-- Tournée quotidienne (alertes du matin, relevé d'utilisation, badges, question « au garage ? ») :
-- une ligne par client et par jour local. Elle garantit une seule tournée par jour, qu'elle soit
-- déclenchée par la tâche planifiée GitHub (POST /jobs/daily) ou par la première visite du service
-- après l'heure prévue (le service gratuit dort la nuit).
CREATE TABLE daily_runs (
    tenant_id   uuid NOT NULL REFERENCES tenants(id),
    day         date NOT NULL,
    trigger     text NOT NULL,
    started_at  timestamptz NOT NULL DEFAULT now(),
    -- Vide tant que la tournée n'est pas allée au bout : une tournée interrompue est relancée après 1 h.
    finished_at timestamptz,
    PRIMARY KEY (tenant_id, day)
);

-- Mise en service le 14/12/2026 dans l'après-midi (choix de CHARLES) : la tournée de ce jour-là est
-- notée faite, pour que les alertes en retard ne partent pas d'un bloc en fin de journée.
INSERT INTO daily_runs (tenant_id, day, trigger, finished_at)
SELECT id, DATE '2026-12-14', 'installation', now() FROM tenants;

ALTER TABLE daily_runs ENABLE ROW LEVEL SECURITY;
ALTER TABLE daily_runs FORCE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON daily_runs
    USING (tenant_id = current_setting('app.tenant_id', true)::uuid)
    WITH CHECK (tenant_id = current_setting('app.tenant_id', true)::uuid);
GRANT SELECT, INSERT, UPDATE ON daily_runs TO falcon_app;
