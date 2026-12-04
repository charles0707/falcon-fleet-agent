-- Historique des affectations chauffeur / véhicule : qui a conduit quel véhicule, et sur quelle période.
--
-- Une ligne par période : ouverte (ended_at NULL) tant que le chauffeur garde le véhicule, fermée dès
-- qu'il en change, le perd ou est désactivé. La base tient l'historique elle-même (déclencheur sur
-- drivers) : aucun chemin de l'application ne peut changer une affectation sans la tracer.
--
-- source : d'où vient la période.
--   reprise   affectation en place à la mise en service de l'historique (début estimé, voir plus bas)
--   espace    saisie dans l'espace client (Gestion > Chauffeurs)
--   telegram  changement de véhicule annoncé par le chauffeur et confirmé par le référent
--   periode   période passée ajoutée après coup par un utilisateur Gestion
--   admin     saisie par FALCON
--   wialon    prise de poste lue par badge (iButton) dans Wialon (à venir)
-- L'application indique la source et l'auteur de la transaction par app.assignment_source et app.actor.
CREATE TABLE driver_assignments (
    id          uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id   uuid NOT NULL REFERENCES tenants(id),
    driver_id   uuid NOT NULL,
    vehicle_id  uuid NOT NULL,
    started_at  timestamptz NOT NULL DEFAULT now(),
    ended_at    timestamptz,
    source      text NOT NULL DEFAULT 'espace'
                CHECK (source IN ('reprise', 'espace', 'telegram', 'periode', 'admin', 'wialon')),
    actor       text,
    ended_by    text,
    created_at  timestamptz NOT NULL DEFAULT now(),
    CHECK (ended_at IS NULL OR ended_at > started_at),
    FOREIGN KEY (tenant_id, driver_id)  REFERENCES drivers (tenant_id, id),
    FOREIGN KEY (tenant_id, vehicle_id) REFERENCES vehicles (tenant_id, id)
);
-- Un chauffeur n'a qu'un véhicule à la fois.
CREATE UNIQUE INDEX driver_assignments_open ON driver_assignments (tenant_id, driver_id) WHERE ended_at IS NULL;
CREATE INDEX driver_assignments_vehicle ON driver_assignments (tenant_id, vehicle_id, started_at);
CREATE INDEX driver_assignments_driver ON driver_assignments (tenant_id, driver_id, started_at);

ALTER TABLE driver_assignments ENABLE ROW LEVEL SECURITY;
ALTER TABLE driver_assignments FORCE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON driver_assignments
    USING (tenant_id = current_setting('app.tenant_id', true)::uuid)
    WITH CHECK (tenant_id = current_setting('app.tenant_id', true)::uuid);
GRANT SELECT, INSERT, UPDATE, DELETE ON driver_assignments TO falcon_app;

CREATE FUNCTION track_driver_assignment() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
    src text := coalesce(nullif(current_setting('app.assignment_source', true), ''), 'espace');
    who text := nullif(current_setting('app.actor', true), '');
BEGIN
    -- Synchronisation des badges Wialon : elle écrit elle-même l'historique, à l'heure réelle du badge.
    IF src = 'wialon' THEN
        RETURN NEW;
    END IF;
    IF TG_OP = 'UPDATE' THEN
        IF NEW.vehicle_id IS NOT DISTINCT FROM OLD.vehicle_id AND NEW.active = OLD.active THEN
            RETURN NEW;
        END IF;
        -- Période ouverte dans la même transaction : rien à garder.
        DELETE FROM driver_assignments
         WHERE tenant_id = NEW.tenant_id AND driver_id = NEW.id AND ended_at IS NULL AND started_at >= now();
        UPDATE driver_assignments SET ended_at = now(), ended_by = who
         WHERE tenant_id = NEW.tenant_id AND driver_id = NEW.id AND ended_at IS NULL;
    END IF;
    IF NEW.active AND NEW.vehicle_id IS NOT NULL THEN
        INSERT INTO driver_assignments (tenant_id, driver_id, vehicle_id, started_at, source, actor)
        VALUES (NEW.tenant_id, NEW.id, NEW.vehicle_id, now(), src, who);
    END IF;
    RETURN NEW;
END $$;

CREATE TRIGGER drivers_assignment_history
    AFTER INSERT OR UPDATE OF vehicle_id, active ON drivers
    FOR EACH ROW EXECUTE FUNCTION track_driver_assignment();

-- Reprise : chaque chauffeur actif déjà affecté ouvre une période. Son début est estimé à la première
-- trace du chauffeur sur ce véhicule (relevé de tableau de bord ou reçu) ; sans trace, à aujourd'hui.
INSERT INTO driver_assignments (tenant_id, driver_id, vehicle_id, started_at, source, actor)
SELECT d.tenant_id, d.id, d.vehicle_id,
       coalesce(least(
           (SELECT min(r.read_at) FROM dashboard_readings r
             WHERE r.tenant_id = d.tenant_id AND r.driver_id = d.id AND r.vehicle_id = d.vehicle_id),
           (SELECT min(e.created_at) FROM expenses e
             WHERE e.tenant_id = d.tenant_id AND e.driver_id = d.id AND e.vehicle_id = d.vehicle_id)), now()),
       'reprise', 'migration'
  FROM drivers d
 WHERE d.active AND d.vehicle_id IS NOT NULL;

-- Badges Wialon (iButton) : le chauffeur Wialon relié à chaque chauffeur, et ses prises de poste.
-- Une session va de l'affectation du badge à une unité jusqu'à la séparation (ou la prise d'une autre
-- unité) ; ended_at NULL tant que le badge est en place. Une prise de poste sur un autre véhicule que celui
-- déclaré change aussi l'affectation du chauffeur (source wialon), à l'heure du badge.
ALTER TABLE drivers
    ADD COLUMN wialon_resource_id bigint,
    ADD COLUMN wialon_driver_id   bigint;
CREATE UNIQUE INDEX drivers_wialon_driver ON drivers (tenant_id, wialon_resource_id, wialon_driver_id)
    WHERE wialon_driver_id IS NOT NULL;

CREATE TABLE driver_badge_sessions (
    id              uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id       uuid NOT NULL REFERENCES tenants(id),
    driver_id       uuid NOT NULL,
    vehicle_id      uuid NOT NULL,
    started_at      timestamptz NOT NULL,
    ended_at        timestamptz,
    synced_at       timestamptz NOT NULL DEFAULT now(),
    UNIQUE (tenant_id, driver_id, started_at),
    CHECK (ended_at IS NULL OR ended_at >= started_at),
    FOREIGN KEY (tenant_id, driver_id)  REFERENCES drivers (tenant_id, id),
    FOREIGN KEY (tenant_id, vehicle_id) REFERENCES vehicles (tenant_id, id)
);
CREATE INDEX driver_badge_sessions_vehicle ON driver_badge_sessions (tenant_id, vehicle_id, started_at);
ALTER TABLE driver_badge_sessions ENABLE ROW LEVEL SECURITY;
ALTER TABLE driver_badge_sessions FORCE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON driver_badge_sessions
    USING (tenant_id = current_setting('app.tenant_id', true)::uuid)
    WITH CHECK (tenant_id = current_setting('app.tenant_id', true)::uuid);
GRANT SELECT, INSERT, UPDATE, DELETE ON driver_badge_sessions TO falcon_app;
