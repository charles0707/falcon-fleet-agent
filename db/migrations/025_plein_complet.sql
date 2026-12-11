-- Suivi plein à plein : un reçu de carburant dit si le réservoir a été rempli (plein complet) ou non
-- (appoint). NULL = non précisé, compté comme un plein complet (comportement des reçus déjà enregistrés).
-- Le kilométrage du plein est désormais repris de la photo du tableau de bord la plus proche quand le
-- reçu ne le porte pas (colonne odometer_km existante).
ALTER TABLE expenses ADD COLUMN IF NOT EXISTS full_tank boolean;
