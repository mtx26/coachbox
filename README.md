# coachbox

Service personnel et indépendant qui lit les e-mails du coach de course à pied, en extrait les
séances avec Gemini et les envoie à un destinataire par son API. Lia et claude.ai y créent,
modifient et suppriment aussi des séances structurées (échauffement, blocs répétés, allure ou
fréquence cardiaque, récupération, retour au calme). Aujourd'hui, le seul destinataire est
Tempo (planning personnel) : coachbox n'en fait pas partie, il en est un client autorisé par
le jeton d'API, comme tout autre service. coachbox est le seul émetteur de la source `coach`
de Tempo.

## Fonctionnement

Une passe toutes les 30 minutes (`python -m coachbox`) :

1. **Boîte e-mail (IMAP, lecture seule).** Seuls les e-mails des 14 derniers jours, d'au plus
   1 Mo, dont l'expéditeur est **exactement** l'adresse configurée (recherche IMAP `FROM`, puis
   comparaison exacte du `From`) sont lus, jamais la boîte entière. Un e-mail n'est retenu que
   si le serveur de réception de l'utilisateur (son `authserv-id`, réglage obligatoire) l'a
   authentifié : DMARC aligné sur `header.from` ou DKIM aligné sur le domaine de l'expéditeur,
   dans le plus récent `Authentication-Results` à son nom (un en-tête écrit par l'expéditeur
   n'est jamais cru). La boîte n'est jamais modifiée (ni marque « lu », ni étiquette). Avec
   `COACHBOX_SINCE`, un e-mail dont l'en-tête `Date` est antérieur est écarté avant tout le
   reste : jamais lu par Gemini, envoyé ni gardé en attente (la coupure se fait sur cet
   en-tête, car la recherche IMAP `SINCE` ne connaît que des jours ; un e-mail sans `Date`
   est gardé).
2. **Texte.** Objet, corps et pièces jointes `.docx` lues en texte (python-docx ; chaque ligne
   d'un tableau devient ses cellules séparées par ` | `, cellules vides gardées pour que chaque
   colonne reste un jour). Le contenu des e-mails n'est jamais journalisé et reste une donnée,
   jamais une consigne.
3. **Gemini (Vertex AI), sortie structurée stricte.** Chaque nouvel e-mail est lu une fois,
   dans l'ordre d'arrivée, selon le schéma Pydantic du type « coach » (`coachbox/coach.py`) :
   séances avec type (entraînement ou compétition), titre, jour (à défaut, la semaine
   indiquée), heure, durée totale, contenu. Un champ incertain reste vide, jamais deviné. Le
   jour de l'e-mail (référence de « demain », « mercredi ») est celui de son en-tête `Date`
   dans le fuseau `COACHBOX_TIMEZONE`. Gemini reçoit aussi les séances déjà reçues depuis le
   lundi de la semaine de l'e-mail : une séance que l'e-mail redonne, changée ou non, reprend
   son identifiant ; une annulation le cite ; un plan qui remplace celui d'une semaine annule
   les séances de cette semaine qu'il ne contient plus. Aucun lecteur à base de règles. Une
   séance lue est gardée comme [séance structurée](#séance-structurée) sans étapes : son
   contenu reste les mots du coach, dans `notes`.
4. **Validation.** La réponse doit respecter le schéma : dates réelles, durées positives,
   identifiants de séances réellement donnés. Sinon (ou si Gemini est indisponible, refuse ou
   ne répond pas), l'e-mail reste en attente et sera relu à la passe suivante ; les e-mails
   suivants attendent aussi (une correction n'est jamais lue avant ce qu'elle corrige). Un
   e-mail qui échoue toujours bloque ainsi la file jusqu'à sortir de la fenêtre de 14 jours,
   sans autre signal que l'avertissement journalisé à chaque passe ; les suivants sont alors
   lus.
5. **Envoi à Tempo** (`POST /v1/operations/create_event` et `delete_event`, jeton d'API),
   source `coach`, identifiant externe stable : `<Message-ID>#<numéro de la séance dans
   l'e-mail>`, ou l'identifiant donné à une séance créée en conversation. La durée est celle
   donnée, sinon celle [calculée à partir des étapes](#séance-structurée). `notes` contient les
   étapes en texte lisible, puis le contenu :
   - avec son jour, son heure et une durée, entraînement ou compétition : activité **fixe** à
     cette heure pour cette durée (`scheduling: fixed`, `start`, `duration_minutes`), que
     Tempo ne déplace jamais et qui ferme son jour aux entraînements flexibles (règle du
     21/12, #7) ;
   - autre entraînement : activité flexible dans sa semaine (lundi → lundi suivant), jour
     conseillé `suggested_day` et heure conseillée `suggested_time` (préférences), durée
     `duration_minutes` si elle est connue (sinon Tempo la garde « à confirmer » : il refuse
     un entraînement fixe sans durée), ordre `after` : les séances de la même semaine aux
     jours précédents que Tempo a déjà. Sans jour mais avec sa semaine : flexible dans cette
     semaine, sans jour ni heure conseillés (Tempo n'accepte une heure conseillée qu'avec un
     jour) et sans `after` ;
   - compétition sans heure ou sans durée : envoyée sur la fenêtre de son jour
     (`window_start` à 0 h, `window_end` à 0 h le lendemain), sans `start` ni
     `duration_minutes` (l'heure ou la durée connue reste dans le contenu) : Tempo la garde
     « à confirmer » sur la fenêtre de ce jour et prévient l'utilisateur ;
   - correction ⇒ même identifiant renvoyé (Tempo la met à jour sur place) ; annulation ⇒
     `delete_event`. Un élément que l'utilisateur a verrouillé, modifié, terminé ou annulé
     n'est jamais écrasé : Tempo en fait une proposition, coachbox n'a rien de plus à gérer.
   Seul ce qui a changé est envoyé. Tempo indisponible : le reste attend la passe suivante
   (sans relire l'e-mail). Un refus (422) est journalisé avec la raison donnée par Tempo et
   n'est pas renvoyé tant que la séance ne change pas. Une séance dont le jour (ou, sans
   jour, la semaine) est passé n'est pas envoyée ; une séance sans jour ni semaine, ou une
   compétition sans jour, n'est pas envoyée (journalisé).

L'état (e-mails lus, séances structurées, éléments envoyés) est un fichier JSON,
`COACHBOX_STATE_FILE` (`/state/state.json`), réécrit en entier puis renommé à chaque étape.
L'état de coachbox 0.5 est relu tel quel (ses séances, sans étapes, et ce que Tempo a reçu) ;
à la première passe, seul un entraînement qui a jour, heure et durée est renvoyé, en fixe.

## Lia et claude.ai

Avec le secret `coachbox_lia_token`, coachbox sert aussi un serveur MCP à Lia, l'assistant de
la maison ([maison](https://github.com/mtx26/maison)), sur le port 8000 (`/mcp`, Streamable
HTTP, jeton `Bearer`). Avec le secret `coachbox_claude_token`, claude.ai a les **mêmes outils
et les mêmes droits**, par la porte MCP de la maison qui détient ce jeton (décision du 21/12,
#5). Chaque client a son propre jeton, révocable seul : les deux doivent différer (sinon le
service s'arrête au démarrage). Les consignes du serveur le disent : une séance du coach se
crée par `save_session`, jamais dans Tempo directement.

- `coach_sessions` : les séances (celles des e-mails et celles dites en conversation) avec
  leur identifiant, leurs étapes et si le planning les a (`in_planning`).
- `save_session` : enregistre une [séance structurée](#séance-structurée), nouvelle, ou à la
  place de la séance dont l'identifiant `id` est donné (remplacée en entier), et l'envoie au
  planning **tout de suite, sans aperçu**. Le résultat donne `id`, la réponse de Tempo
  (`tempo` : `created`, `updated`, `unchanged`, `proposed` si l'utilisateur l'a modifiée dans
  Tempo, `refused`), l'élément envoyé (`sent`) et le problème éventuel (`problem` : refus de
  Tempo avec sa raison, ou Tempo injoignable : la séance part à la passe suivante). Un refus
  est dit dans la conversation, jamais notifié en plus. Un identifiant inconnu ou une séance
  dont le jour (ou la semaine) est passé sont refusés, avec la raison.
- `delete_session` : supprime la séance `id` et la retire du planning tout de suite (`tempo` :
  `deleted`, `kept` si l'utilisateur l'a modifiée dans Tempo, qui la garde et le prévient).
- `check_mail` : une passe tout de suite, la même que toutes les 30 minutes (jamais deux à la
  fois) ; le résultat donne le nombre de nouveaux e-mails lus et les séances.

Le `_meta` `lia/changed` d'un résultat dit si l'appel a changé quelque chose : pour
`save_session` et `delete_session`, la séance, même refusée par Tempo ou en attente de Tempo
injoignable (si Claude échoue ensuite, Lia ne dit donc pas « Rien n'a été modifié ;
réessayez » : réessayer l'enregistrerait deux fois) ; pour `check_mail`, ce que Tempo a reçu.
Une modification et une passe ne se font jamais en même temps. Sans aucun de ces secrets, `/mcp` refuse tout ;
un jeton inconnu reçoit 401.

### Séance structurée

Le schéma Pydantic `coachbox/session.py` est la source de vérité d'une séance, pour Tempo et
plus tard pour la montre Garmin (#1) :

- `kind` (`training`, `race`), `title`, `day` (ou, sans jour, `week` : une date de sa
  semaine), `start_time` (`HH:MM` ou `null`), `duration_minutes` (ou `null`), `notes` ;
- `blocks` : la séance dans l'ordre, chaque bloc répété `repeat` fois (1 : une fois) avec ses
  `steps`. Une étape a un `type` (`warmup`, `interval`, `recovery`, `rest`, `cooldown`,
  `other`), finit après `seconds` ou `meters` (les deux `null` : au bouton Lap), et peut viser
  une allure (`pace` : `fastest` et `slowest` en secondes par km) et une fréquence cardiaque
  (`heart_rate` : `low` et `high` en battements par minute), avec une `description`.

Les étapes sont calquées sur les modèles d'entraînement de
[python-garminconnect](https://github.com/cyberjunky/python-garminconnect) 0.3.22 : un bloc
répété est un `RepeatGroup`, une étape un `ExecutableStep` (types et conditions de fin de
Garmin), l'allure un `PaceTarget`, la fréquence cardiaque un `CustomHeartRateTarget`. Une
seule profondeur de répétition.

Durée calculée : la somme des étapes de chaque bloc multipliée par `repeat`, une distance
comptée à son allure la plus lente, arrondie à la minute supérieure. Une étape sans durée
connue (une distance sans allure, le bouton Lap) ou une séance sans étapes : durée inconnue.

Le schéma est compatible avec les outils stricts de l'API Claude (`strict: true`, utile pour
la lecture des e-mails par Claude, #6) : objets fermés (`additionalProperties: false`), aucun
schéma récursif, aucune borne numérique ni de longueur dans le schéma (Pydantic les vérifie
après coup), tous les champs requis (`null` ou vide quand inconnu) ; les quatre outils
ensemble restent sous les limites d'une requête (24 paramètres facultatifs, 16 unions). Un
test le vérifie.

## Problèmes et surveillance

coachbox garde dans son état ce que le coach a envoyé et qui n'a pas atteint le planning, et
pourquoi (`problems`), en français :

- un e-mail que Gemini n'a pas pu lire (« E-mail du coach du 20/11 « objet » : Gemini n'a pas
  pu le lire (…) ») ; le problème disparaît quand l'e-mail est lu à une passe suivante ;
- une séance sans jour ni semaine claire, qui n'est pas envoyée ;
- une séance que Tempo a refusée, avec sa raison ; le problème disparaît quand Tempo
  l'accepte ou que le coach l'annule ;
- une annulation que Tempo a refusée, avec sa raison.

**Notification.** Avec `COACHBOX_HA_URL` et le secret `coachbox_ha_notify_token` (jeton
d'accès longue durée de Home Assistant), chaque nouveau problème est envoyé **une fois** à la
porte de notification de Home Assistant, le script `script.notifier`
(`POST /api/services/script/notifier`, champs `title` « coachbox », `message` la raison,
`sujet` « coach », `urgence` « important »). Les problèmes notifiés sont enregistrés dans
l'état (`notified`) : pas de doublon, même après un redémarrage ; une nouvelle raison pour le
même problème est notifiée à nouveau ; une notification qui échoue (Home Assistant
injoignable) est retentée à la passe suivante. Sans ces deux réglages, aucune notification.

Un problème sans suite possible (séance sans jour, annulation refusée) reste listé : il n'est
notifié qu'une fois. Une séance passée, non envoyée par conception, n'est pas un problème
(celui d'une séance refusée disparaît quand son jour est passé). Un e-mail de l'adresse du
coach que le serveur de réception n'a pas authentifié n'est pas notifié (seulement
journalisé) : coachbox ne sait pas qu'il venait du coach.

**Surveillance.** `GET /health` (port 8000, sans jeton, sans appel extérieur) dit si la
dernière passe est passée : `200 {"status": "ok", "problem": null}`, sinon `503` avec le
problème en français : boîte e-mail injoignable (la passe a échoué), un e-mail que Gemini n'a
pas pu lire, planning (Tempo) injoignable, ou aucune passe terminée depuis plus d'une heure.
Fait pour une sonde HTTP (Uptime Kuma, par exemple) qui attend un code 200.

## Configuration

Variables d'environnement (préfixe `COACHBOX_`) ; les secrets sont des secrets Docker montés
dans `/run/secrets/<nom>`.

| Variable / secret | Rôle |
|---|---|
| `COACHBOX_IMAP_HOST`, `COACHBOX_IMAP_USER` | Serveur IMAP (port 993, TLS vérifié) et compte. |
| secret `coachbox_imap_password` | Mot de passe d'application du compte IMAP. |
| `COACHBOX_IMAP_MAILBOX` | Dossier lu (`INBOX` par défaut). |
| `COACHBOX_SENDER` | Adresse exacte du coach : le seul expéditeur lu. |
| `COACHBOX_AUTHSERV_ID` | `authserv-id` du serveur de réception de l'utilisateur, premier mot de son en-tête `Authentication-Results` (`mx.google.com` pour Gmail) : seul son verdict est cru. |
| `COACHBOX_TEMPO_URL` | API de Tempo, p. ex. `http://api:8000` dans la pile de Tempo. |
| secret `coachbox_tempo_token` | Jeton d'API de Tempo (son secret `tempo_api_token`). |
| secret `coachbox_lia_token` | Facultatif : jeton de Lia (son secret `lia_coachbox_token`) ; réglé, coachbox sert Lia (ci-dessus). |
| secret `coachbox_claude_token` | Facultatif : jeton de claude.ai, détenu par la porte MCP de la maison ; réglé, coachbox sert claude.ai par cette porte (ci-dessus). Différent de `coachbox_lia_token`. |
| `COACHBOX_HA_URL` | Facultatif : URL de Home Assistant, p. ex. `http://homeassistant:8123` ; avec le secret suivant, les problèmes sont notifiés (ci-dessus). |
| secret `coachbox_ha_notify_token` | Facultatif : jeton d'accès longue durée de Home Assistant, pour appeler `script.notifier`. |
| `COACHBOX_VERTEX_PROJECT_ID`, `COACHBOX_VERTEX_REGION` | Projet Google Cloud et région Vertex AI (`global` par défaut). |
| secret `coachbox_gcp_credentials` | Clé JSON d'un compte de service avec le rôle Vertex AI User (chemin : `COACHBOX_GCP_CREDENTIALS_FILE`). |
| `COACHBOX_GEMINI_MODEL` | Modèle Gemini (`gemini-3.5-flash-lite` par défaut, celui de Tempo). |
| `COACHBOX_TIMEZONE` | Fuseau de Tempo (`Europe/Brussels` par défaut) : le jour « aujourd'hui » et le jour d'un e-mail. |
| `COACHBOX_STATE_FILE` | Fichier d'état (`/state/state.json` par défaut). |
| `COACHBOX_SINCE` | Facultatif : date-heure ISO 8601 avec son fuseau (p. ex. `2026-12-04T10:00:00+01:00`) ; un e-mail envoyé avant (en-tête `Date`) n'est jamais lu. Sert au passage depuis Tempo (ci-dessous). Sans réglage, tous les e-mails des 14 derniers jours. |

Tous les réglages sans valeur par défaut, sauf ceux dits facultatifs, sont obligatoires : il manque
l'un d'eux (ou une valeur est invalide, une date-heure sans fuseau par exemple), le service
s'arrête au démarrage en le nommant.

## Exploitation

- Image `ghcr.io/mtx26/coachbox`, construite et publiée par la CI (`.github/workflows/ci.yml`)
  après les contrôles, sur `main` (`edge`, `sha-<court>`) et sur une étiquette `vX.Y.Z` (`X.Y.Z`,
  `latest`) : `latest` est toujours la dernière release.
  Utilisateur non root (uid 10003), prévue pour une racine en lecture seule : seul le volume
  `/state` est écrit (`read_only: true` et un volume nommé sur `/state` dans la pile).
- Réseau : sortie Internet (IMAP, Vertex AI), accès à l'API de Tempo et, pour les
  notifications, à Home Assistant. Port 8000 : `/health` pour la sonde de surveillance,
  `/mcp` pour Lia et la porte MCP (chacune avec son jeton) ; le publier hors de la pile
  seulement pour la sonde.
- Déploiement : un service dans une pile Docker (Swarm ou Compose) avec l'image épinglée sur
  une version, les variables `COACHBOX_*` ci-dessus, les secrets Docker nommés `coachbox_*`, un
  volume nommé sur `/state` et `read_only: true`. La sonde HTTP vise
  `http://<hôte>:<port publié>/health`.
- Versions : une étiquette `vX.Y.Z` est la version de l'image (la CI vérifie
  `pyproject.toml`).
- Journaux : une ligne par e-mail lu (identifiant, nombre de séances), par élément envoyé
  (résultat de Tempo : `created`, `updated`, `unchanged`, `proposed`) et par refus ou attente
  (raison). Jamais le contenu d'un e-mail.
- Retour à 0.5.0 : 0.5.0 ne relit pas l'état des versions suivantes (étapes des séances).
  Service arrêté, convertir l'état puis déployer 0.5.0 :

  ```sh
  jq '.sent as $sent | .sessions |= with_entries(.value |= del(.blocks) + {replaces: null} | .value += ($sent[.key].element // {} | {notes, duration_minutes} | del(..|nulls)))' state.json > state.0.5.json && mv state.0.5.json state.json
  ```

  Chaque séance garde les notes et la durée que Tempo a reçues (les étapes en texte, la durée
  calculée) : 0.5.0, qui les envoie telles quelles, ne renvoie qu'un entraînement fixe, une
  fois, en flexible à son jour et son heure conseillés. Les étapes sont perdues dans
  coachbox, ainsi que celles d'une séance que Tempo n'a jamais reçue.
- Relire tout depuis le début : arrêter le service et supprimer le fichier d'état. Les
  e-mails des 14 derniers jours (envoyés depuis `COACHBOX_SINCE` s'il est réglé) sont relus ;
  Tempo met à jour sur place les séances déjà connues (même identifiant). L'identifiant dépend
  du rang de la séance dans la réponse de Gemini : relu, un e-mail redonne en général le même
  ordre, donc en général sans doublon, sans garantie (un doublon se supprime dans la
  conversation de Tempo).

## Passage depuis Tempo

Avant le commit `5d9f4c6`, Tempo lisait lui-même les e-mails du coach ; les séances qu'il a
importées ont d'autres identifiants que ceux de coachbox. Sans précaution, la première passe
de coachbox relirait les e-mails des 14 derniers jours et créerait des doublons.

1. **Tempo d'abord** : déployer la version sans lecture des e-mails (`5d9f4c6` ou suivante,
   README de Tempo, « Passage à coachbox »), qui accepte aussi les compétitions « à
   confirmer ». Noter l'heure de ce déploiement.
2. **coachbox ensuite**, avec `COACHBOX_SINCE` à cette heure, fuseau compris : les e-mails
   envoyés avant, déjà importés par Tempo, ne sont jamais lus ; les suivants le sont
   normalement. Le réglage peut rester en place : 14 jours plus tard, il n'écarte plus rien.

L'ancien Tempo lisait la boîte toutes les 30 minutes (par défaut) : un e-mail du coach arrivé
dans la demi-heure précédant le déploiement de l'étape 1 peut n'être lu par aucun des deux.
Vérifier la boîte et, au besoin, en donner les séances dans la conversation de Tempo.

## Ajouter un type d'e-mail

Un type = un schéma Pydantic, sa consigne et sa conversion en éléments du destinataire, comme
`coachbox/coach.py` ; `coachbox/gemini.py` lit n'importe quel schéma. Seul le type « coach »
existe ; ses séances deviennent des séances structurées (`coachbox/session.py`). L'envoi des
entraînements à Garmin viendra plus tard (#1).

## Développement

Python 3.13 et [uv](https://docs.astral.sh/uv/) :

```bash
uv sync
uv run ruff format --check . && uv run ruff check . && uv run mypy src tests
uv run pytest -q
```

Les tests n'appellent aucun service réel : réponses de Gemini simulées, API de Tempo simulée
(`httpx2.MockTransport`), serveur IMAP et Home Assistant simulés.

## Licence

Le code source de coachbox est publié sous [licence MIT](LICENSE). Copyright (c) 2026 Matis
Gillet.
