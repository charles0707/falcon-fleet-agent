-- Compteur kilométrique Wialon mis à jour depuis le relevé photographié du tableau de bord.
-- wialon_status : fait (compteur écrit), a_valider (écart au-delà du seuil, le référent décide),
-- ignore (le référent a refusé), annule (retour à l'ancienne valeur), erreur (Wialon a refusé).
-- wialon_previous_km garde la valeur Wialon d'avant la mise à jour, pour pouvoir revenir en arrière.
ALTER TABLE dashboard_readings
    ADD COLUMN wialon_status      text CHECK (wialon_status IN ('fait', 'a_valider', 'ignore', 'annule', 'erreur')),
    ADD COLUMN wialon_previous_km numeric,
    ADD COLUMN wialon_updated_at  timestamptz;
CREATE INDEX dashboard_readings_wialon ON dashboard_readings (tenant_id, wialon_status) WHERE wialon_status IS NOT NULL;
GRANT UPDATE (wialon_status, wialon_previous_km, wialon_updated_at) ON dashboard_readings TO falcon_app;
