-- Sinistres : chaque accident devient un dossier suivi jusqu'à l'indemnisation.
--
-- Le dossier s'ouvre tout seul quand un chauffeur signale un accident (incident « accident »), ou à la
-- main dans l'espace client. Le chauffeur répond sur Telegram par boutons (tiers, blessés, constat) et
-- ses photos des dégâts sont rangées dans le dossier ; le référent complète la responsabilité,
-- l'assureur, le numéro de dossier, l'état et les montants.
--
-- status : ouvert → declare (à l'assureur) → expertise → reparation → indemnise → clos
-- liability : a_determiner, responsable, non_responsable, partage
-- report : constat rempli sur place (amiable, police, aucun), NULL tant que non renseigné
-- Reste à charge = coût des réparations (+ autres frais) − indemnité reçue.
CREATE TABLE claims (
    id                 uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id          uuid NOT NULL REFERENCES tenants(id),
    incident_id        uuid UNIQUE REFERENCES incidents(id),
    vehicle_id         uuid,
    driver_id          uuid,
    occurred_at        timestamptz NOT NULL,
    location           text,
    description        text,
    third_party        boolean,
    injuries           boolean,
    report             text CHECK (report IN ('amiable', 'police', 'aucun')),
    liability          text NOT NULL DEFAULT 'a_determiner'
                       CHECK (liability IN ('a_determiner', 'responsable', 'non_responsable', 'partage')),
    insurer            text,
    claim_number       text,
    declared_on        date,
    status             text NOT NULL DEFAULT 'ouvert'
                       CHECK (status IN ('ouvert', 'declare', 'expertise', 'reparation', 'indemnise', 'clos')),
    repair_cost_fcfa   numeric(12, 0),
    other_cost_fcfa    numeric(12, 0),
    deductible_fcfa    numeric(12, 0),
    compensation_fcfa  numeric(12, 0),
    closed_on          date,
    driver_step        text,          -- question en cours au chauffeur : tiers, blesses, constat, photos
    created_by         text,
    created_at         timestamptz NOT NULL DEFAULT now(),
    updated_at         timestamptz NOT NULL DEFAULT now(),
    FOREIGN KEY (tenant_id, vehicle_id) REFERENCES vehicles (tenant_id, id),
    FOREIGN KEY (tenant_id, driver_id)  REFERENCES drivers (tenant_id, id)
);
CREATE INDEX claims_period ON claims (tenant_id, occurred_at);
ALTER TABLE claims ENABLE ROW LEVEL SECURITY;
ALTER TABLE claims FORCE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON claims
    USING (tenant_id = current_setting('app.tenant_id', true)::uuid)
    WITH CHECK (tenant_id = current_setting('app.tenant_id', true)::uuid);
GRANT SELECT, INSERT, UPDATE ON claims TO falcon_app;

-- Pièces du sinistre (constat, photos des dégâts, devis, facture, rapport d'expertise) : rangées aussi
-- dans le dossier administratif du véhicule.
ALTER TABLE vehicle_pieces ADD COLUMN claim_id uuid REFERENCES claims(id);
ALTER TABLE vehicle_pieces DROP CONSTRAINT vehicle_pieces_kind_check;
ALTER TABLE vehicle_pieces ADD CONSTRAINT vehicle_pieces_kind_check
    CHECK (kind IN ('facture_achat', 'contrat', 'constat', 'proces_verbal', 'facture_garage', 'autre',
                    'photo_sinistre', 'devis', 'expertise'));
CREATE INDEX vehicle_pieces_claim ON vehicle_pieces (tenant_id, claim_id) WHERE claim_id IS NOT NULL;

-- Le séjour au garage lié au sinistre (immobilisation).
ALTER TABLE garage_stays ADD COLUMN claim_id uuid REFERENCES claims(id);

-- Reprise : les accidents déjà signalés ouvrent leur dossier.
INSERT INTO claims (tenant_id, incident_id, vehicle_id, driver_id, occurred_at, location, description, status,
                    repair_cost_fcfa, closed_on, created_by)
SELECT i.tenant_id, i.id, i.vehicle_id, i.driver_id, coalesce(i.occurred_at, i.created_at), i.location,
       i.description, CASE WHEN i.status = 'clos' THEN 'clos' ELSE 'ouvert' END, i.cost_fcfa,
       CASE WHEN i.status = 'clos' THEN i.created_at::date END, 'migration'
  FROM incidents i
 WHERE i.kind = 'accident';
