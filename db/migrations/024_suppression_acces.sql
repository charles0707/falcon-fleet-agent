-- Gestion > Équipe : un utilisateur Gestion peut retirer définitivement un accès (créé par erreur,
-- personne partie). Les actions passées restent dans audit_log (auteur conservé en texte).
GRANT DELETE ON client_users TO falcon_app;
