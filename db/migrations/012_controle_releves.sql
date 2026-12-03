-- Contrôles des relevés du tableau de bord : empreinte de la photo (même photo renvoyée) et
-- contrôles en échec (photo ancienne d'après le GPS, heure affichée, sonde, jauge).
ALTER TABLE dashboard_readings
    ADD COLUMN file_sha256 text,
    ADD COLUMN anomalies   jsonb NOT NULL DEFAULT '[]';
CREATE INDEX dashboard_readings_sha ON dashboard_readings (tenant_id, file_sha256) WHERE file_sha256 IS NOT NULL;

