# Déploiement

> **Statut : prêt pour le déploiement, non déployé.** L'application ne tourne en ligne nulle part.
> Le conteneur (`Dockerfile`) a été construit et testé sur un ordinateur le 2026-11-16 (page, API, réponse réelle
> de Gemini, limite par adresse IP, écriture des signalements). Le déploiement prévu sur Hugging Face Spaces a
> été abandonné : les Spaces **Docker** de Hugging Face demandent maintenant un abonnement payant
> (constaté en novembre 2026).

Ce qui est prêt, et sert pour n'importe quel hébergeur :

| Fichier | Rôle |
|---|---|
| `Dockerfile` | une image avec la page web et l'API : Node construit `frontend/`, Python installe torch (version CPU), télécharge le modèle d'embedding pendant la construction, lance uvicorn sur le port **7860**, sans droits administrateur |
| `.dockerignore` | jamais dans l'image : `documents/`, `.env`, `.venv`, `node_modules`, `feedback.jsonl` |
| `requirements-deploy.txt` | les dépendances Python de l'image (sans Streamlit ni outils de test) |
| `deploy/prepare_space.py` | copie dans `space_build/` **uniquement** les fichiers d'une liste blanche (code, `chunks.json`, `embeddings.npy`, sources du front) : le dossier à construire ou à envoyer |

Dans les commandes, `<...>` est à remplacer.

## À savoir, quel que soit l'hébergeur

- **Les données ne sont pas dans le dépôt GitHub.** `chunks.json` et `embeddings.npy` sont tirés des documents
  de l'école ; ils ne doivent pas devenir publics sans l'accord de l'école. Ils sont copiés dans l'image par
  `deploy/prepare_space.py` : l'image (ou le dépôt qui la construit) doit donc rester **privée**. Les PDF de
  `documents/` ne sont jamais copiés.
- **La clé Gemini passe par les secrets de l'hébergeur** (`GEMINI_API_KEY`), jamais par un fichier envoyé.
  `ALLOWED_ORIGINS` n'est utile que si une page d'un autre site appelle l'API : la page et l'API sont servies
  à la même adresse.
- **Le disque d'un conteneur est éphémère** sur les offres gratuites : `feedback.jsonl` (les « Signaler une
  réponse fausse ») est perdu à chaque redémarrage, tant qu'un stockage persistant n'est pas branché.
- **Tous les visiteurs partagent la clé Gemini** et ses limites gratuites.
- **Mode de recherche** : `SEARCH_MODE` vaut `semantic` par défaut (voir le README, « Search modes »). Pour
  `SEARCH_MODE=hybrid+rerank`, construire l'image avec `--build-arg WITH_RERANKER=1` (+0,47 Go) : sinon le
  modèle n'est pas dans l'image, et `HF_HUB_OFFLINE=1` l'empêche d'être téléchargé, donc la première question
  échoue. Compter aussi 2,5 à 3 s de plus par question sur un processeur.
- **La limite de 20 questions par minute** est comptée par adresse IP grâce à `--proxy-headers` (dans le
  `Dockerfile`) : derrière un proxy, sans cette option, tous les visiteurs auraient la même adresse.

## Préparer le dossier à construire (commun à toutes les options)

```powershell
python chunk_documents.py            # seulement si les documents ont changé
python embed_chunks.py               # idem
python deploy/prepare_space.py       # crée space_build/ (ignoré par git)
```

Le script vérifie que `chunks.json` et `embeddings.npy` existent et ont le même nombre de chunks, puis liste les
fichiers copiés : **relis la liste**. Ni `documents/`, ni `.env`, ni `feedback.jsonl` ne doivent y figurer.
Supprime `space_build/` après usage : il contient une copie de `chunks.json`.

## Option A — démo locale (recommandée pour un entretien)

Gratuit, rien ne sort de l'ordinateur.

Sans Docker :

```powershell
cd frontend; npm run build; cd ..
uvicorn api:app --port 8000          # page + API sur http://localhost:8000
```

Avec Docker (la même image que pour un hébergeur) :

```powershell
python deploy/prepare_space.py
docker build -t assistant-enicarthage space_build
docker run --rm -p 7860:7860 --env-file .env assistant-enicarthage   # http://localhost:7860
```

