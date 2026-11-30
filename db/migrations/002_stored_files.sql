-- Pièces reçues (photos, PDF) conservées dans la base : l'hébergement gratuit n'a pas de disque
-- persistant. Même cloisonnement par client que les autres tables.

CREATE TABLE stored_files (
    tenant_id   uuid NOT NULL REFERENCES tenants(id),
    key         text NOT NULL,
    media_type  text NOT NULL,
    size_bytes  integer NOT NULL,
    content     bytea NOT NULL,
    created_at  timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (tenant_id, key)
);

ALTER TABLE stored_files ENABLE ROW LEVEL SECURITY;
ALTER TABLE stored_files FORCE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON stored_files
    USING (tenant_id = current_setting('app.tenant_id', true)::uuid)
    WITH CHECK (tenant_id = current_setting('app.tenant_id', true)::uuid);

GRANT SELECT, INSERT ON stored_files TO falcon_app;
