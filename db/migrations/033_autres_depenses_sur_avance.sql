-- Autres dépenses payées avec l'avance carburant (hébergement, péage, réparation…) : le chauffeur déclare la
-- part payée avec l'avance sur son reçu, le référent l'accepte (Oui / Non / Autre montant). Même circuit que la
-- monnaie rendue : seules les parts acceptées justifient l'avance.
ALTER TABLE advance_returns ADD COLUMN IF NOT EXISTS kind text NOT NULL DEFAULT 'monnaie';
ALTER TABLE advance_returns DROP CONSTRAINT IF EXISTS advance_returns_kind_check;
ALTER TABLE advance_returns ADD CONSTRAINT advance_returns_kind_check CHECK (kind IN ('monnaie', 'depense'));
ALTER TABLE advance_returns ADD COLUMN IF NOT EXISTS expense_id uuid;
ALTER TABLE advance_returns ADD COLUMN IF NOT EXISTS label text;
CREATE INDEX IF NOT EXISTS advance_returns_expense ON advance_returns (tenant_id, expense_id)
    WHERE expense_id IS NOT NULL;
