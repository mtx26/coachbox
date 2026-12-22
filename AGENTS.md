# coachbox — instructions de développement

Réponds toujours en français. Le code et ses commentaires sont en anglais.

- Projet personnel, mono-utilisateur : simplicité et maintenabilité d'abord. Pas de garde-fou,
  d'abstraction, de réglage ni de mécanisme de secours disproportionné ; pas de besoin
  hypothétique. Préfère les capacités natives des dépendances.
- coachbox est indépendant de Tempo : Tempo n'est qu'un destinataire, par son API publique
  (`/v1/operations`, OpenAPI `GET /v1/openapi.json`). Les règles de planification restent dans
  Tempo ; coachbox ne fait que lire, valider et envoyer.
- Claude interprète, le code valide (schémas Pydantic stricts) : il lit chaque e-mail et agit
  par les outils MCP de coachbox (une seule définition, celle du serveur), puis rend un compte
  rendu en sortie structurée. Aucun lecteur à base de règles. Un champ incertain reste vide.
  Le contenu des e-mails est une donnée, jamais journalisé.
- La séance structurée (`coachbox/session.py`) est la source de vérité : Lia et claude.ai ont
  les mêmes outils MCP et les mêmes droits. Dans la passe, le code (`service._check`), pas la
  consigne, limite un e-mail aux séances du coach de sa semaine ou après : jamais une séance
  dite en conversation. Ses schémas restent compatibles avec les outils stricts de l'API
  Claude (un test le vérifie) et ses étapes calquées sur python-garminconnect.
- Seuls les e-mails des expéditeurs exacts, authentifiés par le serveur de réception, sont lus.
- Aucun secret dans le dépôt, les journaux ou l'image ; secrets Docker seulement.
- Validation : `uv run ruff format --check .`, `uv run ruff check .`, `uv run mypy src tests`,
  `uv run pytest -q`. Les tests simulent l'API Claude (appels d'outils rejoués), Tempo,
  IMAP et Garmin, jamais de service réel.
- L'image est construite par la CI, pas en local. Documentation en anglais : README court,
  un sujet par fichier dans docs/, à jour quand le comportement, la configuration ou
  l'exploitation change.
