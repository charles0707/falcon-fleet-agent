-- Véhicules au garage : une ligne par immobilisation (entrée, motif, garage, sortie prévue, sortie).
-- Ouverte (left_on NULL) tant que le véhicule est au garage ; un véhicule n'a qu'un séjour ouvert.
-- incident_id : l'incident (panne, accident) qui a envoyé le véhicule au garage, s'il y en a un.
CREATE TABLE garage_stays (
    id            uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id     uuid NOT NULL REFERENCES tenants(id),
    vehicle_id    uuid NOT NULL,
    entered_on    date NOT NULL,
    reason        text NOT NULL CHECK (reason IN ('panne', 'accident', 'entretien', 'carrosserie', 'pneus', 'autre')),
    garage        text,
    details       text,
    expected_out  date,
    left_on       date,
    incident_id   uuid,
    created_by    text,
    closed_by     text,
    created_at    timestamptz NOT NULL DEFAULT now(),
    CHECK (left_on IS NULL OR left_on >= entered_on),
    CHECK (expected_out IS NULL OR expected_out >= entered_on),
    FOREIGN KEY (tenant_id, vehicle_id) REFERENCES vehicles (tenant_id, id)
);
CREATE UNIQUE INDEX garage_stays_open ON garage_stays (tenant_id, vehicle_id) WHERE left_on IS NULL;
CREATE INDEX garage_stays_period ON garage_stays (tenant_id, entered_on);

-- Utilisation des véhicules, jour par jour (jour local du client), calculée chaque matin d'après Wialon :
-- kilomètres, heures moteur et nombre de messages reçus de la balise (0 : balise muette ce jour-là).
CREATE TABLE vehicle_days (
    tenant_id     uuid NOT NULL REFERENCES tenants(id),
    vehicle_id    uuid NOT NULL,
    day           date NOT NULL,
    km            numeric(8, 1) NOT NULL,
    engine_hours  numeric(5, 2),
    messages      integer NOT NULL,
    computed_at   timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (tenant_id, vehicle_id, day),
    FOREIGN KEY (tenant_id, vehicle_id) REFERENCES vehicles (tenant_id, id)
);

DO $$
DECLARE t text;
BEGIN
    FOREACH t IN ARRAY ARRAY['garage_stays', 'vehicle_days']
    LOOP
        EXECUTE format('ALTER TABLE %I ENABLE ROW LEVEL SECURITY', t);
        EXECUTE format('ALTER TABLE %I FORCE ROW LEVEL SECURITY', t);
        EXECUTE format(
            'CREATE POLICY tenant_isolation ON %I
                 USING (tenant_id = current_setting(''app.tenant_id'', true)::uuid)
                 WITH CHECK (tenant_id = current_setting(''app.tenant_id'', true)::uuid)', t);
    END LOOP;
END $$;
GRANT SELECT, INSERT, UPDATE ON garage_stays, vehicle_days TO falcon_app;
GRANT DELETE ON garage_stays TO falcon_app;

-- Véhicule resté stationné plusieurs jours ouvrés (kilométrage Wialon sous le seuil d'un jour roulé) :
-- l'agent demande au référent s'il est au garage. Confirmé : séjour au garage depuis le premier jour
-- d'arrêt ; refusé : on ne redemande pas pour cet arrêt (une nouvelle question viendra après un
-- prochain arrêt, une fois que le véhicule aura roulé).
CREATE TABLE garage_checks (
    id           uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id    uuid NOT NULL REFERENCES tenants(id),
    vehicle_id   uuid NOT NULL,
    idle_since   date NOT NULL,
    idle_days    integer NOT NULL,
    status       text NOT NULL DEFAULT 'a_confirmer' CHECK (status IN ('a_confirmer', 'confirme', 'refuse')),
    stay_id      uuid REFERENCES garage_stays(id) ON DELETE SET NULL,
    answered_by  text,
    answered_at  timestamptz,
    created_at   timestamptz NOT NULL DEFAULT now(),
    UNIQUE (tenant_id, vehicle_id, idle_since),
    FOREIGN KEY (tenant_id, vehicle_id) REFERENCES vehicles (tenant_id, id)
);
ALTER TABLE garage_checks ENABLE ROW LEVEL SECURITY;
ALTER TABLE garage_checks FORCE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON garage_checks
    USING (tenant_id = current_setting('app.tenant_id', true)::uuid)
    WITH CHECK (tenant_id = current_setting('app.tenant_id', true)::uuid);
GRANT SELECT, INSERT, UPDATE ON garage_checks TO falcon_app;
