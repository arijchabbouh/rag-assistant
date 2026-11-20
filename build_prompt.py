import json
import os
import re
import sys
import unicodedata
from collections import Counter

import numpy as np
from rank_bm25 import BM25Okapi
from sentence_transformers import SentenceTransformer

MODEL_NAME = "intfloat/multilingual-e5-small"
TOP_K = 8          # chunks given to the LLM for a normal question
TOP_K_ENUM = 25    # ...for a "list them all" question (see is_enumeration)

chunks = json.load(open("chunks.json", encoding="utf-8"))
embeddings = np.load("embeddings.npy")
model = SentenceTransformer(MODEL_NAME)
# True for the chunks of a document marked "archive" in documents_status.json
ARCHIVED = np.array([c.get("status") == "archive" for c in chunks])


ABBREVIATIONS = {
    "cc": "contrôle continu",
    "ds": "devoir surveillé",
    "sp": "session principale",
    "sr": "session de rattrapage",
    "pfe": "projet de fin d'études",
    "pfa": "projet de fin d'année",
    "ue": "unité d'enseignement",
    "tp": "travaux pratiques",
    "td": "travaux dirigés",
    "info": "informatique",
    "dep": "département",
    "ens": "enseignant",
    "etud": "étudiant",
    "sem": "semestre",

}

# Students' words that the documents never use, with the documents' own wording, added to the search.
# Keys are regexes checked on the question without accents, in lowercase.
# "options": the Informatique study plan (3rd year) groups its elective courses in "paniers" (ISI6.Panier SI,
# ISI7.Panier Rx, ISI8.Panier Emb); its footnote says "choisir 6 matières optionnelles à raison des deux
# matières de chaque panier d'option". Other study plans (GSIL) do say "option": the original word stays in
# the question, these words are only added.
SYNONYMS = {
    r"options?": "panier d'option, matières optionnelles",
    # "C'est quand la rentrée ?": the calendar says "04-sept Démarrage des cours tous niveaux et spécialités"
    r"rentrees?": "démarrage des cours, début des cours",
}

RULES = """Tu es un assistant qui répond aux questions des étudiants de l'École Nationale d'Ingénieurs de Carthage (ENICarthage).

Règles :
1. Réponds UNIQUEMENT à partir des extraits numérotés ci-dessous. N'utilise aucune autre connaissance.
2. Cite tes sources entre crochets après chaque information, par exemple [1] ou [2][3].
3. Si les extraits ne contiennent pas la réponse, réponds exactement : « Je ne trouve pas cette information dans les documents fournis. » Ne devine pas.
4. Si la réponse dépend du cas (année, option, type de stage...), donne chaque cas ou précise lequel s'applique.
5. Réponds en français, de façon courte et claire.
6. Abréviations courantes : CC = contrôle continu ; DS = devoir surveillé ; SP = session principale ; SR = session de rattrapage ; PFE = projet de fin d'études ; UE = unité d'enseignement.
7. Mise en forme : si la réponse est une liste de plusieurs dates ou événements (calendrier), ou une liste de plusieurs matières avec plusieurs attributs (coefficient, volume horaire, évaluation...), présente-la dans un tableau Markdown : une ligne par événement ou par matière, une colonne par attribut. Ne mets une colonne « Source » que si les lignes viennent de plusieurs documents différents ; sinon, mets la citation [n] à la fin de la dernière cellule de chaque ligne (exemple, toutes les lignes viennent du calendrier : « | Date | Événement | » puis « | 17-nov | Forum des entreprises [3] | »). Si la réponse tient en une seule information, réponds par une phrase, sans tableau.
8. Si la question demande une liste complète (toutes les dates, toutes les matières, tous les examens...), donne tous les éléments présents dans les extraits, puis termine par cette phrase exacte : « Attention : cette liste peut être incomplète, vérifiez le document source. » Seule exception : quand tous les éléments viennent d'un seul extrait qui est lui-même une liste (par exemple un extrait « Liste des matières »).
9. Un extrait marqué « DOCUMENT ARCHIVÉ » décrit une situation ancienne, qui n'est peut-être plus valable. Si tu l'utilises, dis clairement dans la réponse que l'information vient d'un ancien document."""


