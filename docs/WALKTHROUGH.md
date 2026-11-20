# Visite guidée du code — pour l'entretien

Ce document explique le projet module par module, à partir du code réel (état du 2026-11-16, commit `b32f119`,
plus la recherche hybride de la branche `hybrid-search`, 2026-11-20, partie 6 bis).
Chaque nom de fichier, de fonction et chaque chiffre vient du dépôt ou de tes données.

**Le projet en trois lignes.** Un assistant qui répond aux questions des étudiants de l'ENICarthage à partir des
documents officiels de l'école (plans d'études, calendrier, guide de l'élève, formulaires de stage). Il cherche
les passages utiles, les donne à Gemini avec des règles strictes, et affiche une réponse qui cite ses sources ;
si les documents ne contiennent pas la réponse, il refuse au lieu d'inventer.

## Petit lexique

| Mot | Sens dans ce projet |
|---|---|
| **RAG** | *Retrieval-Augmented Generation* : on **cherche** d'abord des extraits, puis un modèle de langage **rédige** la réponse à partir d'eux seulement. |
| **Chunk** | Un morceau de document (une ligne du calendrier, une matière d'un plan d'études, un article du guide). Il y en a 503. |
| **Embedding** | Une liste de 384 nombres qui représente le sens d'un texte. Deux textes de sens proche ont des listes proches. |
| **Similarité cosinus** | Une mesure de proximité entre deux embeddings, entre -1 et 1. Ici, c'est un simple produit scalaire car les vecteurs sont normalisés (longueur 1). |
| **Top-k** | Les k chunks les plus proches de la question (k = 8, ou 25 pour une question « liste tout »). |
| **LLM** | Le modèle de langage qui rédige (Gemini). |
| **Prompt** | Le texte envoyé à Gemini : règles + extraits numérotés + question. |
| **Regex** | Expression régulière : un motif de texte (« un nombre puis un mois ») pour reconnaître des lignes. |
| **hit@k / MRR** | Mesures de la recherche : le bon chunk est-il dans les k premiers ? À quel rang en moyenne (1/rang) ? |
| **API** | Le serveur (FastAPI) que la page web appelle : `POST /ask`, `POST /feedback`, `GET /health`. |
| **CORS** | Règle du navigateur : une page d'un site ne peut appeler un autre site que si celui-ci l'autorise. |

## Vue d'ensemble

Deux phases :

1. **Préparation, une fois, sur ton ordinateur** : `documents/` (12 fichiers) → `chunk_documents.py` →
   `chunks.json` (503 chunks) → `embed_chunks.py` → `embeddings.npy` (503 × 384 nombres).
2. **À chaque question** : la page React → `api.py` → `followup.py` → `build_prompt.py` (nettoyage + recherche)
   → `ask.py` (Gemini, avec relance si refus) → réponse + sources affichées.

Répartition des 503 chunks : GSIL 112, Informatique 96, GSInfotroniques 93, Mécatronique 76, calendrier 50,
convention de PFE 36, guide 18, plaquette 2017 (archivée) 10, quatre formulaires 3 chacun.

---

## 1. `chunk_documents.py`

**Rôle.** Lire chaque PDF ou Word de `documents/` et le découper en chunks, avec la source, la page et le statut.

**Entrée → sortie.** Entrée : `documents/*.pdf|.docx` + `documents_status.json`. Sortie : `chunks.json`, une liste
d'objets. Exemple réel :

```json
{"id": 21, "source": "Calendrier_de_l'Année_Universitaire_26-27_1_1.pdf", "page": 1,
 "text": "Calendrier de l'année universitaire 26-27 — 17-nov Forum des entreprises", "status": "actuel"}
```

**Fonctions importantes.**
- `load_statuses()` : lit `documents_status.json` et renvoie `{nom de fichier: "actuel" | "archive"}`. Un statut
  inconnu arrête le programme (`SystemExit`) avec un message clair, plutôt que de continuer avec une faute de frappe.
- `read_pages(path)` : renvoie `[(numéro de page, texte)]`. PDF : `PdfReader` page par page. Word : paragraphes,
  puis chaque ligne de tableau en « cellule | cellule ».
- `split_text(text)` : découpe « générique » en morceaux de 800 caractères (`CHUNK_SIZE`) qui se chevauchent de
  150 (`OVERLAP`). Il coupe de préférence à un paragraphe, une fin de ligne ou une fin de phrase (`rfind`), mais
  seulement si la coupe est après la moitié du morceau, pour éviter des morceaux minuscules.
- La boucle principale choisit un **mode** par fichier : `tableaux` si `is_study_plan` (nom en `PE_`),
  `calendrier` si `is_calendar`, `articles` si `is_guide`, sinon `texte`. Si un découpeur spécialisé ne trouve
  rien (`pieces` vide), on retombe sur `split_text`. Les morceaux de moins de 30 caractères sont jetés.

**Choix de conception.**
- Un découpage **par type de document** plutôt qu'un découpage fixe pour tout : une matière du plan d'études ou
  une ligne du calendrier est une unité de sens complète ; coupée tous les 800 caractères, elle serait mélangée à
  ses voisines et la recherche ramènerait des morceaux à moitié utiles.
- Le statut est **copié dans chaque chunk** : la recherche peut filtrer sans relire le fichier JSON.
- Alternative écartée : un outil tout fait (LangChain, LlamaIndex). Rejeté pour garder le contrôle sur le
  découpage des tableaux, qui est la vraie difficulté ici, et pour pouvoir expliquer chaque ligne.

**Ce qui casse si on le change.** L'ordre des chunks doit rester celui des lignes de `embeddings.npy` : chunk *i* ↔
ligne *i*. Toute modification du découpage impose de relancer `embed_chunks.py`, sinon la recherche renvoie des
textes qui ne correspondent pas aux vecteurs comparés. `deploy/prepare_space.py` vérifie au moins que les deux
fichiers ont le même nombre d'éléments. Aucun bug n'a été enregistré dans ce fichier lui-même : les bugs de
découpage étaient dans `table_chunks.py` (partie 2).

**Questions possibles.**
1. *Pourquoi un chevauchement de 150 caractères ?* Pour qu'une phrase coupée en deux existe en entier dans au
   moins un des deux morceaux.
2. *Que se passe-t-il pour un PDF scanné ?* `extract_text()` renvoie du vide : pas de chunk. Il n'y a pas d'OCR.
3. *Comment ajoutes-tu un nouveau type de document ?* Une fonction `is_xxx` + un découpeur qui renvoie
   `[(page, texte)]`, branchés dans la boucle ; le reste du pipeline ne change pas.

---

## 2. `table_chunks.py` (le module le plus difficile)

**Rôle.** Transformer les tableaux des plans d'études en une phrase par matière, et le calendrier en une ligne par
événement.

**Entrée → sortie.** Entrée : un PDF `PE_...` ou `Calendrier...`. Sortie : `[(page, texte)]`. Exemple réel, une
ligne de tableau devenue :

```
Plan d'études — Formation d'ingénieurs en INFORMATIQUE — deuxième année — Semestre 3 (Validé CS 27 août 2024)
— UE 2.2 (coefficient UE : 7) — Matière : Programmation Java. Volume horaire : C.I 22,5 h, TP 22,5 h ; total 45 h.
Crédits/coefficient : 3,5. Évaluation : contrôle continu (projet), examen.
```

La ligne seule du tableau ne contient que « Programmation Java | 22,5 | 22,5 | 45 | 3,5 | x | x » : tout le contexte
(filière, année, semestre, UE) vient de ce qui est écrit **au-dessus** du tableau. C'est le cœur du module.

**Fonctions importantes, ligne par ligne pour la principale.**

`study_plan_chunks(path)` :
1. `ctx` mémorise le contexte courant : formation, année, option, semestre, validation, code/coef/nom d'UE.
   `state` mémorise **la position des colonnes** (`col`), car elle change d'un tableau à l'autre.
2. `set_ctx(key, value)` : quand la formation, l'année ou le semestre change, on oublie l'UE en cours (une UE
   appartient à un seul semestre).
3. `update_context(text)` : des regex lisent les titres : `FORMATION D'INGENIEURS EN ...`, `Plan d'études de la
   ... année`, `Option : ...`, `Semestre N`, `Validé CS ...`.
4. `read_region(page, page_num, top, bottom)` : `page.crop(...)` lit **la bande de page entre deux tableaux**
   (les titres) ; on en tire le contexte, et les notes de bas de page avec `footnotes()`.
