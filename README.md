# Falcon Fleet Agent

Agent gestionnaire de flotte : les chauffeurs échangent avec un bot Telegram, l'agent tient
le registre du parc, enregistre les reçus de carburant et les relevés du tableau de bord,
signale les incidents et envoie les alertes d'échéances (documents J-30 / J-15 / J-7,
entretiens selon le kilométrage). Premier client : FALCON (6 véhicules).

Conçu dès le départ pour plusieurs clients : chaque client a son bot, son webhook et ses
données, cloisonnées par PostgreSQL.

## Architecture

| Élément | Rôle |
|---|---|
| `src/falcon_fleet/app.py` | Service web FastAPI, un webhook Telegram par client (`/telegram/{slug}/webhook`), vérifié par secret |
| `agent.py` | Traitement d'un message : activation du chauffeur, reçus, tableau de bord, documents, incidents |
| `extraction.py` | Lecture des photos et PDF par Claude (sortie JSON structurée, seuil de confiance) |
| `rules.py`, `deadlines.py`, `maintenance.py`, `fuel.py` | Règles métier déterministes, paramétrables par client |
| `jobs.py` | Alertes quotidiennes (à lancer chaque matin à 8 h) |
| `store.py` | Accès PostgreSQL (et version en mémoire pour les tests) |
| `db/migrations/001_schema.sql` | Schéma, Row Level Security, rôle applicatif `falcon_app` |

Le modèle ne prend aucune décision : il lit les pièces. Les montants, échéances, alertes et
destinataires sont calculés par le code. En cas de doute (confiance < 90 %, plaque différente
du véhicule du chauffeur, champ manquant), la pièce est mise « à vérifier » et le référent est
prévenu.

### Cloisonnement des clients

- Toutes les tables métier portent `tenant_id` et sont protégées par une politique RLS
  (`FORCE ROW LEVEL SECURITY`).
- L'application se connecte avec `falcon_app`, qui n'est pas propriétaire des tables, et fixe
  le client courant à chaque transaction (`set_config('app.tenant_id', …, true)`).
- Les clés étrangères sont composites `(tenant_id, id)` : une ligne d'un client ne peut pas
  pointer vers le véhicule ou le chauffeur d'un autre.
- `tests/test_postgres_rls.py` vérifie ces garanties sur une vraie base PostgreSQL.

## Contrôle du carburant

**Avances.** Le référent saisit chaque avance dans le bot : `/avance KOUAKOU 50000 wave`
(mode `especes` par défaut, ou `mobile`, `wave`, `om`…). Le chauffeur confirme par OUI ou NON.
Les reçus de carburant validés justifient les avances, la plus ancienne d'abord. `/solde` donne
le reste à justifier (par chauffeur pour le référent, le sien pour un chauffeur). Une avance non
justifiée au bout de 7 jours est relancée, puis tous les 3 jours.

**Contrôles de chaque reçu.** Un reçu qui échoue à un contrôle est mis « à vérifier » : il ne
justifie rien tant que le référent ne l'a pas validé (`/valider RÉF` ou `/rejeter RÉF`, la
référence figure dans l'alerte). Le chauffeur n'est pas mis en cause dans ses messages.

| Contrôle | Données nécessaires |
|---|---|
| Doublon (même photo, ou même numéro de ticket, station et date) | aucune |
| Litres supérieurs au réservoir | `vehicles.tank_capacity_l` |
| Prix au litre différent du prix officiel (± 3 %) | `vehicles.fuel_type` et `settings.fuel_prices` du client |
| Véhicule sans arrêt autour de l'heure du reçu | `vehicles.wialon_unit_id`, jeton Wialon, heure lisible sur le reçu |
| Litres du reçu supérieurs au plein mesuré par la sonde | idem, et une sonde de niveau dans Wialon |

**Bilan du lundi.** Pour chaque véhicule suivi dans Wialon, carburant déclaré sur 14 jours
contre carburant attendu, selon `vehicles.fuel_control` : `km` (litres aux 100 km), `heure`
(litres par heure moteur, pour les engins et groupes) ou `km_heure` (km + heures de ralenti,
pour la circulation urbaine). La variation du niveau mesurée par la sonde est déduite.
Les heures moteur exigent un vrai capteur de contact dans Wialon.

Prix officiels, par exemple : `{"fuel_prices": {"2026-12": {"super": 875, "gasoil": 715}}}`
dans `tenants.settings` (valeurs à saisir chaque mois ; sans barème, ce contrôle est sauté).
Tous les seuils sont réglables par client dans `settings.rules` (voir `rules.py`).