def strip_accents(text):
    return "".join(c for c in unicodedata.normalize("NFD", text) if unicodedata.category(c) != "Mn")


EXTRA_WORDS = """pourcentage combien quelle quelles quels quand comment pourquoi durée limite
dernier dernière délai inscription examen examens moyenne moyennes crédits crédit coefficient
absence absences rattrapage session sessions stage stages projet soutenance soutenances rapport
dépôt calendrier règlement diplôme classement semestre année années matière matières cours
heures volume horaire obligatoire autorisé tolérées tolérée nombre maximum minimum date dates
étudiant étudiants élève élèves ingénieur département option formation""".split()

WORD_COUNTS = Counter(w for c in chunks for w in re.findall(r"[^\W\d_]{2,}", c["text"].lower()))
WORD_COUNTS.update(EXTRA_WORDS)
BY_PLAIN = {}   
for _word, _n in WORD_COUNTS.most_common():
    BY_PLAIN.setdefault(strip_accents(_word), _word)


def normalize(question):
    """If the question is mostly UPPERCASE, lowercase it (the search model is case-sensitive)."""
    letters = [c for c in question if c.isalpha()]
    if letters and sum(c.isupper() for c in letters) / len(letters) > 0.6:
        return question.lower()
    return question


def edit_distance(a, b, limit):
    """Edits needed to turn a into b (insert, delete, replace, swap two neighbours)."""
    if abs(len(a) - len(b)) > limit:
        return limit + 1
    prev2, prev = None, list(range(len(b) + 1))
    for i in range(1, len(a) + 1):
        cur = [i] + [0] * len(b)
        for j in range(1, len(b) + 1):
            cost = 0 if a[i - 1] == b[j - 1] else 1
            cur[j] = min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + cost)
            if i > 1 and j > 1 and a[i - 1] == b[j - 2] and a[i - 2] == b[j - 1]:
                cur[j] = min(cur[j], prev2[j - 2] + 1)
        prev2, prev = prev, cur
    return prev[-1]


# Everyday French words that are never "corrected" (the documents don't contain all of them: "quel", "menu"...).
# Edited by hand in french_words.txt.
COMMON_WORDS = {
    w for line in open("french_words.txt", encoding="utf-8") if not line.lstrip().startswith("#")
    for w in re.findall(r"[^\W\d_]+", line.lower())
}

# Endings of plural, feminine and conjugated forms. Two words that differ only by these endings are two forms
# of the same word ("visitent" / "visites", "accordée" / "accorder", "langue" / "langues"): the student's form
# is kept, the search model handles it.
INFLECTIONS = ("", "s", "x", "e", "es", "é", "ée", "és", "ées", "er", "ez", "ent", "ant", "ants", "ante", "antes",
               "ons", "ait", "ais", "aient")
INFLECTIONS_PLAIN = sorted({strip_accents(s) for s in INFLECTIONS}, key=len, reverse=True)


def same_word_other_form(a, b):
    """True if a and b (without accents) are the same stem with two different endings: "visitent" / "visites"."""
    if a == b:              # only the accents differ ("delai" / "délai"): a real fix, not another form
        return False
    for ending in INFLECTIONS_PLAIN:
        if a.endswith(ending):
            stem = a[: len(a) - len(ending)]
            if len(stem) >= 3 and b.startswith(stem) and b[len(stem):] in INFLECTIONS_PLAIN:
                return True
    return False