5. Pour chaque tableau, de haut en bas (`sorted(page.find_tables(), key=lambda t: t.bbox[1])`), pour chaque ligne :
   - les lignes presque vides (≤ 3 cellules remplies) peuvent être un titre → `update_context` (et une note de bas
     de page dessinée **dans** le cadre du tableau → chunk « Note ») ;
   - une ligne d'en-tête qui contient « C.I » : `normalize_header` traduit chaque intitulé (« Pr/TD », « TD/Pr »,
     « Coefficients »...) en un nom standard, et `state["col"]` retient « la colonne TP est la n° 5 » ;
   - une ligne dont la première cellule commence par « UE » porte le code d'UE : il est **reporté** sur les lignes
     suivantes, car seule la première matière d'une UE l'affiche (cellules fusionnées dans le PDF) ;
   - sinon c'est une matière : on lit les heures (`HOUR_LABELS`), le coefficient, l'évaluation, et on écrit la
     phrase avec `head()` (le contexte) devant.
6. À la fin, un chunk « Liste des matières » par semestre (`semesters`), pour les questions « liste des matières du
   S1 informatique » : une seule chunk contient toute la liste.

`footnotes(text)` : une note commence par « * » et continue sur les lignes suivantes jusqu'à un titre
(`NOT_FOOTNOTE` : « Semestre », « Option », « UE »...). Exemple réel indexé :
« ...invités à choisir 6 matières optionnelles à raison des deux matières de chaque panier d'option... ».

`calendar_chunks(path)` : pour chaque ligne du texte du PDF :
1. `DAY_PREFIX` enlève le bruit du début (« LUN 1 2 3 » : la grille des numéros de jours) ;
2. `DATE_START` exige que la ligne commence par une date (« 17-nov », « 1-3 sept », « 28 déc-7 janv ») ;
3. on garde la ligne seulement s'il reste un mot d'au moins 4 lettres après la date (sinon ce n'est pas un
   événement) ;
4. on ajoute devant `CALENDAR_TITLE`.

**Choix de conception.**
- `pdfplumber` pour les tableaux (il donne les cellules et leur position), `pypdf` pour le texte simple (plus
  rapide). Alternative écartée : envoyer le tableau brut au LLM — le contexte (semestre, UE) serait perdu et les
  colonnes mélangées.
- Une **phrase par matière** avec tout le contexte répété : plus de texte, mais chaque chunk se suffit à
  lui-même, ce qui est exactement ce dont la recherche a besoin.

**Ce qui casse.** Ce module dépend de la **mise en page** des PDF de l'école : un nouvel intitulé de colonne, un
titre écrit autrement, et des matières perdent leur contexte. `CALENDAR_TITLE` est écrit en dur
(« ...26-27 ») : avec le calendrier 2027-2028, il faudra le changer. Deux bugs réels :
- la regex des mois acceptait « févr » et « avr » mais le calendrier écrit « fev » et « avril » : **6 lignes
  perdues sans aucun message** (492 → 498 chunks). Trouvé en comparant le texte brut du PDF avec `chunks.json`,
  pas par l'évaluation, qui ne posait aucune question sur ces lignes ;
- la note « choisir 6 matières optionnelles ... panier d'option » était **dessinée dans le cadre du tableau**,
  donc jamais lue comme texte entre tableaux : « quelles sont les options en 3ème année informatique ? » était
  refusée. Corrigé en cherchant les notes aussi dans les lignes de tableau (+5 chunks).

**Questions possibles.**
1. *Pourquoi ne pas utiliser un modèle qui lit les tableaux ?* Les PDF sont générés (pas scannés) : les cellules
   sont lisibles exactement ; un modèle coûterait plus cher et serait moins prévisible.
2. *Comment sais-tu que rien n'est perdu ?* Je ne le sais pas automatiquement : c'est une limite, montrée par le
   bug des mois. Il faudrait un test « nombre de lignes du PDF = nombre de chunks ».
3. *Pourquoi reporter le code d'UE ?* Cellules fusionnées : seule la première ligne de l'UE a le code.

---

## 3. `article_chunks.py`

**Rôle.** Découper le guide de l'élève en un chunk par article (« Art. 14 »).

**Entrée → sortie.** Entrée : `Guide_de_l'élève_ingénieur_2024-2025.pdf`. Sortie : 18 chunks, par exemple :

```
Guide de l'élève ingénieur ENICarthage 2024-2025 — Art. 14 Le redoublement :
Le redoublement est autorisé une seule fois au cours de la scolarité. En cas de redoublement, l'élève ingénieur
garde le bénéfice des modules dont la moyenne est supérieure ou égale à 10/20.
```

**Fonctions importantes.**
- `guide_chunks(path)` : colle tout le texte du PDF en une seule chaîne `full`, en notant où commence chaque page
  (`page_starts`) ; `ARTICLE_START` (début de ligne + « Art. N ») donne les positions de coupe ; chaque article
  va d'une coupe à la suivante. `page_at(offset)` retrouve la page d'un article à partir de sa position.
- `split_long(text, header)` : un article de plus de 1 200 caractères (`MAX_CHARS`) est coupé aux sauts de ligne ;
  chaque suite recommence par le titre de l'article + « (suite) », pour garder le contexte.

**Choix.** Un article = une règle complète : c'est l'unité naturelle d'un règlement. On colle d'abord tout le texte
pour qu'un article à cheval sur deux pages reste entier.

**Ce qui casse.** Le texte **avant** le premier « Art. » n'est jamais découpé (`cuts` commence au premier article).
`GUIDE_TITLE` contient « 2024-2025 » en dur. Si l'école écrit « Article 14 », aucun article n'est trouvé : la
fonction renvoie `[]` et `chunk_documents.py` retombe sur le découpage générique (le mode affiché devient
« texte »). Aucun bug enregistré dans ce fichier.

**Questions possibles.**
1. *Pourquoi 1 200 caractères ici et 800 ailleurs ?* Un article est une unité de sens : on le coupe seulement s'il
   est vraiment long.
2. *Pourquoi répéter le titre dans la suite ?* Sans lui, le second morceau ne dit plus de quel article il s'agit.
3. *Comment tester ce découpeur ?* Vérifier que chaque chunk commence par « Art. » ou par un titre suivi de
   « (suite) », et que le nombre d'articles correspond au sommaire.

---

## 4. `embed_chunks.py`

**Rôle.** Calculer l'embedding de chaque chunk une fois pour toutes.

**Entrée → sortie.** Entrée : `chunks.json`. Sortie : `embeddings.npy`, un tableau NumPy de 503 lignes × 384
colonnes (`float32`), chaque ligne de longueur 1. Exemple réel : la ligne 21 (le forum) commence par
`[0.0015, -0.0019, -0.0546, -0.0472, 0.0643, ...]`.

**Ce que fait le code (14 lignes).** Charge le modèle `intfloat/multilingual-e5-small`, ajoute le préfixe
`"passage: "` devant chaque texte, encode par lots de 32 (`batch_size=32`) avec `normalize_embeddings=True`, et
enregistre avec `np.save`.

**Choix de conception.**
- **multilingual-e5-small** : multilingue (les documents sont en français, en anglais et en arabe), petit (384
  dimensions, tourne sur un processeur ordinaire), gratuit et local. Alternatives : un modèle d'embedding payant
  par API (coût et dépendance à chaque recherche), un modèle plus gros (plus lent, pas mesuré).
- Les modèles **e5** sont entraînés avec des préfixes : `passage:` pour les documents, `query:` pour les questions
  (dans `retrieve()`). Les oublier dégrade la recherche.
- **NumPy plutôt qu'une base vectorielle** (FAISS, Chroma, Qdrant...) : 503 vecteurs × 384 nombres = environ
  770 Ko ; comparer la question aux 503 chunks est un seul produit matriciel, quasi instantané. Une base vectorielle
  apporterait un serveur ou une dépendance de plus sans gain mesurable à cette taille. Elle deviendrait utile vers
  des centaines de milliers de chunks, ou pour des mises à jour fréquentes.

**Ce qui casse.** Changer de modèle sans relancer ce script : les questions et les chunks ne sont plus dans le même
« espace », la recherche devient aléatoire. Oublier de le relancer après `chunk_documents.py` : décalage
chunk/ligne (voir partie 1). Aucun bug enregistré dans ce fichier.

**Questions possibles.**
1. *Pourquoi normaliser les vecteurs ?* Pour que le produit scalaire soit directement la similarité cosinus.
2. *Combien de temps prend le calcul ?* Quelques dizaines de secondes sur un processeur pour 503 chunks ; il n'est
   refait que quand les documents changent.
3. *Pourquoi pas de base vectorielle ?* Voir plus haut : taille, simplicité, rien à héberger.

---

## 5. `documents_status.json`

**Rôle.** Dire, pour chaque document, son titre lisible et s'il est encore en vigueur — modifiable à la main, sans
toucher au code.

**Entrée → sortie.** Lu par `chunk_documents.py` (`status`) et par `api.py` (`titre`). Exemple réel :