## Espace client (tableau de bord)

Chaque client consulte sa flotte à l'adresse `https://<service>/espace/<identifiant>` (FALCON :
`/espace/falcon`). Pages rendues par le serveur, sans JavaScript, lisibles sur téléphone.

- **Accès** : créés par FALCON dans `/admin`, fiche du client, section *Accès au tableau de bord*
  (nom, e-mail, rôle, mot de passe provisoire de 12 caractères au moins). La personne choisit son
  mot de passe à la première connexion. Rôle *Consultation* (direction) ou *Gestion* (référent :
  peut aussi valider ou rejeter les reçus à vérifier ; un rejet prévient le chauffeur sur Telegram).
  Réinitialiser le mot de passe ou désactiver l'accès ferme les sessions ouvertes.
- **Vue d'ensemble** (par mois) : éléments à traiter (documents J-30 / J-15 / J-7 ou expirés,
  entretiens, reçus à vérifier, incidents ouverts, avances en retard de justification, écarts de
  consommation), indicateurs, parc, dépenses par véhicule, consommation plein à plein, échéances
  à 60 jours, avances carburant, rapport mensuel des coûts.
- **Dépenses et reçus** : toutes les pièces du mois avec leur statut, leurs contrôles et la photo ;
  export CSV ouvert directement par Excel.
- **Gestion** (rôle Gestion) : le client tient lui-même sa flotte, sans passer par FALCON ni par des
  commandes Telegram : documents (nouvelle échéance), entretiens (« Fait »), chauffeurs et liens
  d'activation, véhicules (immatriculation, carburant, réservoir, référence), avances (le chauffeur
  confirme sur Telegram comme avec `/avance`), clôture des incidents, accès de son équipe. Les
  éléments « À traiter » de la vue d'ensemble ont leur bouton d'action.
- **Affectations** : qui a conduit quel véhicule, et sur quelle période (jour, semaine, mois), par
  véhicule ou par chauffeur : chronologie, affectations du jour, historique avec les km relevés et les
  dépenses comptées pendant chaque affectation, export CSV. L'historique (`driver_assignments`) est
  tenu par la base à chaque changement de véhicule (Gestion > Chauffeurs, changement confirmé depuis
  Telegram) ; un utilisateur Gestion peut ajouter une période passée.
- **Badges Wialon** : les prises de poste par badge (iButton) sont relues dans Wialon chaque matin et à
  l'ouverture de la page Affectations (`resource/get_driver_bindings`). Le chauffeur Wialon est relié
  par le code du badge ou le nom, sinon choisi dans la page. Un badge sur un autre véhicule change
  l'affectation à l'heure du badge. Ressource Wialon des chauffeurs : `settings.wialon_driver_resource`,
  sinon celles dont un badge est affecté à un véhicule du client.
- **Utilisation et garage** : taux d'utilisation = jours ouvrés roulés (plus de
  `rules.utilization_min_km`, 5 km) sur jours ouvrés mesurés (`rules.utilization_workdays`, du lundi
  au samedi), d'après le kilométrage Wialon relevé chaque matin pour la veille (`vehicle_days`).
  Gestion > Garage : entrée, motif, sortie prévue, sortie ; indicateur « Au garage » sur le tableau de
  bord. Un véhicule resté à l'arrêt `rules.garage_idle_workdays` jours ouvrés de suite (2) fait poser
  la question « au garage ? » aux référents, sur Telegram (boutons) et dans les Alertes.
- **Sinistres** : un accident signalé par un chauffeur ouvre un dossier (`claims`, migration 020). Le
  chauffeur répond sur Telegram par boutons (tiers impliqué, blessés, constat) ; « blessés » alerte
  aussitôt les référents. Ses photos des 6 heures suivantes sont rangées dans le dossier (et dans le
  dossier administratif du véhicule), puis le lieu qu'il écrit. Le référent complète dans la page
  Sinistres : responsabilité, assureur, n° de dossier, état (ouvert → déclaré → expertise → réparation
  → indemnisé → clos), réparations, autres frais, franchise, indemnité, pièces, mise au garage.
  Indicateurs de l'année par chauffeur et par véhicule (nombre, part responsable, reste à charge =
  coût − indemnité, jours au garage), export CSV, indicateur « Sinistres » sur le tableau de bord. Un
  dossier peut aussi s'ouvrir à la main : le chauffeur est alors celui affecté au véhicule à cette date.
  Si le chauffeur ne peut pas le signaler (blessé, téléphone cassé), un référent touche « Déclarer un
  accident » dans son menu Telegram, choisit le véhicule, répond aux questions et envoie photos et lieu.
