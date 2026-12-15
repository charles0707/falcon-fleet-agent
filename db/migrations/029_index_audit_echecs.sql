-- Page /admin/erreurs : derniers échecs d'un client par type, sans parcourir tout le journal.
CREATE INDEX IF NOT EXISTS audit_log_tenant_action_at ON audit_log (tenant_id, action, at DESC);
