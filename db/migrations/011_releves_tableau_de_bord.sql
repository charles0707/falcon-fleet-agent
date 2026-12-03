-- Relevés du tableau de bord envoyés en photo par les chauffeurs : date et heure, kilométrage,
-- niveau de carburant et voyants. Chaque photo lue laisse une ligne, même si le kilométrage n'a pas
-- été retenu (compteur qui recule, autre véhicule) : recorded l'indique.
CREATE TABLE dashboard_readings (
    id              uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id       uuid NOT NULL REFERENCES tenants(id),
    vehicle_id      uuid,
    driver_id       uuid,
    read_at         timestamptz NOT NULL,
    odometer_km     numeric(10, 1),
    fuel_level_pct  smallint CHECK (fuel_level_pct BETWEEN 0 AND 100),
    warning_lights  text[] NOT NULL DEFAULT '{}',
    file_key        text,
    recorded        boolean NOT NULL DEFAULT false,
    created_at      timestamptz NOT NULL DEFAULT now(),
    FOREIGN KEY (tenant_id, vehicle_id) REFERENCES vehicles (tenant_id, id),
    FOREIGN KEY (tenant_id, driver_id) REFERENCES drivers (tenant_id, id)
);
CREATE INDEX dashboard_readings_vehicle ON dashboard_readings (tenant_id, vehicle_id, read_at DESC);

ALTER TABLE dashboard_readings ENABLE ROW LEVEL SECURITY;
ALTER TABLE dashboard_readings FORCE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON dashboard_readings
    USING (tenant_id = current_setting('app.tenant_id', true)::uuid)
    WITH CHECK (tenant_id = current_setting('app.tenant_id', true)::uuid);
GRANT SELECT, INSERT ON dashboard_readings TO falcon_app;

-- Dernier niveau de carburant connu, affiché dans le Parc.
ALTER TABLE vehicles ADD COLUMN fuel_level_pct smallint, ADD COLUMN fuel_level_at timestamptz;
