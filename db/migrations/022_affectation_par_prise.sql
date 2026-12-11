-- Affectation par la prise du véhicule : quand un chauffeur déclare « Je prends le véhicule » sur
-- Telegram, il devient le chauffeur affecté à ce véhicule, à l'heure de la prise. L'historique
-- (driver_assignments) suit donc les clés : durée de chaque affectation, kilomètres et carburant de la
-- période sont attribués au chauffeur qui a réellement le véhicule.
--
-- source 'garde' : période ouverte par une prise de véhicule. Comme pour les badges Wialon, l'application
-- écrit elle-même l'historique à l'heure réelle de la prise ; le déclencheur ne double pas l'écriture.
ALTER TABLE driver_assignments DROP CONSTRAINT driver_assignments_source_check;
ALTER TABLE driver_assignments ADD CONSTRAINT driver_assignments_source_check
    CHECK (source IN ('reprise', 'espace', 'telegram', 'periode', 'admin', 'wialon', 'garde'));

CREATE OR REPLACE FUNCTION track_driver_assignment() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
    src text := coalesce(nullif(current_setting('app.assignment_source', true), ''), 'espace');
    who text := nullif(current_setting('app.actor', true), '');
BEGIN
    -- Badges Wialon et prises de véhicule : l'historique est écrit à l'heure réelle de l'événement.
    IF src IN ('wialon', 'garde') THEN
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
