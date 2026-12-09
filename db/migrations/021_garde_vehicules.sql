-- Garde des véhicules : prise et remise des clés déclarées par le chauffeur sur Telegram.
--
-- Note de service de la Direction : chaque jour, à la prise du véhicule, le chauffeur photographie le
-- tableau de bord et déclare la prise ; à la remise des clés (au gestionnaire des véhicules ou à un autre
-- chauffeur), il reprend la photo. Tant que la remise n'est pas déclarée, le véhicule reste sous sa garde.
--
-- returned_to : gestionnaire, chauffeur (returned_to_driver_id), ou automatique quand la garde est close
-- sans remise déclarée (un autre chauffeur a pris le véhicule, ou le chauffeur en a pris un autre).
CREATE TABLE vehicle_custody (
    id                     uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id              uuid NOT NULL REFERENCES tenants(id),
    vehicle_id             uuid NOT NULL,
    driver_id              uuid NOT NULL,
    taken_at               timestamptz NOT NULL,
    taken_reading_id       uuid REFERENCES dashboard_readings(id),
    taken_km               numeric(10, 0),
    taken_fuel_pct         numeric(5, 1),
    returned_at            timestamptz,
    returned_reading_id    uuid REFERENCES dashboard_readings(id),
    returned_km            numeric(10, 0),
    returned_fuel_pct      numeric(5, 1),
    returned_to            text CHECK (returned_to IN ('gestionnaire', 'chauffeur', 'automatique')),
    returned_to_driver_id  uuid,
    note                   text,
    created_at             timestamptz NOT NULL DEFAULT now(),
    FOREIGN KEY (tenant_id, vehicle_id) REFERENCES vehicles (tenant_id, id),
    FOREIGN KEY (tenant_id, driver_id)  REFERENCES drivers (tenant_id, id),
    FOREIGN KEY (tenant_id, returned_to_driver_id) REFERENCES drivers (tenant_id, id)
);
CREATE INDEX vehicle_custody_period ON vehicle_custody (tenant_id, taken_at);
CREATE INDEX vehicle_custody_open ON vehicle_custody (tenant_id) WHERE returned_at IS NULL;
ALTER TABLE vehicle_custody ENABLE ROW LEVEL SECURITY;
ALTER TABLE vehicle_custody FORCE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON vehicle_custody
    USING (tenant_id = current_setting('app.tenant_id', true)::uuid)
    WITH CHECK (tenant_id = current_setting('app.tenant_id', true)::uuid);
GRANT SELECT, INSERT, UPDATE ON vehicle_custody TO falcon_app;
