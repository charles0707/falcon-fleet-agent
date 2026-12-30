-- Monnaie rendue : le référent peut indiquer la somme réellement reçue (« Autre montant »). amount_fcfa
-- devient alors cette somme ; la somme déclarée par le chauffeur est gardée dans declared_fcfa.
ALTER TABLE advance_returns ADD COLUMN IF NOT EXISTS declared_fcfa numeric(12, 0);
