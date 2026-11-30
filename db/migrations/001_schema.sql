-- Falcon Fleet Agent — schéma initial
-- Chaque table métier porte tenant_id. L'isolation entre clients est imposée par PostgreSQL
-- (Row Level Security) : l'application se connecte avec le rôle falcon_app, qui n'est pas
-- propriétaire des tables, et fixe le client courant par SET LOCAL app.tenant_id.

CREATE EXTENSION IF NOT EXISTS pgcrypto;

CREATE TABLE tenants (
    id          uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    slug        text NOT NULL UNIQUE CHECK (slug ~ '^[a-z0-9-]+$'),
    name        text NOT NULL,
    timezone    text NOT NULL DEFAULT 'Africa/Abidjan',
    -- Règles métier (voir src/falcon_fleet/rules.py) et contacts (référent, direction)
    settings    jsonb NOT NULL DEFAULT '{}'::jsonb,
    created_at  timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE vehicles (
    id                      uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id               uuid NOT NULL REFERENCES tenants(id),
    label                   text NOT NULL,
    plate                   text,
    make_model              text,
    category                text NOT NULL DEFAULT 'VL' CHECK (category IN ('VL', 'PL', 'autre')),
    department              text,
    wialon_unit_id          bigint,
    odometer_km             numeric(10, 1),
    odometer_source         text CHECK (odometer_source IN ('wialon', 'releve', 'photo')),
    odometer_at             timestamptz,
    fuel_reference_l_100km  numeric(5, 2),
    active                  boolean NOT NULL DEFAULT true,
    UNIQUE (tenant_id, label),
    UNIQUE (tenant_id, id)
);

CREATE TABLE drivers (
    id                  uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id           uuid NOT NULL REFERENCES tenants(id),
    full_name           text NOT NULL,
    wialon_driver_code  text,
    vehicle_id          uuid,
    telegram_user_id    bigint,
    telegram_chat_id    bigint,
    link_code           text,
    info_notice_on      date,
    active              boolean NOT NULL DEFAULT true,
    UNIQUE (tenant_id, telegram_user_id),
    UNIQUE (tenant_id, id)
);
CREATE UNIQUE INDEX drivers_link_code_key ON drivers (tenant_id, link_code) WHERE link_code IS NOT NULL;

CREATE TABLE vehicle_documents (
    id          uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id   uuid NOT NULL REFERENCES tenants(id),
    vehicle_id  uuid NOT NULL,
    doc_type    text NOT NULL CHECK (doc_type IN ('carte_grise', 'assurance', 'visite_technique', 'vignette', 'patente')),
    number      text,
    issuer      text,
    issued_on   date,
    expires_on  date,
    file_key    text,
    status      text NOT NULL DEFAULT 'en_vigueur' CHECK (status IN ('en_vigueur', 'remplace')),
    created_at  timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE maintenance_plans (
    id               uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id        uuid NOT NULL REFERENCES tenants(id),
    vehicle_id       uuid NOT NULL,
    operation        text NOT NULL,
    interval_km      integer CHECK (interval_km > 0),
    interval_months  integer CHECK (interval_months > 0),
    last_done_km     numeric(10, 1),
    last_done_on     date,
    CHECK (interval_km IS NOT NULL OR interval_months IS NOT NULL)
);

CREATE TABLE expenses (
    id                     uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id              uuid NOT NULL REFERENCES tenants(id),
    vehicle_id             uuid,
    driver_id              uuid,
    category               text NOT NULL CHECK (category IN ('carburant', 'peage', 'reparation', 'entretien', 'amende', 'autre')),
    spent_on               date,
    amount_fcfa            numeric(12, 0),
    liters                 numeric(7, 2),
    odometer_km            numeric(10, 1),
    vendor                 text,
    receipt_file_key       text,
    extraction_confidence  numeric(3, 2),
    status                 text NOT NULL DEFAULT 'enregistre' CHECK (status IN ('enregistre', 'a_verifier', 'valide', 'rejete')),
    source_message_id      uuid,
    created_at             timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE incidents (
    id           uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id    uuid NOT NULL REFERENCES tenants(id),
    vehicle_id   uuid,
    driver_id    uuid,
    kind         text NOT NULL CHECK (kind IN ('panne', 'accident', 'amende', 'autre')),
    occurred_at  timestamptz,
    location     text,
    description  text,
    status       text NOT NULL DEFAULT 'ouvert' CHECK (status IN ('ouvert', 'en_cours', 'clos')),
    cost_fcfa    numeric(12, 0),
    created_at   timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE messages (
    id                   uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id            uuid NOT NULL REFERENCES tenants(id),
    channel              text NOT NULL CHECK (channel IN ('telegram', 'whatsapp')),
    direction            text NOT NULL CHECK (direction IN ('in', 'out')),
    driver_id            uuid,
    external_chat_id     text NOT NULL,
    external_message_id  text,
    body                 text,
    media_file_key       text,
    created_at           timestamptz NOT NULL DEFAULT now(),
    -- Telegram peut renvoyer une même mise à jour : l'index rend le traitement idempotent.
    UNIQUE (tenant_id, channel, direction, external_chat_id, external_message_id)
);

-- Une alerte n'est envoyée qu'une fois par objet et par palier (J-30, J-15, J-7, expiré du jour).
CREATE TABLE alerts_sent (
    id         uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id  uuid NOT NULL REFERENCES tenants(id),
    kind       text NOT NULL CHECK (kind IN ('document', 'maintenance', 'carburant', 'justificatif')),
    ref_id     uuid NOT NULL,
    stage      text NOT NULL,
    sent_at    timestamptz NOT NULL DEFAULT now(),
    UNIQUE (tenant_id, kind, ref_id, stage)
);

CREATE TABLE audit_log (
    id         bigserial PRIMARY KEY,
    tenant_id  uuid NOT NULL REFERENCES tenants(id),
    actor      text NOT NULL,
    action     text NOT NULL,
    entity     text NOT NULL,
    entity_id  uuid,
    details    jsonb NOT NULL DEFAULT '{}'::jsonb,
    at         timestamptz NOT NULL DEFAULT now()
);

-- Références entre tables du même client ------------------------------------------------------
-- Les contrôles de clé étrangère ignorent la Row Level Security : une clé simple vers vehicles(id)
-- laisserait une ligne d'un client pointer vers le véhicule d'un autre. Les clés composites
-- (tenant_id, …) l'interdisent au niveau de la base.

ALTER TABLE drivers           ADD FOREIGN KEY (tenant_id, vehicle_id) REFERENCES vehicles (tenant_id, id);
ALTER TABLE vehicle_documents ADD FOREIGN KEY (tenant_id, vehicle_id) REFERENCES vehicles (tenant_id, id);
ALTER TABLE maintenance_plans ADD FOREIGN KEY (tenant_id, vehicle_id) REFERENCES vehicles (tenant_id, id);
ALTER TABLE expenses          ADD FOREIGN KEY (tenant_id, vehicle_id) REFERENCES vehicles (tenant_id, id),
                              ADD FOREIGN KEY (tenant_id, driver_id)  REFERENCES drivers (tenant_id, id);
ALTER TABLE incidents         ADD FOREIGN KEY (tenant_id, vehicle_id) REFERENCES vehicles (tenant_id, id),
                              ADD FOREIGN KEY (tenant_id, driver_id)  REFERENCES drivers (tenant_id, id);
ALTER TABLE messages          ADD FOREIGN KEY (tenant_id, driver_id)  REFERENCES drivers (tenant_id, id);

-- Isolation par client ------------------------------------------------------------------------

DO $$
DECLARE t text;
BEGIN
    FOREACH t IN ARRAY ARRAY['vehicles', 'drivers', 'vehicle_documents', 'maintenance_plans',
                             'expenses', 'incidents', 'messages', 'alerts_sent', 'audit_log']
    LOOP
        EXECUTE format('ALTER TABLE %I ENABLE ROW LEVEL SECURITY', t);
        EXECUTE format('ALTER TABLE %I FORCE ROW LEVEL SECURITY', t);
        EXECUTE format(
            'CREATE POLICY tenant_isolation ON %I
                 USING (tenant_id = current_setting(''app.tenant_id'', true)::uuid)
                 WITH CHECK (tenant_id = current_setting(''app.tenant_id'', true)::uuid)', t);
    END LOOP;
END $$;

-- Le journal d'audit est en ajout seul pour l'application.
DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'falcon_app') THEN
        CREATE ROLE falcon_app LOGIN;
    END IF;
END $$;

GRANT SELECT ON tenants TO falcon_app;
GRANT SELECT, INSERT, UPDATE, DELETE ON vehicles, drivers, vehicle_documents, maintenance_plans,
      expenses, incidents, messages, alerts_sent TO falcon_app;
GRANT SELECT, INSERT ON audit_log TO falcon_app;
GRANT USAGE ON SEQUENCE audit_log_id_seq TO falcon_app;
