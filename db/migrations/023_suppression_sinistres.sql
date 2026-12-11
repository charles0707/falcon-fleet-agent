-- Suppression d'un faux sinistre (déclaré pendant les essais ou par erreur) depuis l'espace client,
-- par un utilisateur Gestion. Le dossier, ses pièces et l'incident « accident » qui l'a ouvert sont
-- effacés ; un séjour au garage lié est conservé mais détaché. La suppression reste tracée dans audit_log.
GRANT DELETE ON claims, vehicle_pieces TO falcon_app;
