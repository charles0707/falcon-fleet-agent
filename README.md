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

## Secrets

Aucun secret dans le dépôt, dans la base ou dans les échanges du projet. Ils sont fournis par
l'environnement (coffre de l'hébergeur ou fichier `.env` local, ignoré par git) :

| Variable | Contenu |
|---|---|
| `DATABASE_URL` | Connexion PostgreSQL avec le rôle `falcon_app` |
| `ANTHROPIC_API_KEY` | Clé de l'API Claude |
| `TELEGRAM_BOT_TOKEN__<SLUG>` | Jeton du bot du client (ex. `TELEGRAM_BOT_TOKEN__FALCON`) |
| `TELEGRAM_WEBHOOK_SECRET__<SLUG>` | Secret aléatoire vérifié à chaque appel du webhook |
| `FILES_ROOT` | Dossier des pièces reçues (défaut `./data/pieces`) |

Voir `.env.example`.

## Installation

```bash
python -m venv .venv && . .venv/bin/activate
pip install -e . pytest
psql "$ADMIN_DATABASE_URL" -f db/migrations/001_schema.sql
psql "$ADMIN_DATABASE_URL" -c "ALTER ROLE falcon_app PASSWORD '…'"
psql "$ADMIN_DATABASE_URL" -c "INSERT INTO tenants (slug, name) VALUES ('falcon', 'FALCON')"
```

## Commandes

```bash
python -m falcon_fleet check-bot falcon                   # vérifie le jeton du bot
python -m falcon_fleet poll falcon                        # développement, sans webhook
python -m falcon_fleet set-webhook falcon https://domaine # enregistre le webhook
python -m falcon_fleet serve --port 8000                  # service web
python -m falcon_fleet daily                              # alertes du jour (planifier à 8 h)
```

## Tests

```bash
pytest -q
```

Le test PostgreSQL démarre une instance jetable si `initdb` est installé, sinon il est ignoré.