def correct(question):
    """Fix missing accents and small typos, using the words found in the documents.
    Never touches a word that is already correct French: a document word, a common word (french_words.txt),
    a word typed with accents (only accent-less words get accents), or another form of the candidate word."""
    def fix_word(match):
        word = match.group(0)
        low = word.lower()
        if len(low) < 3 or low in WORD_COUNTS or low in ABBREVIATIONS or low in COMMON_WORDS:
            return word
        if word.isupper() and len(word) <= 5:      # probably an acronym (GSIL, INFO...)
            return word
        plain = strip_accents(low)
        # same letters, other accents: only when the student typed no accent at all ("delai" -> "délai");
        # a word typed with accents ("noté") is taken as written
        best = BY_PLAIN.get(plain) if plain == low else None
        if best is None and len(plain) >= 4:        # a typo: closest known word
            limit = 1 if len(plain) <= 7 else 2
            scored = []
            for w in BY_PLAIN:
                if w[0] != plain[0] or abs(len(w) - len(plain)) > limit:
                    continue
                d = edit_distance(plain, w, limit)
                if d <= limit:
                    scored.append((d, -WORD_COUNTS[BY_PLAIN[w]], w))
            if scored:
                best = BY_PLAIN[min(scored)[2]]
        if best is None or best == low:
            return word
        if same_word_other_form(plain, strip_accents(best)):
            return word
        return best.capitalize() if word[0].isupper() else best
    return re.sub(r"[^\W\d_]+", fix_word, question)


def expand(question, fix=True):
    """The text used for the search: fixed typing + full form of known abbreviations + documents' synonyms."""
    if fix:
        question = correct(normalize(question))
    found = []
    for abbr, full in ABBREVIATIONS.items():
        if re.search(rf"(?<!\w){abbr}(?!\w)", question, re.IGNORECASE):
            found.append(full)
    found += synonyms_for(question)
    return question + (" (" + "; ".join(found) + ")" if found else "")


def synonyms_for(question):
    """The documents' words for the students' words of this question (SYNONYMS).
    The synonyms describe the CURRENT documents. A question about the past ("les anciennes options")
    means the old wording (the 2017 brochure's "spécialités"), so nothing is added."""
    if wants_archive(question):
        return []
    plain = strip_accents(question.lower())
    return [words for pattern, words in SYNONYMS.items() if re.search(rf"(?<!\w){pattern}(?!\w)", plain)]


# ----------------------------------------------------------------- enumeration

# "list them all" questions: an exhaustive wording followed by a generic plural noun.
# Checked on the question without accents, in lowercase.
ENUM_STARTS = (r"(?:tou(?:te)?s les|liste (?:complete )?(?:des|de toutes les|de tous les)|l.ensemble des"
               r"|quel(?:le)?s sont (?:toutes les|tous les|les))")
ENUM_NOUNS = (r"(?:dates?|evenements?|echeances?|delais?|matieres?|cours|modules?|options?|specialites?"
              r"|filieres?|examens?|soutenances?|stages?|unites? d.enseignement|ue)")
ENUMERATION = re.compile(rf"(?<!\w){ENUM_STARTS}\s+(?:\w+\s+)?{ENUM_NOUNS}(?!\w)")


def is_enumeration(question):
    """True for a question that asks for a whole list ("toutes les dates", "liste des matières")."""
    return bool(ENUMERATION.search(strip_accents(question.lower())))


def top_k_for(question):
    """How many chunks to give the LLM: more for a "list them all" question, which needs many lines."""
    return TOP_K_ENUM if is_enumeration(question) else TOP_K


# --------------------------------------------------------------------- archives

# The question asks about the past: "ancien", "avant", "archive", "précédent", or a year ("en 2017").
# Checked on the question without accents, in lowercase.
ARCHIVE_WORDS = re.compile(r"(?<!\w)(?:ancien(?:ne)?s?|avant|archives?|precedente?s?|en (?:19|20)\d\d)(?!\w)")


def wants_archive(question):
    """True when the question explicitly asks about old documents."""
    return bool(ARCHIVE_WORDS.search(strip_accents(question.lower())))


# ---------------------------------------------------------------------- search

