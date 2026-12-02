-- Carte de stationnement : nouveau type de document du véhicule (échéance suivie comme les autres).
ALTER TABLE vehicle_documents DROP CONSTRAINT IF EXISTS vehicle_documents_doc_type_check;
ALTER TABLE vehicle_documents ADD CONSTRAINT vehicle_documents_doc_type_check
    CHECK (doc_type IN ('carte_grise', 'assurance', 'visite_technique', 'vignette', 'patente',
                        'carte_stationnement'));
