-- Dossier administratif de chaque véhicule : les pièces sans échéance (facture d'achat, contrat de
-- leasing ou de crédit, constat d'accident, procès-verbal, facture de garage…) à côté des documents à
-- échéance de vehicle_documents. Une pièce n'est jamais effacée : elle est archivée.
CREATE TABLE vehicle_pieces (
    id           uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id    uuid NOT NULL REFERENCES tenants(id),
    vehicle_id   uuid NOT NULL,
    kind         text NOT NULL CHECK (kind IN ('facture_achat', 'contrat', 'constat', 'proces_verbal',
                                               'facture_garage', 'autre')),
    title        text NOT NULL,
    doc_date     date,
    note         text,
    file_key     text NOT NULL,
    media_type   text NOT NULL,
    added_by     text NOT NULL,
    archived_at  timestamptz,
    created_at   timestamptz NOT NULL DEFAULT now(),
    FOREIGN KEY (tenant_id, vehicle_id) REFERENCES vehicles (tenant_id, id)
);
CREATE INDEX vehicle_pieces_vehicle ON vehicle_pieces (tenant_id, vehicle_id);

ALTER TABLE vehicle_pieces ENABLE ROW LEVEL SECURITY;
ALTER TABLE vehicle_pieces FORCE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON vehicle_pieces
    USING (tenant_id = current_setting('app.tenant_id', true)::uuid)
    WITH CHECK (tenant_id = current_setting('app.tenant_id', true)::uuid);
GRANT SELECT, INSERT, UPDATE ON vehicle_pieces TO falcon_app;