- **Compte FALCON unique** : depuis `/admin`, le tableau « Tableaux de bord » résume chaque client
  (points critiques, à surveiller, reçus à vérifier, dépenses du mois) et « Ouvrir le tableau de
  bord » ouvre son espace avec les droits Gestion, sans identifiant propre au client. Un sélecteur
  en haut de l'espace passe d'un client à l'autre. Les actions sont tracées au nom de
  l'administrateur ; changer son mot de passe ferme les espaces ouverts.
- **Alertes Telegram sans identifiant** : chaque utilisateur crée son lien d'alertes (Gestion >
  Équipe) et l'ouvre sur son téléphone ; il est ajouté aux référents (Gestion) ou à la direction
  (Consultation). Désactiver l'accès retire le téléphone des destinataires.
- **Cloisonnement** : l'adresse et le cookie de session sont propres au client, et chaque lecture
  passe par la Row Level Security de son client (`tests/test_espace.py` le vérifie).

## Mise en ligne (pilote, offres gratuites)

Hébergement : **Render** (service web, région Francfort) et **Neon** (PostgreSQL, région
Francfort). Les alertes de 8 h sont déclenchées par GitHub Actions. Tout est décrit dans
`render.yaml` et `.github/workflows/`.

1. **Neon** : créer un compte, puis un projet en région *AWS Europe Central 1 (Frankfurt)*.
   Copier la chaîne de connexion **directe** (décocher « Connection pooling »).
2. **Render** : créer un compte avec GitHub, puis *New > Blueprint* et choisir ce dépôt.
   Render lit `render.yaml` et demande quatre valeurs : `ADMIN_DATABASE_URL` (chaîne Neon),
   `ANTHROPIC_API_KEY`, `ADMIN_EMAIL` et `ADMIN_INITIAL_PASSWORD` (12 caractères au moins).
   Les autres secrets, dont la clé de chiffrement `SECRETS_KEY`, sont générés par Render.
3. Au démarrage, le service crée les tables, le rôle `falcon_app`, le client FALCON et le premier
   administrateur. Vérifier `https://<service>.onrender.com/health`.
4. **Administration** : ouvrir `https://<service>.onrender.com/admin`, se connecter, changer le mot
   de passe (*Compte*), puis dans la fiche FALCON coller le jeton du bot Telegram (il est vérifié,
   chiffré et le bot est branché), le jeton Wialon, et importer le groupe Wialon « FALCON ».
5. **GitHub** (*Settings > Secrets and variables > Actions*) : secret `JOBS_SECRET` (copié depuis
   Render) et variable `SERVICE_URL` (`https://<service>.onrender.com`).

### Tester soi-même

1. Ouvrir le bot dans Telegram et écrire « bonjour » : il répond qu'il ne vous connaît pas et
   donne votre **identifiant Telegram**.
2. Dans l'espace d'administration, fiche FALCON : coller cet identifiant dans *Référents*, puis
   ajouter un chauffeur d'essai rattaché à un véhicule. Sa ligne affiche un lien d'activation
   `https://t.me/<bot>?start=<code>`.
3. Ouvrir ce lien : vous êtes inscrit comme chauffeur d'essai, et vous recevez aussi les messages
   du référent.
4. Envoyer une photo de reçu de carburant, une photo du tableau de bord, un message « panne de
   batterie », puis `/echeances`.

Une fois les tests finis, désactiver le chauffeur d'essai dans l'administration.

Limites de l'offre gratuite : le service s'endort après 15 minutes sans activité. Il se garde
lui-même éveillé dans la plage `KEEPALIVE_HOURS` (24 h/24 dans `render.yaml`, 744 h par mois sur
les 750 h gratuites : le compte Render ne doit héberger que ce service). Hors de cette plage, ou
après un redéploiement avant le premier message, le premier message attend le redémarrage ; 0,5 Go de base
chez Neon, ce qui suffit pour plusieurs milliers de photos de reçus.

Passage en payant : changer d'offre dans les tableaux de bord Render et Neon. Aucune
modification du code ni des données.

## Secrets

Aucun secret dans le dépôt, dans la base ou dans les échanges du projet. Ils sont fournis par
l'environnement (coffre de l'hébergeur ou fichier `.env` local, ignoré par git) :

