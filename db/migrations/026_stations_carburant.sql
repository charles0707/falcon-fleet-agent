-- Lieux de prise de carburant : réseau et lieu de la station lus sur le reçu, position GPS du véhicule
-- au moment du plein (Wialon). station_located : « recu » = position à l'heure imprimée sur le reçu,
-- « envoi » = dernier arrêt avant l'envoi de la photo (reçu sans heure), NULL = pas de position.
-- Réseaux autorisés par client : tenants.settings.fuel_networks (liste de noms) ; un plein pris dans
-- une autre station part en « à vérifier » (anomalie station_hors_reseau).
ALTER TABLE expenses ADD COLUMN IF NOT EXISTS station_brand text;
ALTER TABLE expenses ADD COLUMN IF NOT EXISTS station_place text;
ALTER TABLE expenses ADD COLUMN IF NOT EXISTS station_lat double precision;
ALTER TABLE expenses ADD COLUMN IF NOT EXISTS station_lon double precision;
ALTER TABLE expenses ADD COLUMN IF NOT EXISTS station_located text
    CHECK (station_located IN ('recu', 'envoi'));
