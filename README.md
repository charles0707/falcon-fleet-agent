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

## Mise en ligne (pilote, offres gratuites)

Hébergement : **Render** (service web, région Francfort) et **Neon** (PostgreSQL, région
Francfort). Les alertes de 8 h sont déclenchées par GitHub Actions. Tout est décrit dans
`render.yaml` et `.github/workflows/`.

1. **Neon** : créer un compte, puis un projet en région *AWS Europe Central 1 (Frankfurt)*.
   Copier la chaîne de connexion **directe** (décocher « Connection pooling »).
2. **Render** : créer un compte avec GitHub, puis *New > Blueprint* et choisir ce dépôt.
   Render lit `render.yaml` et demande trois valeurs :
   `ADMIN_DATABASE_URL` (chaîne Neon), `ANTHROPIC_API_KEY`, `TELEGRAM_BOT_TOKEN__FALCON`.
   Les autres secrets sont générés par Render.
3. Au démarrage, le service crée les tables, le client FALCON et le rôle `falcon_app`, puis
   rattache le bot Telegram à son adresse publique. Vérifier `https://<service>.onrender.com/health`.
4. **GitHub** (*Settings > Secrets and variables > Actions*) : secret `JOBS_SECRET` (copié depuis
   Render) et variable `SERVICE_URL` (`https://<service>.onrender.com`).

### Tester soi-même

1. Ouvrir le bot dans Telegram et écrire « bonjour » : il répond qu'il ne vous connaît pas et
   donne votre **identifiant Telegram**.
2. Dans Render (*Environment*), renseigner `REFERENT_TELEGRAM_IDS__FALCON` avec cet identifiant et
   `TEST_DRIVER_CODE__FALCON` avec un code de votre choix (ex. `essai-7k2q`), puis enregistrer :
   le service redémarre et crée un véhicule « ESSAI · véhicule de test » et un chauffeur d'essai.
3. Ouvrir `https://t.me/falcon_flotte_bot?start=essai-7k2q` : vous êtes inscrit comme chauffeur
   d'essai, et vous recevez aussi les messages du référent.
4. Envoyer une photo de reçu de carburant, une photo du tableau de bord, un message « panne de
   batterie », puis `/echeances`.

Une fois les tests finis, vider `TEST_DRIVER_CODE__FALCON`.

Limites de l'offre gratuite : le service s'endort après 15 minutes sans activité (premier
message après une pause : environ 30 à 60 secondes de délai, sans perte) ; 0,5 Go de base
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
| `TELEGRAM_BOT_TOKEN__<SLUG>` | Jeton du bot du client (ex. `TELEGRAM_BOT_TOKEN__FALCON`) |
| `TELEGRAM_WEBHOOK_SECRET__<SLUG>` | Secret aléatoire vérifié à chaque appel du webhook |
| `FILES_ROOT` | Dossier des pièces si `FILES_BACKEND=disk` (défaut `./data/pieces`) |

Voir `.env.example`.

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
