-- Contrôle du carburant : avances aux chauffeurs, contrôles des reçus, mode de consommation.

-- Caractéristiques utiles aux contrôles, par véhicule.
ALTER TABLE vehicles
    ADD COLUMN fuel_type          text CHECK (fuel_type IN ('super', 'gasoil')),
    ADD COLUMN tank_capacity_l    numeric(6, 1) CHECK (tank_capacity_l > 0),
    -- Consommation de référence au ralenti (moteur tournant, véhicule à l'arrêt) ou, pour un
    -- engin, consommation horaire de travail.
    ADD COLUMN fuel_reference_l_h numeric(5, 2) CHECK (fuel_reference_l_h > 0),
    -- km : litres aux 100 km ; heure : litres par heure moteur (engins, groupes) ;
    -- km_heure : kilomètres + heures de ralenti (véhicules urbains).
    ADD COLUMN fuel_control       text NOT NULL DEFAULT 'km' CHECK (fuel_control IN ('km', 'heure', 'km_heure'));

-- Données lues sur le reçu et résultat des contrôles.
ALTER TABLE expenses
    ADD COLUMN receipt_number  text,
    ADD COLUMN receipt_time    time,
    ADD COLUMN file_sha256     text,
    ADD COLUMN anomalies       jsonb NOT NULL DEFAULT '[]'::jsonb,
    ADD COLUMN reviewed_at     timestamptz;

-- Avances de carburant remises aux chauffeurs.
CREATE TABLE fuel_advances (
    id            uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id     uuid NOT NULL REFERENCES tenants(id),
    driver_id     uuid NOT NULL,
    amount_fcfa   numeric(12, 0) NOT NULL CHECK (amount_fcfa > 0),
    given_on      date NOT NULL,
    method        text NOT NULL DEFAULT 'especes' CHECK (method IN ('especes', 'mobile_money', 'autre')),
    given_by      bigint,
    -- en_attente : le chauffeur n'a pas encore confirmé ; contestee : il dit ne pas l'avoir reçue.
    status        text NOT NULL DEFAULT 'en_attente' CHECK (status IN ('en_attente', 'confirmee', 'contestee', 'annulee')),
    confirmed_at  timestamptz,
    created_at    timestamptz NOT NULL DEFAULT now(),
    UNIQUE (tenant_id, id),
    FOREIGN KEY (tenant_id, driver_id) REFERENCES drivers (tenant_id, id)
);

ALTER TABLE fuel_advances ENABLE ROW LEVEL SECURITY;
ALTER TABLE fuel_advances FORCE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON fuel_advances
    USING (tenant_id = current_setting('app.tenant_id', true)::uuid)
    WITH CHECK (tenant_id = current_setting('app.tenant_id', true)::uuid);
GRANT SELECT, INSERT, UPDATE ON fuel_advances TO falcon_app;

-- Nouveaux types d'alerte suivis une seule fois par étape.
ALTER TABLE alerts_sent DROP CONSTRAINT alerts_sent_kind_check;
ALTER TABLE alerts_sent ADD CONSTRAINT alerts_sent_kind_check
    CHECK (kind IN ('document', 'maintenance', 'carburant', 'justificatif', 'avance'));

-- Une même photo ne peut être comptée qu'une fois, même si deux envois arrivent en même temps :
-- le second est enregistré sans empreinte, comme doublon à vérifier.
CREATE UNIQUE INDEX expenses_file_sha256 ON expenses (tenant_id, file_sha256)
    WHERE file_sha256 IS NOT NULL AND status <> 'rejete';
