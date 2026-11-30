-- Un seul document en vigueur par véhicule et par type : deux envois simultanés ne peuvent pas
-- laisser deux attestations « en vigueur » (la seconde transaction échoue et le chauffeur est invité
-- à renvoyer).
CREATE UNIQUE INDEX vehicle_documents_un_en_vigueur
    ON vehicle_documents (tenant_id, vehicle_id, doc_type)
    WHERE status = 'en_vigueur';
