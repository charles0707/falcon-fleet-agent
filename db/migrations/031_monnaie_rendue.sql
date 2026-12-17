-- Monnaie rendue au référent sur les avances carburant : déclarée par le chauffeur, comptée une fois
-- que le référent en a confirmé la réception.
CREATE TABLE IF NOT EXISTS advance_returns (
    id            uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id     uuid NOT NULL REFERENCES tenants(id),
    driver_id     uuid NOT NULL,
    amount_fcfa   numeric(12, 0) NOT NULL CHECK (amount_fcfa > 0),
    returned_on   date NOT NULL,
    status        text NOT NULL DEFAULT 'en_attente' CHECK (status IN ('en_attente', 'confirmee', 'contestee')),
    decided_by    bigint,
    decided_at    timestamptz,
    created_at    timestamptz NOT NULL DEFAULT now(),
    FOREIGN KEY (tenant_id, driver_id) REFERENCES drivers (tenant_id, id)
);
CREATE INDEX IF NOT EXISTS advance_returns_driver ON advance_returns (tenant_id, driver_id, status);

ALTER TABLE advance_returns ENABLE ROW LEVEL SECURITY;
ALTER TABLE advance_returns FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS tenant_isolation ON advance_returns;
CREATE POLICY tenant_isolation ON advance_returns
    USING (tenant_id = current_setting('app.tenant_id', true)::uuid)
    WITH CHECK (tenant_id = current_setting('app.tenant_id', true)::uuid);
GRANT SELECT, INSERT, UPDATE ON advance_returns TO falcon_app;