`--env-file .env` donne la clé au conteneur sans la copier dans l'image. Après la démo :
`docker rmi assistant-enicarthage` (l'image fait environ 2,8 Go) et suppression de `space_build/`.

## Option B — tunnel temporaire

Pour montrer l'application à quelqu'un à distance pendant quelques heures : l'application tourne sur ton
ordinateur (option A) et un tunnel (par exemple `cloudflared tunnel --url http://localhost:8000`, ou ngrok)
donne une adresse publique provisoire.

- **Toute personne qui a le lien utilise ta clé Gemini** : partage-le seulement avec les personnes concernées,
  et arrête le tunnel (Ctrl+C) juste après.
- L'application s'arrête quand l'ordinateur s'éteint ou se met en veille.
- Ajoute `--proxy-headers --forwarded-allow-ips 127.0.0.1` à la commande uvicorn, pour que la limite par
  adresse IP voie les vrais visiteurs et non le tunnel.

## Option C — Google Cloud Run

Hébergement de conteneurs, avec un niveau gratuit mais un compte de facturation obligatoire (vérifie les
conditions actuelles avant de commencer). L'image est stockée dans ton projet, **privée** : l'application peut
être publique sans que `chunks.json` le soit.

**Le port est à adapter** : Cloud Run envoie les requêtes sur le port 8080 par défaut, l'image écoute sur 7860.
Le plus simple est de déclarer le port au déploiement (`--port 7860`), sans changer le `Dockerfile`.

```powershell
gcloud auth login
gcloud config set project <projet>
# la clé Gemini dans Secret Manager (une fois)
gcloud secrets create gemini-api-key --data-file=<fichier-contenant-seulement-la-clé>
# construction et déploiement à partir du dossier préparé
gcloud run deploy assistant-enicarthage --source space_build --region europe-west1 `
  --port 7860 --memory 2Gi --set-secrets GEMINI_API_KEY=gemini-api-key:latest --allow-unauthenticated
```

- `--memory 2Gi` : torch et le modèle d'embedding ne tiennent pas dans la mémoire par défaut.
- Le premier visiteur après une période sans trafic attend le démarrage (chargement du modèle).
- Plusieurs instances = plusieurs compteurs de limite et plusieurs `feedback.jsonl` (voir « À savoir »).
- Sans `--allow-unauthenticated`, seules les personnes autorisées dans le projet Google peuvent l'ouvrir.

## Option D — Hugging Face Spaces (abonnement payant)

Le projet a été préparé pour cette option ; elle demande maintenant un abonnement. Avec un abonnement :

1. Crée un jeton *Write* (*Settings → Access Tokens*), puis `hf auth login` dans le terminal du projet.
2. Crée un Space : SDK **Docker**, visibilité **Private**. Attention : un Space public rend ses fichiers
   téléchargeables par tous, `chunks.json` compris.
3. *Settings → Variables and secrets* : secret `GEMINI_API_KEY` (et `ALLOWED_ORIGINS` =
   `https://<toi>-<space>.hf.space`).
4. `python deploy/prepare_space.py` puis `hf upload <toi>/<space> space_build . --repo-type space`.
   `deploy/space_README.md` devient le `README.md` du Space : son en-tête déclare `sdk: docker` et
   `app_port: 7860`.

## Vérifications après un déploiement

1. `<adresse>/health` affiche `{"status":"ok","chunks":503,"model_loaded":true}`.
2. Dans les logs : `Pipeline loaded: 503 chunks, embeddings (503, 384), 12 document titles` et
   `Serving the web interface from frontend/dist`.
3. La page s'ouvre, avec le logo et les deux avertissements (« Vérifiez l'information officielle… » et
   « Ne saisissez pas de données personnelles. »).
4. « Quand est le forum des entreprises ? » → le 17 novembre, avec la source « Calendrier universitaire
   2026-2027 » cliquable.
5. « quel est le menu de la cantine » → refus, avec « Essayez de reformuler votre question… ».
6. Aucun PDF ni `.env` dans les fichiers envoyés à l'hébergeur.

| Message | Cause | Solution |
|---|---|---|
| `GEMINI_API_KEY is not set` | secret absent ou mal nommé | créer le secret, redémarrer |
| `"/chunks.json": not found` pendant la construction | dossier mal préparé | relancer `deploy/prepare_space.py` |
| `Quota Gemini atteint` dans la page | limite gratuite de Gemini | attendre ; voir Google AI Studio |

## Mettre à jour un document

Tout se fait sur l'ordinateur, puis on reconstruit l'image :

1. Copie le PDF dans `documents/`.
2. Dans `documents_status.json`, ajoute une entrée (la clé est le nom exact du fichier) avec un `titre` lisible
   et `"status": "actuel"` ; passe l'ancien document remplacé en `"archive"`.
3. `python chunk_documents.py` puis `python embed_chunks.py`.
4. Contrôle : `python ask.py "une question sur le nouveau document"` et `python evaluate.py`.
5. `python deploy/prepare_space.py`, puis reconstruire ou renvoyer selon l'option choisie.

Changer seulement un `titre` : étapes 5 (pas besoin de recalculer les embeddings).

## Développement local

```powershell
uvicorn api:app --reload --port 8000                  # terminal 1
cd frontend; npm run dev                              # terminal 2 → http://localhost:5173
```

Vite renvoie `/ask`, `/feedback` et `/health` vers le port 8000 (`API_PROXY_TARGET` dans `frontend/.env.local`
pour changer d'adresse) : la page et l'API ont la même origine, comme dans l'image.