```json
"Plaquette_Dep_Informatique_2017.pdf": {
  "titre": "Plaquette du département Informatique (2017)",
  "status": "archive",
  "annee_scolaire": "2017",
  "note": "Plaquette de 2017. Décrit trois spécialités de 3e année (Systèmes d'Information, Systèmes Embarqués, Réseaux) qui n'existent plus sous cette forme dans le plan d'études actuel."
}
```

**Champs.** `titre` (affiché aux étudiants), `status` (`actuel` ou `archive`), `annee_scolaire`, `note` (pour se
souvenir du pourquoi). `_lisez_moi` en tête explique le fichier en français.

**Choix.** Un fichier JSON plutôt que du code : une personne de l'administration peut archiver un document sans
Python, et c'est la base d'une future page d'administration. Alternatives écartées : supprimer les vieux documents
(on ne peut plus répondre à « comment c'était avant ? ») ; laisser le LLM juger les dates (la plupart des chunks
n'en ont pas) ; favoriser les documents récents dans le classement (une préférence douce laisse passer une vieille
réponse).

**Ce qui casse.** Une faute dans la clé (le nom du fichier) : le document est traité comme `actuel` (avertissement
au découpage) et affiché avec son nom de fichier (avertissement au démarrage de l'API). Un JSON mal formé :
`chunk_documents.py` s'arrête ; l'API, elle, continue sans titres (`load_titles` est tolérante). Problème réel à
l'origine du fichier : la plaquette 2017 et le plan d'études actuel étaient retrouvés ensemble, et le modèle
pouvait répondre avec les trois spécialités de 2017, qui n'existent plus.

**Questions possibles.**
1. *Pourquoi un statut plutôt que supprimer le document ?* Pour répondre encore aux questions sur le passé
   (« les anciennes options avant 2026 »), en le disant.
2. *Que se passe-t-il pour un fichier absent du JSON ?* Traité comme `actuel`, avec un avertissement.
3. *Comment l'administration mettrait-elle à jour ce fichier ?* À la main aujourd'hui ; une page d'administration
   plus tard.

---

## 6. `build_prompt.py` (nettoyage, recherche et prompt)

**Rôle.** Préparer la question (fautes, abréviations, synonymes), trouver les chunks les plus proches, et écrire
le prompt pour Gemini.

**Entrée → sortie.** Entrée : la question. Sorties : le texte de recherche (`expand`), les chunks (`retrieve`), le
prompt (`build_prompt`). Exemples réels :
- `expand("coef IA 2eme annee info")` → `"coef IA 2ème année info (informatique)"` ;
- pour « quand est le forum des entreprises », les 3 meilleurs scores sont 0,848 (le chunk du forum), 0,830 et
  0,828 (deux chunks de plans d'études sans rapport) : les écarts sont petits, c'est **le rang** qui compte ;
- `is_enumeration("quelles sont toutes les dates du calendrier")` → vrai → 25 chunks ;
  `wants_archive("quelles étaient les anciennes options avant 2026")` → vrai.

Au chargement du module, `chunks.json`, `embeddings.npy` et le modèle sont lus **une seule fois** (variables
globales) : c'est pour ça que l'API les charge au démarrage (partie 9).

**`correct(question)`, ligne par ligne.** Elle traite chaque mot (`re.sub(r"[^\W\d_]+", fix_word, ...)` : suites
de lettres) avec `fix_word` :
1. on **garde** le mot s'il a moins de 3 lettres, s'il existe dans les documents (`WORD_COUNTS`), si c'est une
   abréviation connue (`ABBREVIATIONS`) ou un mot courant (`COMMON_WORDS`, lu dans `french_words.txt`) ;
2. on garde un mot en MAJUSCULES de 5 lettres ou moins (un sigle : GSIL, INFO) ;
3. `plain` = le mot sans accents. Si l'étudiant n'a mis **aucun** accent, on cherche le même mot avec accents dans
   les documents (`BY_PLAIN`) : « delai » → « délai ». Un mot tapé avec des accents (« noté ») est pris tel quel ;
4. sinon, pour un mot d'au moins 4 lettres : on cherche le mot des documents le plus proche par **distance
   d'édition** (`edit_distance` : nombre d'insertions, suppressions, remplacements ou échanges de deux lettres
   voisines), au plus 1 pour un mot de 7 lettres ou moins, 2 au-delà, et commençant par la même lettre. En cas
   d'égalité, `min(scored)` prend le plus fréquent (`-WORD_COUNTS`, d'où le signe moins) ;
5. on **refuse** la correction si le candidat est une autre forme du même mot (`same_word_other_form` : même
   radical, terminaisons de `INFLECTIONS` comme « ent »/« es ») : « visitent » ne devient pas « visites » ;
6. on garde la majuscule initiale.

**`retrieve(question, k=None, fix=True, include_archive=None, mode=None)`, ligne par ligne** (mode par défaut
`semantic` ; les deux autres modes sont dans la partie 6 bis).
1. `k` vaut `top_k_for(question)` s'il n'est pas donné : 8, ou 25 pour une énumération ;
2. `include_archive` vaut `wants_archive(question)` : vrai seulement si la question parle du passé ;
3. `allowed` : un tableau de vrai/faux, faux pour les chunks archivés quand on les exclut ;
4. `search_scores(expand(question, fix), allowed, mode)` calcule un score par chunk. En mode `semantic` :
   `model.encode(["query: " + texte], normalize_embeddings=True)[0]` donne l'embedding de la question **nettoyée et
   enrichie** (préfixe `query:`), puis `embeddings @ vec`, un produit matriciel, donne la similarité avec les 503
   chunks d'un coup ;
