-- Lieu des pleins : quand le reçu n'indique pas le quartier, il est déduit de la position GPS du plein
-- (adresse OpenStreetMap, choix de CHARLES le 14/12/2026). station_place_source : « recu » = lu sur le
-- reçu, « osm » = adresse OpenStreetMap de la position. station_lookup_at : dernier essai de position ou
-- d'adresse (Wialon ou OpenStreetMap indisponible : nouvel essai le lendemain).
ALTER TABLE expenses ADD COLUMN IF NOT EXISTS station_place_source text
    CHECK (station_place_source IN ('recu', 'osm'));
ALTER TABLE expenses ADD COLUMN IF NOT EXISTS station_lookup_at timestamptz;
UPDATE expenses SET station_place_source = 'recu' WHERE station_place IS NOT NULL AND station_place_source IS NULL;