# ------------------------------------------------------------- keyword search (BM25)

# Words and codes, in lowercase without accents. A code keeps its punctuation ("2.2", "isi6.panier", "22,5",
# "10/20", "26-27") and also gives its parts ("isi6", "panier"), so "ISI6" alone still finds "ISI6.Panier".
# Words of one letter are dropped (the "l" of "l'année").
TOKEN = re.compile(r"[a-z0-9]+(?:[.,/\-][a-z0-9]+)*", re.IGNORECASE)

# Function words (French and English, without accents). Kept, they make almost every chunk "match" the question
# in BM25, so almost every French chunk gets two RRF scores and a chunk in another language only one.
STOPWORDS = set("""
de du des la le les un une et ou en au aux a ce ces cet cette se sa son ses mon ma mes ton ta tes leur leurs
nos vos notre votre il elle ils elles on je tu nous vous me te lui y que qui quoi dont ne pas plus est sont
etre avoir ai as avons avez ont fait faut peut pour par sur sous dans avec sans entre vers chez est-ce
quel quelle quels quelles comment combien quand pourquoi ou si ca cela
the of and or to in on at by for from with is are be an as it its this that which what when how do does
""".split())


def tokenize(text):
    """Tokens for BM25: "Quelle est l'UE 2.2 du Génie ?" -> ["ue", "2.2", "genie"].
    A word written in capitals is an acronym and is always kept: "SI" (Panier SI) is not the French "si"."""
    tokens = []
    for written in TOKEN.findall(strip_accents(text)):
        token = written.lower()
        if token in STOPWORDS and not (written.isupper() and len(written) >= 2):
            continue
        if len(token) >= 2:
            tokens.append(token)
        parts = re.split(r"[.,/\-]", token)
        if len(parts) > 1:
            tokens.extend(p for p in parts if len(p) >= 2 and p not in STOPWORDS)
    return tokens


BM25 = BM25Okapi([tokenize(c["text"]) for c in chunks])   # built once, when the module is loaded

RRF_K = 60   # the usual constant of Reciprocal Rank Fusion: rank 1 is worth 1/61, rank 10 is worth 1/70
# Only the top RRF_DEPTH of each ranking take part in the fusion: far down a ranking, the order means little,
# and every chunk would otherwise get a small score from both rankings.
RRF_DEPTH = 50


def rrf(rankings, n, k=RRF_K):
    """Reciprocal Rank Fusion of several rankings (lists of chunk indexes, best first) over n chunks:
    score(chunk) = sum over the rankings that contain it of 1 / (k + rank), rank starting at 1."""
    scores = np.zeros(n)
    for ranking in rankings:
        for rank, i in enumerate(ranking, start=1):
            scores[i] += 1.0 / (k + rank)
    return scores


# ------------------------------------------------------------------- search modes

SEARCH_MODES = ("semantic", "hybrid", "hybrid+rerank")
DEFAULT_SEARCH_MODE = "semantic"
SEARCH_MODE = os.environ.get("SEARCH_MODE", DEFAULT_SEARCH_MODE)
if SEARCH_MODE not in SEARCH_MODES:
    raise SystemExit(f"SEARCH_MODE={SEARCH_MODE!r}: use one of {', '.join(SEARCH_MODES)}")


# Reranker (mode "hybrid+rerank"): a cross-encoder reads the question and each candidate TOGETHER and gives a
# relevance score; slower than comparing two precomputed embeddings, so it only reorders the RERANK_DEPTH best
# chunks of the fusion. Multilingual (fr, en, ar), Apache-2.0, 471 MB. Loaded on first use only.
RERANK_MODEL = "cross-encoder/mmarco-mMiniLMv2-L12-H384-v1"
RERANK_DEPTH = 25
_reranker = None


def reranker():
    global _reranker
    if _reranker is None:
        from sentence_transformers import CrossEncoder
        _reranker = CrossEncoder(RERANK_MODEL)
    return _reranker


