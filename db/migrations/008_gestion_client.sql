-- Gestion par le client : un utilisateur de l'espace client reçoit les alertes Telegram en ouvrant un
-- lien d'activation (plus d'identifiant Telegram à recopier dans l'espace d'administration).
ALTER TABLE client_users
    ADD COLUMN telegram_link_code text,
    ADD COLUMN telegram_chat_id   bigint;
CREATE UNIQUE INDEX client_users_telegram_link_code ON client_users (tenant_id, telegram_link_code)
    WHERE telegram_link_code IS NOT NULL;