| Variable | Contenu |
|---|---|
| `ADMIN_DATABASE_URL` | Connexion du propriétaire de la base, pour les migrations |
| `FALCON_APP_PASSWORD` | Mot de passe du rôle `falcon_app` (l'URL applicative en est dérivée) |
| `DATABASE_URL` | Facultatif : connexion explicite avec le rôle `falcon_app` |
| `JOBS_SECRET` | Protège le déclenchement des alertes du jour (`POST /jobs/daily`) |
| `SEED_TENANTS` | Clients créés au démarrage, ex. `falcon:FALCON` |
| `FILES_BACKEND` | `postgres` (hébergement sans disque) ou `disk` avec `FILES_ROOT` |
| `ANTHROPIC_API_KEY` | Clé de l'API Claude |
| `TELEGRAM_BOT_TOKEN__<SLUG>` | Facultatif, à la place de l'espace d'administration : jeton du bot du client |
| `TELEGRAM_WEBHOOK_SECRET__<SLUG>` | Secret aléatoire vérifié à chaque appel du webhook |
| `FILES_ROOT` | Dossier des pièces si `FILES_BACKEND=disk` (défaut `./data/pieces`) |
| `WIALON_TOKEN__<SLUG>` | Facultatif : jeton Wialon du client (contrôles GPS, sonde, heures moteur) ; avec le droit de modifier les compteurs, le compteur kilométrique est recalé sur les photos du tableau de bord |
| `SECRETS_KEY` | Clé maîtresse qui chiffre les jetons saisis dans l'espace d'administration. Ne jamais la changer |
| `ADMIN_EMAIL`, `ADMIN_INITIAL_PASSWORD` | Premier administrateur, créé par `migrate` s'il n'existe pas |

Voir `.env.example`.

Les jetons des clients peuvent aussi être saisis dans l'espace d'administration : ils sont alors
chiffrés en base avec `SECRETS_KEY` et ne sont plus jamais réaffichés. Une variable
d'environnement, si elle existe, reste prioritaire sur le jeton enregistré.

## Espace d'administration

Adresse : `https://<service>/admin`. Il permet à l'équipe FALCON de brancher et paramétrer chaque
client sans toucher à l'hébergement :

1. **Nouveau client** : identifiant court (`kouassi`) et raison sociale.
2. **Bot Telegram** : coller le jeton donné par @BotFather. Il est vérifié, chiffré, et le webhook
   `https://<service>/telegram/<client>/webhook` est branché avec un secret généré.
3. **Paramètres** : fuseau horaire, référents et direction (identifiants Telegram), prix officiels
   du mois, échéances des documents, seuils d'écart de consommation, de prix et de délai des avances.
4. **Wialon** : jeton (lecture, plus le droit de modifier les compteurs pour le recalage du kilométrage), puis import des véhicules d'un groupe Wialon.
5. **Véhicules** : carburant, réservoir, consommation de référence (L/100 km et L/h), mode de
   contrôle (`km`, `heure`, `km_heure`).
6. **Chauffeurs** : chaque chauffeur reçoit un lien d'activation `t.me/<bot>?start=<code>` à usage
   unique. Un nouveau lien détache l'ancien téléphone.

Sécurité : mots de passe hachés (scrypt), session signée valable 8 h et fermée par un changement de mot de passe, cookie HttpOnly et
SameSite=Strict, jeton anti-falsification sur chaque formulaire, blocage de 15 minutes après
5 échecs de connexion. Les données de chaque client restent cloisonnées par la Row Level Security.

## Installation

```bash
python -m venv .venv && . .venv/bin/activate
pip install -e . pytest
export ADMIN_DATABASE_URL=… FALCON_APP_PASSWORD=… SEED_TENANTS=falcon:FALCON
python -m falcon_fleet migrate   # tables, rôle falcon_app, client FALCON (idempotent)
```

## Commandes

```bash
python -m falcon_fleet check-bot falcon                   # vérifie le jeton du bot
python -m falcon_fleet poll falcon                        # développement, sans webhook
python -m falcon_fleet set-webhook falcon https://domaine # enregistre le webhook
python -m falcon_fleet serve --migrate                    # service web (+ migrations)
python -m falcon_fleet daily                              # alertes du jour (planifier à 8 h)
```

## Tests

```bash
pytest -q
```

Le test PostgreSQL démarre une instance jetable si `initdb` est installé, sinon il est ignoré.