5. les chunks non autorisés reçoivent `-1.0` (plus bas que n'importe quel vrai score) : les archives passent en
   dernier ;
6. `np.argsort(scores)[::-1][:k]` : les indices triés du plus grand au plus petit score, les k premiers.

**Autres fonctions.**
- `expand(question)` : `correct(normalize(question))` + la forme longue des abréviations trouvées (CC → contrôle
  continu) + `synonyms_for` (« options » → « panier d'option, matières optionnelles »).
- `is_enumeration` / `top_k_for` : regex « mot exhaustif + nom générique au pluriel » (`ENUM_STARTS`,
  `ENUM_NOUNS`).
- `build_prompt(question, selected)` : `RULES` (9 règles : répondre seulement depuis les extraits, citer [n],
  phrase de refus exacte, tableau Markdown pour les listes, colonne « Source » seulement si plusieurs documents,
  avertissement pour les archives...) + extraits numérotés `[n] (fichier, page[, DOCUMENT ARCHIVÉ])` + la question,
  + une ligne « Vocabulaire des documents » quand un synonyme s'applique.

**Choix et alternatives.**
- Recherche **sémantique par défaut** (embeddings). La recherche par mots-clés (BM25) et un reranker existent en
  option, mesurés dans la partie 6 bis : ils ne sont pas activés par défaut.
- Correcteur maison plutôt qu'un correcteur orthographique complet : un dictionnaire français entier est lourd, et
  ce qui compte est de retrouver **les mots des documents**.
- Énumération et archives détectées par **regex** plutôt qu'en demandant au LLM : gratuit, instantané, et une
  erreur ne coûte pas cher (une énumération manquée reçoit quand même la règle 8 « liste peut-être incomplète »).

**Ce qui casse.** `correct()` touche toutes les questions : un changement mal testé abîme silencieusement la
recherche. Trois bugs réels ici :
- **fuite de données** : le vocabulaire du correcteur lisait aussi `eval_questions.json`, donc les questions de
  l'éval n'étaient jamais « corrigées » alors que les vraies l'étaient (MRR 0,802 → 0,796 une fois corrigé) ;
- **le correcteur abîmait du bon français** : 24 des 52 questions de l'éval étaient modifiées (« quel » → « que »,
  « menu » → « ment », « anciennes » → « antennes »). Corrigé avec les règles 1, 3 et 5 ci-dessus et
  `tests/test_correct.py` (40 questions normales identiques, 13 fautes corrigées) ;
- le synonyme « options » faisait **disparaître la plaquette 2017** pour « les anciennes options avant 2026 » :
  d'où `synonyms_for` qui ne fait rien quand `wants_archive` est vrai.

**Questions possibles.**
1. *Pourquoi les préfixes `query:` / `passage:` ?* Le modèle e5 a été entraîné ainsi ; sans eux, les scores sont
   moins bons.
2. *Comment évites-tu que le correcteur fasse plus de mal que de bien ?* Les tests : 40 questions normales doivent
   rester identiques ; et je mesure avec `evaluate.py`.
3. *Pourquoi pas de seuil de score pour refuser ?* Les scores sont serrés (0,848 / 0,830 / 0,828) : un seuil fixe
   serait fragile. C'est le LLM qui refuse, avec la règle 3.

---

## 6 bis. La recherche hybride (`build_prompt.py`, branche `hybrid-search`)

**Rôle.** Proposer deux autres façons de classer les chunks, en plus des embeddings : une recherche par mots
(BM25), fusionnée avec celle par le sens, et un reranker qui relit les 25 meilleurs candidats. On choisit avec la
variable d'environnement `SEARCH_MODE` : `semantic` (défaut), `hybrid`, `hybrid+rerank`.

**Lexique de cette partie.**
- **BM25** : un score par mots communs entre la question et le chunk ; un mot rare (« ISI6 ») compte beaucoup, un
  mot présent partout compte peu. Il ne comprend pas le sens : « absence » et « absences » sont deux mots différents.
- **Fusion RRF** (*Reciprocal Rank Fusion*) : on ne mélange pas les scores (ils n'ont pas la même échelle), mais
  les **rangs** : score = somme de 1 / (60 + rang) sur les deux classements.
- **Reranker (cross-encoder)** : un modèle qui lit la question **et** le chunk ensemble et donne une note de
  pertinence. Plus précis que la comparaison de deux embeddings calculés séparément, mais beaucoup plus lent : on
  ne l'applique qu'aux 25 meilleurs.

**Entrée → sortie.** Même entrée et même sortie que `retrieve()` : la question, puis une liste de chunks. Exemple
réel : pour « Si je ne viens pas à un examen, quelle note j'obtiens ? », l'article du guide « Toute absence à
l'une des épreuves des examens est sanctionnée par la note zéro » est au rang 24 en `semantic`, au rang 2 en
`hybrid` et au rang 1 en `hybrid+rerank`.

**Fonctions importantes.**
- `tokenize(text)` : minuscules, sans accents, mots de 2 lettres et plus. Les mots outils (`STOPWORDS` : « de »,
  « la », « quel », « the »...) sont retirés, **sauf s'ils sont écrits en majuscules** : « SI » (Panier SI) n'est
  pas le « si » français. Un code garde sa ponctuation et donne aussi ses morceaux : « ISI6.Panier » →
  `isi6.panier`, `isi6`, `panier` ; « UE 2.2 » → `ue`, `2.2`.
- `BM25 = BM25Okapi([...])` : l'index est construit **une fois**, au chargement du module (`rank_bm25`).
- `rrf(rankings, n, k=60)`, ligne par ligne : un tableau de zéros, un par chunk ; pour chaque classement, le chunk
  au rang r (à partir de 1) reçoit `1 / (60 + r)`. Exemple écrit à la main dans `tests/test_hybrid.py` : classements
  [2, 0, 1] et [1, 2] → chunk 2 = 1/61 + 1/62, chunk 1 = 1/63 + 1/61, chunk 0 = 1/62, donc l'ordre 2, 1, 0.
- `search_scores(text, allowed, mode)` en mode `hybrid` : classement par le sens des chunks autorisés ; classement
  BM25 des seuls chunks qui partagent au moins un mot avec la question ; fusion des **50 premiers** de chaque
  classement (`RRF_DEPTH`). En mode `hybrid+rerank` : les 25 premiers de la fusion (`RERANK_DEPTH`) sont notés par
  `reranker().predict(...)` et placés devant tous les autres, dans l'ordre du reranker.
- `reranker()` : charge `cross-encoder/mmarco-mMiniLMv2-L12-H384-v1` **à la première utilisation** seulement
  (multilingue fr/en/ar, licence Apache-2.0, 471 Mo) : le démarrage en mode par défaut ne change pas.

**Les vrais chiffres (62 questions, rang compté dans les 8 premiers).**

| Mode | hit@1 | hit@3 | hit@5 | hit@8 | MRR | temps moyen de recherche |
|---|---|---|---|---|---|---|
| `semantic` (défaut) | 74 % | 85 % | 89 % | 90 % | 0,795 | 38 ms |
| `hybrid` | 73 % | 87 % | 89 % | 89 % | 0,794 | 40 ms |
| `hybrid+rerank` | 85 % | 92 % | 94 % | 94 % | 0,882 | 2 526 ms |

Par type (MRR, dans l'ordre semantic / hybrid / hybrid+rerank) : direct 0,901 / 0,886 / 0,974 ; reformulations
0,708 / 0,740 / 0,865 ; bruitées 0,770 / 0,755 / 0,796 ; multilingues 0,492 / 0,500 / 0,667. Les temps varient
d'un passage à l'autre sur l'ordinateur portable (reranker : 2,5 s puis 3,2 s). L'image Docker avec le reranker
(`--build-arg WITH_RERANKER=1`) contient 465 Mo de fichiers en plus. Détail question par question : `results.md`.

**Choix et alternatives écartées.**
- **Pourquoi `semantic` reste le défaut.** La règle fixée avant de mesurer : garder une étape seulement si elle fait
  mieux sur hit@5 et sur le MRR. `hybrid` : hit@5 identique (89 %), MRR à 0,001 près ; il aide certaines
  reformulations mais en abîme d'autres. `hybrid+rerank` : nettement meilleur (+0,087 de MRR), mais 2,5 à 3 s de
  plus par question sur un processeur, au-delà du budget de 1,5 s, et +0,47 Go dans l'image.
- **RRF plutôt qu'une moyenne des scores** : le score cosinus (0,8) et le score BM25 (8,2) n'ont pas la même échelle ;
  les rangs, si. Alternative : normaliser puis pondérer les scores (un poids de plus à régler sur 62 questions).
- **Mots outils retirés et fusion des 50 premiers seulement.** Sans eux, la première version faisait **s'effondrer
  les questions multilingues** (MRR 0,167 au lieu de 0,492) : « de », « la », « les » apparaissent dans presque tous
  les chunks français, qui recevaient donc deux scores RRF, alors qu'un chunk en arabe ou en anglais n'en recevait
  qu'un (« Quels documents faut-il fournir... attestation de départ ? » : rang 1 → plus de 25). Les quatre variantes
  ont été mesurées (commit de l'étape 1) ; garder la meilleure est un choix fait sur l'éval, donc un léger
  ajustement au test.
- **`rank_bm25` plutôt qu'un moteur de recherche** (Elasticsearch, OpenSearch) : 503 chunks tiennent en mémoire ;
  un serveur de plus n'apporterait rien.
- **Reranker multilingue de 471 Mo** plutôt que `BAAI/bge-reranker-v2-m3` (2,3 Go, trop lourd pour un processeur) ou
  `cross-encoder/ms-marco-MiniLM-L6-v2` (91 Mo mais anglais seulement).

**Ce qui peut casser.**
- BM25 compare des mots exacts : « cmb d'absence max par semestre » passe du rang 1 au rang 19 en `hybrid`
  (« absence » ≠ « absences » ; il faudrait réduire les mots à leur racine).
- Les mots qui disent seulement « dans le passé » (« avant », « étaient », « anciennes ») font remonter le
  calendrier dans BM25 ; et le reranker lit « option » au pied de la lettre : pour « quelles étaient les anciennes
  options avant 2026 », la plaquette 2017 est au rang 8 en `semantic`, 10 en `hybrid`, 18 en `hybrid+rerank`.
  Ces deux reculs sont gardés comme tests `xfail` stricts dans `tests/test_hybrid.py`.
- Le reranker abîme aussi une question multilingue : « When is the resit exam session for third-year students? »,
  rang 2 → 17.
- Un mode inconnu dans `SEARCH_MODE` arrête le programme au chargement (message clair) ; sans réseau, le mode
  `hybrid+rerank` échoue si le modèle n'a jamais été téléchargé (ses tests sont alors sautés).

**Questions possibles.**
1. *Pourquoi ta recherche hybride n'est-elle pas activée ?* Mesurée sur 62 questions, elle n'améliore pas hit@5 et
   son MRR est dans le bruit ; la règle était fixée avant la mesure.
2. *Pourquoi 60 dans la formule RRF ?* C'est la valeur habituelle : elle aplatit l'écart entre les premiers rangs
   (1/61 et 1/62 sont proches), pour qu'aucun classement ne domine à lui seul.
3. *Le reranker est meilleur : pourquoi ne pas l'utiliser ?* 2,5 à 3 s de plus par question sur un processeur.
   Avec un GPU, ou en ne relisant que les 10 premiers, ce serait à remesurer.

---

## 7. `followup.py`

**Rôle.** Comprendre une question de suite (« et la fête de remise des diplômes ? ») grâce à la question
précédente.

**Entrée → sortie.** Entrée : `question`, `previous` (la dernière question qui a eu une réponse). Sortie :
`(réponse, chunks cités)`.

**Fonctions importantes.**
- `is_follow_up(question)` : vrai si la question commence par « et », « aussi », « pareil », « mais », « donc »...
  (`FOLLOW_UP_STARTS`) ou si elle a **3 mots ou moins**.
- `merge(first, second, k)` : prend les chunks **en alternance** dans deux classements, sans doublons.
- `ask_with_context(question, previous)` : pour une suite, cherche avec la question seule **et** avec
  « précédente + question », fusionne les deux, et précise dans le prompt que la question est peut-être une suite ;
  sinon, recherche normale. Puis `generate`, `retry_after_refusal` et `cited_sources` (partie 8).

**Choix.** Seulement la dernière question, pas tout l'historique : simple et peu coûteux. Fusion de deux recherches
plutôt que réécriture de la question par le LLM : pas d'appel de plus, et si la détection se trompe, la moitié des
chunks reste celle de la question seule.

**Ce qui casse.** La règle « 3 mots ou moins » traite aussi une question courte mais autonome comme une suite :
« forum entreprises date » (3 mots), posée après une autre question, est cherchée avec la précédente. La fusion
limite les dégâts mais n'est pas mesurée. Aucun bug enregistré.

**Questions possibles.**
1. *Pourquoi alterner plutôt que trier par score ?* Pour garantir une place aux deux interprétations.
2. *Comment gérerais-tu une vraie conversation ?* Garder plusieurs tours et réécrire la question en question
   autonome avant la recherche — ce que fait déjà `rephrase` après un refus.
3. *Que se passe-t-il si `previous` est vide ?* Recherche normale.

---

## 8. `ask.py`

**Rôle.** Appeler Gemini de façon robuste (modèles de secours, délai maximal, messages clairs) et donner une
seconde chance aux questions refusées.

**Entrée → sortie.** Entrée : un prompt (ou une question pour `ask()`). Sortie : le texte de Gemini, ou
`GeminiUnavailable` avec un message en français.

**Fonctions importantes.**
- `generate(prompt, temperature=None)` : essaie `MODELS` dans l'ordre (`gemini-3.1-flash-lite` puis
  `gemini-3.5-flash`) ; si un modèle est limité (`is_rate_limit`, erreur 429), en panne (`is_server_error`,
  500/503/504 ou délai dépassé) ou inexistant (`is_missing_model`, 404), on passe au suivant ; si tous échouent, on
  attend 20 s et on refait un tour ; sinon `GeminiUnavailable(LIMIT_MESSAGE ou BUSY_MESSAGE)`. Une autre erreur
  (un vrai bug) n'est **pas** avalée.
- Le client a un délai maximal de 30 s (`TIMEOUT_MS`).
- `is_refusal(answer)` : la réponse commence par « Je ne trouve pas cette information » (`REFUSAL`, la phrase
  imposée par la règle 3).
- `retry_after_refusal(question, answer, selected, previous=None)` : si refus, `rephrase()` réécrit la question
  (température 0, sigles de l'étudiant gardés, rien d'ajouté), on relance la recherche et la réponse **une fois** ;
  second refus → on garde le refus + `REPHRASE_HINT` (« Essayez de reformuler... »).
- `cited_sources(answer, selected)` : lit les `[n]` dans la réponse et renvoie les chunks correspondants.

**Choix.** Ordre des modèles **mesuré** (3 appels chacun le 2026-11-09 : flash-lite 0,6 / 6,6 / 13,5 s ;
gemini-3.8-flash retiré après trois 504). Relance seulement sur refus : 0 appel de plus pour une question
répondue, 2 de plus pour un refus (donc 3 au total). Alternative écartée : réécrire **toutes** les questions avant
la recherche (un appel de plus partout, et risque d'abîmer les bonnes questions).

**Ce qui casse.** Changer la phrase de refus dans `RULES` sans changer `REFUSAL` : plus aucune relance. Bugs réels :
- **pas de délai maximal** : un modèle qui ne répondait jamais bloquait la question indéfiniment (tests figés plus
  de 25 minutes) ;
- notre propre délai levait `httpx.ConnectTimeout`, que `is_server_error` ne reconnaissait pas → erreur 500 au lieu
  du modèle suivant ;
- la reformulation a d'abord **inventé** (« les modalités pour rendre le rapport confidentiel ») puis écrit « PFE »
  en toutes lettres, ce qui faisait perdre le chunk en anglais ; corrigé dans `REPHRASE_PROMPT`.

**Questions possibles.**
1. *Comment testes-tu sans appeler Gemini ?* Faux client dans `tests/test_ask.py` (`FakeModels`,
   `scripted_generate`).
2. *Pourquoi température 0 pour la reformulation ?* Pour avoir la même réécriture à chaque fois (reproductible).
3. *Combien coûte un refus ?* 3 appels au lieu de 1.

---

## 9. `api.py`

**Rôle.** Le serveur web (FastAPI) : il expose le pipeline à la page React et sert la page elle-même.

**Entrée → sortie.** `POST /ask {"question": ..., "previous": ...}` → réponse réelle :

```json
{"answer": "Le forum des entreprises a lieu le 17 novembre pour l'année universitaire 2026-2027 [1].",
 "sources": [{"n": 1, "source": "Calendrier universitaire 2026-2027",
              "file": "Calendrier_de_l'Année_Universitaire_26-27_1_1.pdf", "page": 1,
              "text": "Calendrier de l'année universitaire 26-27 — 17-nov Forum des entreprises"}],
 "corrected_query": null}
```

**Fonctions importantes.**
- `lifespan(app)` : au démarrage, vérifie `GEMINI_API_KEY`, importe `ask`, `build_prompt`, `followup` (donc charge
  le modèle et les embeddings **une seule fois**) et `load_titles()`.
- `RateLimiter.allow(ip)` : une file (`deque`) d'horaires par adresse IP ; on retire ceux de plus de 60 s ; au-delà
  de 20 → 429. Un verrou (`threading.Lock`) protège la file, car FastAPI traite plusieurs requêtes en parallèle.
- `ask_endpoint(body)` : appelle `followup.ask_with_context`, transforme `GeminiUnavailable` en **503** avec le
  message français, toute autre erreur en **500** générique (le détail va seulement dans les logs), remplace le
  nom de fichier par le `titre`.
- `cited_numbers(answer, count)` : retrouve les numéros [n] des sources renvoyées, avec la même règle que
  `cited_sources`.
- La validation est faite par **Pydantic** (`StringConstraints`) : question de 1 à 500 caractères, espaces retirés
  → sinon 422 automatique.
- À la fin, `app.mount("/", StaticFiles(...))` sert `frontend/dist` : la page et l'API ont la même adresse.

**Choix.** FastAPI : validation et documentation (`/docs`) automatiques. Limite de débit **en mémoire** plutôt que
Redis : rien à installer, suffisant pour un seul processus. Page servie par l'API : pas de CORS en production.

**Ce qui casse.** Monter `StaticFiles` **avant** les routes : `/ask` serait cherché comme un fichier. Bugs réels :
- dans Docker, le dossier de l'application appartenait à `root` → `PermissionError` sur `feedback.jsonl`, `/feedback`
  répondait 500 (corrigé dans le `Dockerfile`, trouvé par le test du conteneur) ;
- derrière un proxy, tous les visiteurs auraient la même IP et partageraient 20 requêtes/minute → `uvicorn
  --proxy-headers` dans le `Dockerfile`, vérifié (21e requête d'une IP → 429, une autre IP → 201).

**Questions possibles.**
1. *Pourquoi charger le modèle dans `lifespan` ?* Charger un modèle à chaque requête prendrait des secondes.
2. *Que voit l'utilisateur si Gemini est en panne ?* Un 503 avec un message français clair ; jamais la trace Python.
3. *Ta limite de débit marche-t-elle avec 4 serveurs ?* Non : un compteur par processus. Il faudrait un stockage
   partagé (Redis).

---

## 9 bis. `graph.py` (LangGraph, branche `langgraph`)

**Rôle.** Le même pipeline que `followup.ask_with_context`, écrit comme un graphe LangGraph : chaque étape est un
nœud, et les décisions (« refus ? », « reformulation utile ? ») sont des arêtes conditionnelles visibles.

**Entrée → sortie.** `graph.run(question, previous)` → `(réponse, chunks cités, requête corrigée)`. Vrai appel
(2026-11-20) : « Quand a lieu le forum des entreprises ? » → « Le forum des entreprises a lieu le 17 novembre [1] »,
source le calendrier, page 1.

**Fonctions importantes.**
- `RAGState` (TypedDict) : `question`, `previous`, `selected`, `answer`, `retried`, `sources`, `corrected_query`,
  plus `shown`, `first_answer`, `first_selected`, `retry_question`, nécessaires pour rendre **exactement** ce que
  rend `ask_with_context` (par exemple garder le premier refus si la seconde tentative échoue).
- Nœuds : `retrieve` (appelle `followup.select_chunks`), `generate` (appelle `followup.generate` pour la première
  réponse et `ask.generate` pour la seconde, comme le code d'origine), `rephrase_and_retrieve` (appelle
  `ask.retry_question`, `ask.retrieve`, `ask.retry_prompt_question`), `finalize` (appelle `ask.keep_refusal`,
  `ask.cited_sources`, `corrected_query`).
- Arêtes : `after_generate` (refus et pas encore réessayé → `rephrase_and_retrieve`, sinon `finalize`),
  `after_rephrase` (nouvelle question → `generate`, sinon `finalize`).

**Choix et alternatives écartées.** Pour que les nœuds **appellent** le code au lieu de le recopier, deux petites
extractions sans changement de comportement : `followup.select_chunks()` et, dans `ask.py`, `retry_question()`,
`retry_prompt_question()`, `keep_refusal()` ; `ask_with_context` et `retry_after_refusal` sont recomposées avec ces
fonctions. Alternative écartée : réécrire le pipeline dans le graphe (deux copies de la même logique, qui finiraient
par diverger). Le chemin d'origine reste disponible (`USE_LANGGRAPH=0`).

**Ce qui peut casser.** Si l'on modifie `ask_with_context` sans modifier le graphe (ou l'inverse), les deux chemins
divergent : `tests/test_graph.py` compare les deux dans 7 scénarios (réponse directe, relance réussie, second refus,
reformulation identique, Gemini indisponible pendant la reformulation, pendant la seconde réponse, pour la première
réponse), pour une question de suite et dans deux modes de recherche, y compris **les prompts envoyés à Gemini**.
`GeminiUnavailable` traverse le graphe sans changer de type, donc l'API répond toujours 503.

**Questions possibles.**
1. *Qu'apporte LangGraph ici ?* Le déroulé est explicite et inspectable (nœuds, arêtes conditionnelles, état), ce qui
   facilite l'ajout d'étapes (vérification de la réponse, outils) ; le résultat est identique, mesuré.
2. *Comment prouves-tu que le graphe fait la même chose ?* Mêmes réponses, mêmes chunks et mêmes prompts, dans le même
   ordre, que l'ancien chemin, avec un faux Gemini scripté et la vraie recherche.
3. *Pourquoi garder l'ancien chemin ?* Pour revenir en arrière sans redéployer (`USE_LANGGRAPH=0`) et pour servir de
   référence aux tests.

---

## 10. `frontend/` (React + Vite)

**Rôle.** L'interface de chat : question, réponse en Markdown (tableaux compris), citations cliquables, sources,
signalement.

**Entrée → sortie.** Entrée : ce que tape l'étudiant. Sortie : des appels relatifs `POST /ask`, `POST /feedback`,
et l'affichage.

**Fichiers et fonctions importantes.**
- `src/App.jsx` : la liste des **tours** (question + réponse, avec un statut `loading`/`done`/`error`).
  `previousQuestion(turns)` = dernière question **répondue**, envoyée comme `previous`. `ask()` crée un
  `AbortController` (le bouton « Arrêter » appelle `abort()`). `submit()` : en mode « Modifier », la nouvelle
  question **remplace** le dernier tour.
- `src/components/Turn.jsx` : `linkCitations` transforme « [2] » en lien `#cite-2` avec la regex
  `\[(\d+)\](?!\()`, et le composant `a` de `react-markdown` l'affiche comme un bouton ; `openCitation(n)` ouvre la
  carte qui contient l'extrait n et lui donne le focus.
- `src/groupSources.js` : `groupSources` regroupe les extraits par document et page (25 lignes du calendrier → une
  carte « 25 extraits ») et affiche une seule fois le début commun (`splitCommonStart`).
- `src/api.js` : `errorFor(status, detail)` traduit 503/429/422/autre en messages français ; erreur réseau → « Serveur
  injoignable ».
- `vite.config.js` : en développement, Vite renvoie `/ask`, `/feedback`, `/health` vers l'API (proxy).
- `src/styles.css` : couleurs dans des variables CSS (`--primary: #8b1e3f`), contrastes vérifiés (texte ≥ 6:1).

**Choix.** React + Vite plutôt que garder Streamlit (`app.py`) : contrôle complet de l'affichage (citations
cliquables, Modifier/Arrêter, mobile, accessibilité). Le front ne parle **jamais** à Gemini : la clé reste côté
serveur.

**Ce qui casse.** Changer le format des citations dans `RULES` (par exemple « (1) ») : plus de boutons. Bugs réels
trouvés par les tests dans Edge : la conversation collée à gauche (`.turns { margin: 0 }` écrasait le centrage),
les cartes de sources qui débordaient sur mobile (un nom de fichier sans retour à la ligne), des `id` HTML
construits avec le texte de la question (espaces → `id` invalides, remplacés par `useId`), et 25 cartes identiques
pour une question sur le calendrier (→ regroupement).

**Questions possibles.**
1. *Comment le bouton « Arrêter » fonctionne-t-il ?* `AbortController` annule l'attente côté navigateur ; le serveur
   termine quand même son appel à Gemini (limite connue).
2. *Pourquoi des chemins relatifs (`/ask`) ?* Même adresse que la page : pas de CORS, rien à changer entre dev et
   production.
3. *Comment as-tu testé l'interface ?* Scripts qui pilotent Edge sans fenêtre (protocole DevTools) : vraies
   réponses, captures, vérifications (focus, débordement mobile). Ils ne sont pas encore dans le dépôt.

---

## 11. `evaluate.py`

**Rôle.** Mesurer la qualité de la **recherche** sur 62 questions écrites à la main, et garder l'historique.

**Entrée → sortie.** Entrée : `eval_questions.json`. Exemple réel :

```json
{"question": "Le rapport de PFE  confidentiel ?", "source": "INTERNSHIP_AGREEMENT",
 "keywords": ["FYP report cannot be confidential"], "type": "noisy"}
```

Sortie : un tableau par type, et avec un argument (`python evaluate.py "ce qui a changé"`) une ligne dans
`results.md`. Dernier résultat : 74 % / 85 % / 89 % / 90 % (hit@1/3/5/8), MRR 0,795 ; direct 26 questions,
paraphrase 16, noisy 17, crosslingual 3.

**Fonctions importantes.**
- `is_correct(chunk, q)` : le chunk vient du bon fichier **et** contient tous les mots-clés. On ne stocke pas des
  numéros de chunk, car ils changent à chaque redécoupage ; les mots-clés survivent.
- `metrics(ranks)` : hit@k = proportion de questions dont le bon chunk est au rang ≤ k ; MRR = moyenne de 1/rang
  (0 si absent).
- `evaluate(mode)` : la boucle sur les questions. « BAD KEYWORDS » si aucun chunk ne peut correspondre (mots-clés
  faux) ; une question dont la réponse est dans un document archivé est cherchée **avec** les archives ; le rang est
  lu jusqu'à 25 (pour voir à quelle distance est un échec) mais **compté seulement s'il est dans les 8 premiers** ;
  mesure aussi le temps moyen de recherche.
- `changed_questions(before, after)` et `--compare` (branche `hybrid-search`) : les modes côte à côte et la liste
  des questions dont le rang a changé ; `--markdown` produit les tableaux de `results.md`.

**Choix.** On n'évalue que la recherche : gratuit, déterministe, quelques secondes. Alternatives : précision@k
(il faudrait étiqueter tous les bons chunks), nDCG (utile avec des degrés de pertinence), RAGAS (juge la réponse
avec un LLM : plus lent, payant, moins reproductible). Questions classées par type, car les 26 premières, trop
proches du texte des documents, avaient 100 % : impossible de mesurer un progrès.

**Ce qui casse.** Un mot-clé trop général accepte de mauvais chunks (score trop beau). Bug réel : le fichier n'avait
pas de garde `if __name__ == "__main__"` ; l'importer depuis un autre script **exécutait** toute l'évaluation, et
avec un argument sur la ligne de commande, cela a ajouté une ligne parasite dans `results.md` (retirée). Corrigé sur
la branche `hybrid-search` (`main()`). Et la fuite `eval_questions.json` → correcteur (partie 6) faussait les
scores ; pour la même raison, `eval_questions.json` n'a pas été modifié pendant le travail sur la recherche hybride.

**Questions possibles.**
1. *Pourquoi le MRR en plus de hit@k ?* hit@k dit si le LLM reçoit l'information ; le MRR dit à quel rang, et les
   LLM lisent mieux le début.
2. *Ton jeu de test est-il assez grand ?* Non : une question ≈ 1,6 point ; des écarts de moins de 4 points sont du
   bruit.
3. *Et la qualité des réponses ?* Pas mesurée automatiquement : c'est la prochaine étape.

---

## 11 bis. `evaluate_answers.py` et `eval_answers.json` (branche `answer-eval`)

**Rôle.** Mesurer les **réponses** écrites par Gemini, pas seulement la recherche : le pipeline complet tourne sur
30 questions, et chaque réponse est notée puis enregistrée pour être relue à la main.

**Entrée → sortie.** Entrée : `eval_answers.json`, 30 questions (20 reprises de `eval_questions.json`, 10 nouvelles).
Exemple réel :

```json
{"question": "Quand a lieu le forum des entreprises ?", "type": "direct",
 "must_contain": [["17 nov"]], "must_cite": "Calendrier", "should_refuse": false,
 "evidence": {"chunk_id": 21, "page": 1, "excerpt": "Calendrier de l'année universitaire 26-27 — 17-nov Forum des entreprises…"}}
```

Cinq types : `direct`, `paraphrase`, `noisy`, `a_refuser` (cantine, météo, salaire, date d'examen d'une matière,
semaines par matière : aucun chunk n'en parle) et `archive` (plaquette 2017). Sortie : le tableau ci-dessous,
`answer_runs/answers_<mode>.json` (chaque réponse, ses sources, les extraits envoyés à Gemini, le nombre d'appels)
et `answer_runs/doubtful_...md` (les réponses à relire). `answer_runs/` n'est pas dans git : il contient du texte
des documents.

**Fonctions importantes.**
- `normalize(text)` : minuscules, sans accents, apostrophes typographiques, tirets → espaces, « 65 % » → « 65% » ;
  ainsi « 17-nov » et « 17 Novembre » contiennent tous deux « 17 nov ».
- `fact_found(fact, answer)` : un fait est un texte, une expression régulière (préfixe `re:`), ou une liste de
  variantes acceptées (« six mois » ou « 6 mois »).
- `score(item, record)` : `facts_ok` (tous les faits présents), `cited_ok` (un fichier cité contient `must_cite`),
  `refusal_ok`, `false_refusal` (refus alors qu'une réponse existe), `invention` (réponse alors qu'il fallait
  refuser). Le refus est détecté comme dans `ask.is_refusal` : la réponse commence par « Je ne trouve pas cette
  information ».
- `run(mode, ...)` : fixe `SEARCH_MODE`, remplace `generate` par une version qui **compte** les appels (et une autre
  qui compte les vraies requêtes HTTP, secours entre modèles compris), appelle `followup.ask_with_context`, lit dans
  le dernier prompt les extraits réellement fournis (`excerpts_of`), et enregistre tout. **Cache** : une question
  déjà répondue n'est pas redemandée ; **quota** : pause après chaque appel, et sur `GeminiUnavailable` attente de
  60 s, jusqu'à 3 essais ; une question qui échoue n'est pas mise en cache et sera retentée.
- `write_doubtful(...)` : classe les réponses par signaux (fait absent, refus inattendu, source non citée, réponse
  longue sans [n]) et écrit les 10 premières avec la réponse et les extraits fournis.

**Les vrais chiffres (2026-11-20).**

| Mode | faits corrects | sources citées | refus corrects | faux refus | invention | temps moyen | appels Gemini / question |
|---|---|---|---|---|---|---|---|
| `semantic` (1er passage) | 21/25 | 23/25 | 5/5 | 3/25 | 0/5 | 6,7 s | 1,50 |
| `hybrid+rerank` (1er passage) | 21/25 | 23/25 | 5/5 | 2/25 | 0/5 | 6,0 s | 1,37 |
| `semantic` (final) | 24/25 | 24/25 | 5/5 | 2/25 | 0/5 | 6,3 s | 1,43 |
| `hybrid+rerank` (final) | 24/25 | 24/25 | 5/5 | 1/25 | 0/5 | 8,0 s | 1,30 |

Entre les deux, quatre changements, dans cet ordre :
1. **Deux bugs de la grille corrigés**, puis nouvelle notation **depuis le cache, sans appel** (21 → 23 faits corrects
   dans les deux modes). Lean Management : l'ancienne regex `coefficient\D{0,25}\b2\b` n'autorisait que 25
   caractères, les vraies réponses en mettent 72 et 102 (« (troisième année, semestre 5) ») ; la nouvelle autorise
   100 caractères sans chiffre ni point, une seule parenthèse où les chiffres sont permis, puis « 2 » sans décimale
   ni unité (testée sur 6 pièges : 2,5 ; 12 ; un autre chiffre avant ; « 2 heures »...). Contrôle continu : la
   question ne demande que le contrôle continu, « 65 % » retiré (chunk 70 : « 35 % contrôle continu »).
2. **Régression archive corrigée** : en `hybrid+rerank`, une question sur le passé (`wants_archive`) saute le
   reranker et garde l'ordre sémantique (plaquette 2017 : rang 18 → 8 ; « anciennes options » répondue).
3. **Synonyme « rentrée »** → « démarrage des cours, début des cours » : en recherche `semantic`, « C'est quand la
   rentrée ? » passe du rang 10 au rang 5 (hit@5 89 → 90 %, MRR 0,795 → 0,799), rien d'autre ne bouge.
4. **Relance des seules questions touchées** (5 questions × 2 modes, `--refresh --only`).

**Le cas « Quelles sont les options en 3ème année informatique ? » en `semantic`** : c'est une énumération, donc
25 extraits ; la note « choisir 6 matières optionnelles ... chaque panier d'option » est l'extrait [1] et 11
chunks « Panier » suivent. La réponse commence par la phrase de refus puis cite [1] : la limite vient de la
génération et du prompt (phrase de refus exacte de la règle 3), pas de la recherche. Rien n'a été modifié. Le temps comprend Gemini et varie énormément (de 1 s à 43 s quand un modèle de secours
prend le relais) : il ne mesure pas le coût de la recherche.

**Choix et alternatives écartées.**
- **Vérification par texte** plutôt qu'un LLM juge : gratuite, reproductible, sans appel de plus ; mais elle rate
  une bonne réponse formulée autrement, d'où la relecture à la main obligatoire. Alternatives : un LLM juge
  (RAGAS, ou Gemini lui-même) — plus souple, mais coûteux, variable, et un modèle qui se note lui-même.
- **Chaque fait attendu cite son chunk** (`evidence`), et un test vérifie qu'il s'y trouve : les réponses attendues
  viennent des documents, pas de la mémoire.
- **Les attentes ne sont pas corrigées après avoir vu les réponses** : sinon on ajuste le test aux résultats.
- Le jeu de **5 questions à refuser** vérifie le comportement le plus important (ne pas inventer), que l'éval de la
  recherche ne pouvait pas mesurer.

**Ce qui peut casser.** Les attentes sont du texte : deux défauts réels de la grille, vus en relisant les réponses
douteuses, puis corrigés comme des **bugs** (pas pour améliorer un score), chacun avec son motif dans le commit et
une note dans `eval_answers.json` ; les réponses n'ont pas été redemandées pour les re-noter. Une réponse qui
commence par la phrase de refus puis donne une information compte comme un refus. Si la
phrase de refus de la règle 3 change, `is_refusal` ne reconnaît plus les refus. Les appels coûtent du quota : sans
le cache, chaque relance referait les 30 × 1 à 3 appels.

**Questions possibles.**
1. *Comment sais-tu que ton assistant n'invente pas ?* 5 questions sans réponse dans les documents : 5 refus sur 5
   dans les deux modes ; et les faits attendus sont vérifiés dans la réponse.
2. *Pourquoi pas un LLM pour noter les réponses ?* Coût, variabilité, et le modèle se noterait lui-même ; la
   vérification par texte est imparfaite mais reproductible, et je relis les cas douteux.
3. *Ton score automatique est-il fiable ?* Non à 100 % : en relisant, quatre réponses correctes étaient comptées
   fausses à cause de deux attentes mal écrites ; je les ai corrigées en le documentant, et re-noté sans nouvel appel.
   C'est pour ça que la liste à relire fait partie de l'outil.

---

## Le parcours d'une question, du clic à la réponse

```
Étudiant : tape « quand est le forum des entreprises ? » puis Entrée
  │
  ▼  frontend/src/App.jsx  submit() → ask()
  │    nouveau tour "loading", AbortController, previous = dernière question répondue
  ▼  frontend/src/api.js  POST /ask  {"question": "...", "previous": null}   (chemin relatif)
  │
  ▼  api.py
  │    rate_limited()        20 requêtes/min par IP, sinon 429
  │    AskRequest            Pydantic : 1 à 500 caractères, sinon 422
  │    ask_endpoint()
  ▼  followup.py  ask_with_context(question, previous)
  │    is_follow_up ? → deux recherches fusionnées (merge) : sinon une seule
  ▼  build_prompt.py  retrieve()
  │    expand() = correct(normalize()) + abréviations + synonymes
  │    embedding "query: ..." · produit avec embeddings.npy (503 scores)
  │    (SEARCH_MODE=hybrid : + BM25, fusion RRF ; hybrid+rerank : + cross-encoder sur les 25 premiers)
  │    archives à -1 (sauf question sur le passé) · top 8 (25 si « liste tout »)
  ▼  build_prompt.py  build_prompt()   RULES + extraits [1]..[8] + question
  ▼  ask.py  generate()                 flash-lite → (si échec) 3.5-flash · 30 s max chacun
  │    réponse = refus ? → retry_after_refusal(): rephrase → retrieve → generate (une fois)
  ▼  ask.py  cited_sources()           les [n] cités → chunks
  ▼  api.py  numéros n, titre du document (documents_status.json), JSON
  │    GeminiUnavailable → 503 (message français) · autre erreur → 500 générique
  ▼  frontend  Turn.jsx
       Markdown (tableaux) · [n] → boutons · groupSources → cartes par document/page
       « Signaler une réponse fausse » → POST /feedback → feedback.jsonl
```

## Ce qui a été écrit avec l'aide de l'IA (et que tu dois savoir expliquer)

D'après git, tous les commits depuis le 9 octobre 2026 portent la mention `Co-Authored-By: Claude`. Le premier
commit (19 septembre, `ba43194`) ne la porte pas : il contient la base du pipeline (`chunk_documents.py`,
`table_chunks.py` sans les notes de bas de page, `article_chunks.py`, `embed_chunks.py`, la première version de
`build_prompt.py`, `ask.py`, `followup.py`, `app.py`, les petits outils). Git ne dit pas si l'IA a aidé pour ce
commit : toi seule le sais.

Écrit ou modifié avec l'IA, par commit :

| Commit | Contenu | À savoir expliquer |
|---|---|---|
| `eacc33a` (9 oct.) | énumération (`is_enumeration`, 25 chunks), archives (`documents_status.json`, `ARCHIVED`, `wants_archive`), éval par type, fuite de l'éval corrigée, regex des mois du calendrier | pourquoi une regex ; pourquoi -1.0 ; hit@k et MRR |
| `1bfad35` | `api.py` entier, `tests/test_api.py` | `lifespan`, Pydantic, 503 vs 500, `RateLimiter` (deque + verrou), CORS |
| `02a64bc` | tout `frontend/` | état des tours, `AbortController`, `linkCitations`, accessibilité |
| `00d0847` | délai de 30 s, ordre des modèles mesuré, `tests/test_ask.py` | pourquoi un délai ; erreurs « réessayables » ou non |
| `53f55bf` | nouvelles règles de `correct()`, `french_words.txt`, `tests/test_correct.py` | les 6 étapes de `fix_word`, distance d'édition |
| `ca9063f` | notes de bas de page, `SYNONYMS`, ligne « Vocabulaire » dans le prompt | pourquoi les trois étaient nécessaires |
| `91adca4` | titres des sources (`titre`, `load_titles`) | repli sur le nom de fichier |
| `ead4396` | `retry_after_refusal`, `rephrase`, 10 questions « noisy » | coût de 3 appels, diagnostic recherche vs refus |
| `c315a0e` | `groupSources`, règle de la colonne « Source » | pourquoi garder la numérotation |
| `67429ea`, `b32f119` | `Dockerfile`, `.dockerignore`, `deploy/prepare_space.py`, `DEPLOY.md`, `docs/demo.gif` | image en deux étapes, torch CPU, utilisateur non-root, `--proxy-headers`, liste blanche |
| branche `answer-eval` | `eval_answers.json`, `evaluate_answers.py`, `tests/test_evaluate_answers.py` | normalisation du texte, faux refus vs invention, cache et quota |
| branche `hybrid-search` (`e66b998` et le commit de l'étape 2) | `tokenize`, `rrf`, `search_scores`, `SEARCH_MODE`, `reranker()`, `evaluate.py --compare`, `tests/test_hybrid.py`, option `WITH_RERANKER` du `Dockerfile` | BM25, la formule RRF (exemple à la main), pourquoi le défaut reste `semantic`, cross-encoder vs embeddings |

Notions à maîtriser, car elles sont dans ce code : produit scalaire et similarité cosinus ; `np.argsort` ; distance
d'édition ; regex (groupes, `(?<!\w)`, `(?!\()`) ; requête HTTP et codes 200/201/422/429/500/503 ; CORS et
« même origine » ; état React et rendu ; `AbortController` ; image Docker en plusieurs étapes.

## Limites connues

- **Les réponses ne sont notées que sur 30 questions, par comparaison de texte** (`evaluate_answers.py`) : 24/25
  faits corrects, 5/5 refus corrects dans les deux modes ; restent fausses « Le rapport de PFE  confidentiel ? »
  (recherche) et, en `semantic`, « options en 3ème année informatique » (phrase de refus suivie de la réponse). Le score rate des réponses justes formulées autrement : la
  relecture à la main reste nécessaire.
- **Recherche sémantique par défaut** : les codes exacts et les documents en anglais (convention de PFE) sont mal
  classés pour une question en français. La recherche hybride (BM25 + RRF) existe mais n'améliore rien sur l'éval
  (hit@5 89 % = 89 %, MRR 0,794 contre 0,795), et elle a ses propres reculs (pas de racines de mots : « absence » ≠
  « absences »).
- **Le reranker améliore nettement la recherche mais il est trop lent sur un processeur** : MRR 0,882 au lieu de
  0,795, hit@5 94 % au lieu de 89 %, mais 2,5 à 3 s de plus par question et +0,47 Go dans l'image. Il reste
  optionnel (`SEARCH_MODE=hybrid+rerank`).
- **Le mode `hybrid` perd la plaquette 2017** pour « quelles étaient les anciennes options avant 2026 » (rang 10,
  test `xfail`) ; `hybrid+rerank` la retrouve au rang 8 depuis qu'il saute le reranker pour les questions sur le
  passé ; en sémantique elle n'est qu'au rang 8, à la limite.
- **Reformulations faibles** : 4 reformulations sur 16 n'ont jamais le bon chunk dans les 8 premiers.
- **La relance après refus récupère environ la moitié** des questions mal formulées (« PFE durée minimum » une
  fois sur deux, jamais « Le rapport de PFE  confidentiel ? »), et **un refus coûte 3 appels** à Gemini.
- **Les documents se contredisent sur la durée du PFE** : 15 semaines (convention, guide), « Minimum 16 semaines »
  (plans d'études).
- **« Liste tout » est partiel** : 25 chunks, alors que le calendrier a 50 lignes.
- **Synonymes ajoutés à la main**, mot par mot (« options » seulement).
- **Découpeurs liés à la mise en page et aux noms de fichiers** ; titres avec l'année en dur (`CALENDAR_TITLE`,
  `GUIDE_TITLE`).
- **Pas d'OCR**, **mémoire d'une seule question**, **limite de débit par processus**, **signalements perdus** sur un
  disque éphémère.
- **Non déployé** : l'image Docker est prête et testée sur un ordinateur seulement.

## Avec plus de temps

1. **Agrandir l'évaluation des réponses** (30 questions aujourd'hui) et la faire noter aussi par une personne ou un
   LLM juge, en gardant la vérification par texte comme base reproductible.
2. **Rendre le reranker utilisable** (il est mesuré et prêt, mais trop lent) : ne relire que les 10 premiers au lieu
   de 25, l'exporter en ONNX ou le quantifier pour un processeur, ou l'exécuter sur un GPU ; puis remesurer temps et
   MRR. Pour BM25 : réduire les mots à leur racine (« absences » → « absence ») et ignorer les mots qui disent
   seulement « dans le passé », avant de le remesurer.
3. **Agrandir le jeu d'évaluation**, surtout les questions multilingues (3 seulement) : avec 62 questions, une
   question vaut 1,6 point, et les écarts entre `semantic` et `hybrid` sont dans le bruit. Les nouvelles questions
   doivent être écrites sans regarder les résultats des modes, pour ne pas ajuster la recherche au test.
4. **Questions « liste tout » sans recherche** : garder le calendrier et les plans d'études sous forme de tableau
   structuré et répondre directement.
5. **Contrôle du découpage** : un test « nombre de lignes du PDF = nombre de chunks », pour ne plus perdre de lignes
   en silence comme avec les mois.
6. **Signaler les contradictions** entre documents (durée du PFE) au lieu d'en choisir une.
7. **Tests de l'interface dans le dépôt** (Playwright) et intégration continue qui lance `pytest` à chaque commit.
8. **Stockage persistant** des signalements, et une page d'administration pour `documents_status.json`.
