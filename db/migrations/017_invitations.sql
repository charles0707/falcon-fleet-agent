-- Invitation par lien : l'administrateur (ou un utilisateur Gestion) saisit nom, e-mail et rôle, puis
-- envoie un seul lien (WhatsApp, e-mail). La personne y choisit son mot de passe : plus de mot de passe
-- provisoire à transmettre. Lien à usage unique, valable 7 jours ; un nouveau lien sert aussi en cas d'oubli.
ALTER TABLE client_users
    ADD COLUMN invite_code       text,
    ADD COLUMN invite_expires_at timestamptz;
CREATE UNIQUE INDEX client_users_invite_code ON client_users (tenant_id, invite_code)
    WHERE invite_code IS NOT NULL;
