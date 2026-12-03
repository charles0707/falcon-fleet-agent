-- Modèle du véhicule (DOKKER, GREAT WALL…), pour comparer sa consommation à celle des véhicules du
-- même modèle. Vide : le modèle est déduit du libellé (texte après le dernier « · » ou « / »).
ALTER TABLE vehicles ADD COLUMN model text;
