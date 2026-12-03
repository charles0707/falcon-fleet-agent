-- Changement de véhicule repéré sur la photo du tableau de bord : le kilométrage ne correspond pas au
-- véhicule affecté au chauffeur, mais à un autre véhicule du parc (proposed_vehicle_id).
-- change_status : question (posée au chauffeur), a_confirmer (le chauffeur a dit oui, le référent
-- confirme), confirme (affectation changée, relevé enregistré sur le nouveau véhicule), refuse (par le
-- référent), non (le chauffeur dit ne pas avoir changé de véhicule).
ALTER TABLE dashboard_readings
    ADD COLUMN proposed_vehicle_id uuid,
    ADD COLUMN change_status       text CHECK (change_status IN ('question', 'a_confirmer', 'confirme', 'refuse', 'non')),
    ADD FOREIGN KEY (tenant_id, proposed_vehicle_id) REFERENCES vehicles (tenant_id, id);
CREATE INDEX dashboard_readings_change ON dashboard_readings (tenant_id, driver_id, change_status)
    WHERE change_status IS NOT NULL;
GRANT UPDATE (vehicle_id, recorded, change_status) ON dashboard_readings TO falcon_app;

-- Compteur kilométrique en panne : le kilométrage GPS fait avancer le compteur du véhicule (source gps)
-- jusqu'à la réparation ; l'alerte n'est envoyée qu'une fois par valeur bloquée (compteur_bloque).
-- quota_claude manquait aussi : les alertes de quota de lectures n'étaient pas enregistrées.
ALTER TABLE vehicles DROP CONSTRAINT IF EXISTS vehicles_odometer_source_check;
ALTER TABLE vehicles ADD CONSTRAINT vehicles_odometer_source_check
    CHECK (odometer_source IN ('wialon', 'releve', 'photo', 'gps'));
ALTER TABLE alerts_sent DROP CONSTRAINT alerts_sent_kind_check;
ALTER TABLE alerts_sent ADD CONSTRAINT alerts_sent_kind_check
    CHECK (kind IN ('document', 'maintenance', 'carburant', 'justificatif', 'avance', 'quota_claude', 'compteur_bloque'));