def search_scores(text, allowed, mode):
    """One score per chunk (higher = better) for the search text. Chunks not allowed get -1."""
    vec = model.encode(["query: " + text], normalize_embeddings=True)[0]
    semantic = embeddings @ vec
    if mode == "semantic":
        scores = semantic.copy()
    else:
        ids = np.flatnonzero(allowed)
        by_meaning = ids[np.argsort(semantic[ids])[::-1]]
        keyword = BM25.get_scores(tokenize(text))
        matched = ids[keyword[ids] > 0]                 # chunks sharing no word with the question get nothing
        by_words = matched[np.argsort(keyword[matched])[::-1]]
        scores = rrf([by_meaning[:RRF_DEPTH], by_words[:RRF_DEPTH]], len(chunks))
        if mode == "hybrid+rerank":
            candidates = ids[np.argsort(scores[ids])[::-1][:RERANK_DEPTH]]
            relevance = reranker().predict([(text, chunks[i]["text"]) for i in candidates])
            # the candidates move above every other chunk (fusion scores are below 0.04), in the reranker's order
            for position, i in enumerate(candidates[np.argsort(relevance)[::-1]]):
                scores[i] = 2.0 - position / 100
    scores[~allowed] = -1.0     # lower than any real score: these chunks go last
    return scores


def retrieve(question, k=None, fix=True, include_archive=None, mode=None):
    """Return the k chunks closest to the question (k chosen from the question if not given).
    Chunks of archived documents are left out, unless the question asks about the past.
    mode: "semantic" (embeddings only), "hybrid" (embeddings + BM25, fused by RRF) or "hybrid+rerank" (the 25 best
    of the fusion reordered by a cross-encoder); default SEARCH_MODE."""
    if k is None:
        k = top_k_for(question)
    if include_archive is None:
        include_archive = wants_archive(question)
    mode = mode or SEARCH_MODE
    if mode not in SEARCH_MODES:
        raise ValueError(f"unknown search mode {mode!r}")
    if mode == "hybrid+rerank" and wants_archive(question):
        # The reranker reads "options" literally and put the GSIL "Option : ..." chunks first: for "quelles étaient
        # les anciennes options avant 2026" the 2017 brochure fell to rank 18. For a question about the past, the
        # semantic order is kept (brochure at rank 8).
        mode = "semantic"
    allowed = np.ones(len(chunks), dtype=bool) if include_archive else ~ARCHIVED
    scores = search_scores(expand(question, fix), allowed, mode)
    return [chunks[i] for i in np.argsort(scores)[::-1][:k]]


def build_prompt(question, selected):
    excerpts = "\n\n".join(
        f"[{n}] ({c['source']}, page {c['page']}"
        f"{', DOCUMENT ARCHIVÉ' if c.get('status') == 'archive' else ''})\n{c['text']}"
        for n, c in enumerate(selected, start=1)
    )
    # The model does not link the student's word to the documents' word on its own ("options" vs
    # "matières optionnelles, panier d'option": refused 2/2 without this line, answered 2/2 with it).
    words = synonyms_for(question)
    vocabulary = (f"\n(Vocabulaire des documents pour cette question : {'; '.join(words)}.)" if words else "")
    return f"{RULES}\n\nEXTRAITS :\n\n{excerpts}\n\nQUESTION : {question}{vocabulary}\n\nRÉPONSE :"


if __name__ == "__main__":
    question = " ".join(sys.argv[1:])
    selected = retrieve(question)
    with open("prompt.txt", "w", encoding="utf-8") as f:
        f.write(build_prompt(question, selected))
    print("Search used:", expand(question))
    print("Enumeration question:", is_enumeration(question), f"-> {len(selected)} chunks")
    print("Prompt saved to prompt.txt. Sources retrieved:")
    for n, c in enumerate(selected, start=1):
        print(f"  [{n}] {c['source']} (page {c['page']})")