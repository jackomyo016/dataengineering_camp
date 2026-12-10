"""
SCRIPT 4/4 : post-traitement du fichier final pour l'analyse

À partir du fichier produit par le script 3, ajoute les colonnes dérivées :
  - Années, Jour / Nuit, Date_1, Mois (à partir de Date et Heure)
  - Durée en minute, Durée en seconde, Durée par tranche (à partir de Durée)
  - CATEGORIE_MOTIF : catégorie du motif. La correspondance se fait d'abord par le dictionnaire mapping_motifs,
    puis par égalité après normalisation (accents, casse, apostrophes, espaces, pluriels). Les règles déterministes
    traitent ensuite les préfixes de contexte (« COVID 19 ... » : on juge le concept sous-jacent) et les
    qualificatifs (« ... professionnel », « dans le cadre des études » : ils ne changent pas le concept de base).
    Pour un motif encore non reconnu, Albert est appelé en reasoning high : si le motif évoque quasiment la même
    chose qu'une clé (même concept, même situation, même si la formulation diffère), la valeur de cette clé est
    retournée ; s'il n'a vraiment rien à voir avec aucune clé, il est classé dans « Autres ».
  - CATEGORIE_METIER.1 : même logique appliquée à mapping_metiers, à partir de TOUTES_BRANCHES_PRO (details) ;
    si aucun concept ne correspond, une nouvelle clé est créée avec une valeur identique.

ENTRÉE  : <...>_transforme.xlsx produit par le script 3 (colonnes Motif, Date, Heure, Durée)
SORTIES :
  - aucune : le résultat est affiché dans la console (dataset_test), aucun fichier de données n'est écrit
  - corresp_motif_categorie.json -> mémoire des motifs jugés par Albert (relue à chaque run : un motif déjà
    associé à une valeur n'est pas rejugé)
  - corresp_metier_categorie.json -> mémoire des métiers / branches jugés par Albert (même principe)
  - cache_albert.json -> cache des réponses Albert (partagé avec les scripts 1 à 3 : à garder dans le même dossier)
Prérequis : fichier .env avec ALBERT_KEY_KARIM=... (seulement si des motifs non reconnus doivent être jugés)
"""

import argparse, datetime, hashlib, json, os, re, threading, time, unicodedata
from concurrent.futures import ThreadPoolExecutor, as_completed

import numpy as np
import pandas as pd
import requests
from dotenv import load_dotenv


months = ['janv.','févr.', 'mars', 'avr.', 'mai', 'juin','juil.', 'août', 'sept.', 'oct.', 'nov.', 'déc.']
months = {(pos+1):month for pos, month in enumerate(months)}


# Dictionnaire de référence : clé = motif tel qu'il peut apparaître, valeur = catégorie d'analyse.
# Un motif absent de ce dictionnaire est comparé aux clés après normalisation, puis jugé par Albert si besoin.
mapping_motifs = {
    "Agressions / Incivilités": "Motifs professionnels",
    "Anxiété liée à l'actualité": "Motifs personnels",
    "Anxiété liée à l'avenir": "Anxiété/ stress lié à l'avenir",
    "Anxiété liée à la reprise des cours": "Parcours étudiant",
    "Anxiété liée à la reprise du travail": "Motifs professionnels",
    "Anxiété liée aux examens": "Parcours étudiant",
    "Anxiété liée aux réorganisations": "Motifs professionnels",
    "Contraintes liées aux cond. de travail": "Motifs professionnels",
    "Demande / Préparation / Suite intervention sur site": "Demande d'informations",
    "Demande concernant un camarade": "Parcours étudiant",
    "Demande concernant un tiers": "Motifs professionnels",
    "Demande d'informations.": "Demande d'informations",
    "Demande de conseil en management": "Motifs professionnels",
    "Demande de conseil orientation": "Demande d'informations",
    "Demande de conseil pour un collègue": "Motifs professionnels",
    "Demande de conseil pour un patient / Usager": "Motifs professionnels",
    "Demande de renseignements actions sociales": "Demande d'informations",
    "Démotivation / Décrochage scolaire": "Parcours étudiant",
    "Démotivation professionnelle": "Motifs professionnels",
    "Difficulté à suivre les cours en présentiel / En distanciel": "Parcours étudiant",
    "Difficulté d'intégration / Isolement": "Motifs personnels",
    "Difficulté pendant le stage / Job étudiants": "Parcours étudiant",
    "Difficultés relationnelles : relations collègues / Autres": "Motifs professionnels",
    "Difficultés relationnelles : relations enseignants / Personnels scolaires": "Parcours étudiant",
    "Difficultés relationnelles : relations étudiants": "Parcours étudiant",
    "Difficultés relationnelles : relations managériales": "Motifs professionnels",
    "Epuisement en lien avec les études": "Parcours étudiant",
    "Epuisement professionnel / Surcharge de travail": "Motifs professionnels",
    "Equilibre étude / Famille": "Parcours étudiant",
    "Equilibre vie professionnelle / Personnelle": "Motifs personnels",
    "Isolement professionnel": "Motifs professionnels",
    "Manque de reconnaissance": "Motifs professionnels",
    "Parcours étudiant": "Parcours étudiant",
    "Pb d'ordre éthique / conflit de valeur": "Motifs personnels",
    "Pb de santé en lien avec l'activité": "Motifs professionnels",
    "Personnel (autre)": "Motifs personnels",
    "Personnel (cause économique)": "Motifs personnels",
    "Personnel (cause familiale)": "Motifs personnels",
    "Personnel (proche aidant)": "Motifs personnels",
    "Perte de repère suite changement": "Motifs personnels",
    "Préparation entretien": "Parcours étudiant",
    "Problèmes d'organisation du travail": "Motifs professionnels",
    "Ressenti de discrimination": "Ressentis de discrimination / harcèlement",
    "Ressenti de harcèlement moral": "Ressentis de discrimination / harcèlement",
    "Ressenti de harcèlement sexuel": "Ressentis de discrimination / harcèlement",
    "Sexisme": "Ressentis de discrimination / harcèlement",
    "Souhait ou refus de mobilité": "Motifs personnels",
    "Sur sollicitations émotionnelles": "Motifs personnels",
    "Témoin de maltraitance": "Motifs professionnels",
    "Traumatisme / Deuil": "Motifs personnels",
    "": "Autres",
    "COVID 19 Anxiété liée au coronavirus": "COVID-19",
    "Placardisation / Sous employabilité": "Ressentis de discrimination / harcèlement",
    "Pb d'organisation du travail": "Motifs professionnels",
    "Agression / Incivilité": "Motifs professionnels",
    "Pb d’ordre éthique / Conflit de valeur": "Motifs personnels"
}

mapping_metiers = {
    "ADMINISTRATIF / CADRE SANTE": "ADMINISTRATIF",
    "AGENT DE SERVICE ASH": "PARAMEDICAL",
    "AIDE SOIGNANT": "PARAMEDICAL",
    "AUTRES PROFESSIONNELS DE LA SANTE": "AUTRES",
    "DENTISTE": "MEDICAL",
    "ETUDIANT HORS SANTE": "ETUDIANT HORS SANTE",
    "GRAND PUBLIC": "AUTRES",
    "INFIRMIER": "PARAMEDICAL",
    "JOURNALISTE": "JOURNALISTE",
    "KINE": "PARAMEDICAL",
    "MEDECIN": "MEDICAL",
    "NC": "NC",
    "ORTHOPHONISTE": "PARAMEDICAL",
    "PHARMACIEN": "MEDICAL",
    "PSYCHOLOGUE": "PARAMEDICAL",
    "SAGE FEMME": "MEDICAL",
    "SERVICE MEDICO SOCIAL": "MEDICO-SOCIAL",
    "VETERINAIRE": "AUTRES",
    "NON PRIS EN CHARGE" : "NON PRIS EN CHARGE"
}

FICHIER_METIERS = "corresp_metier_categorie.json"
AUTRES_METIERS = "AUTRES"
CRITERE_METIERS = "même concept ou nouvelle clé"
TAILLE_LOT_METIERS = 5
WORKERS_METIERS = 4



# ---------------------------------------------------------------------------
# Affectation des motifs : dictionnaire, normalisation, puis jugement Albert
# ---------------------------------------------------------------------------

load_dotenv()

API_KEY = os.environ.get("ALBERT_KEY", "")
URL = "https://albert.api.etalab.gouv.fr/v1/chat/completions"
MODELE = "openai/gpt-oss-120b"
HEADERS = {"accept": "application/json", "Authorization": f"Bearer {API_KEY}"}
EFFORT = "high"
CACHE = "cache_albert.json"
FICHIER_MOTIFS = "corresp_motif_categorie.json"
AUTRES = "Autres"
CRITERE = "même concept ou nouvelle clé"
TAILLE_LOT_MOTIFS = 5
WORKERS_MOTIFS = 4

cache = json.load(open(CACHE, encoding="utf-8")) if os.path.exists(CACHE) else {}
verrou_cache = threading.Lock()


class Indisponible(Exception):
    pass


def appeler(prompt, tentatives=5, effort=EFFORT):
    """Appel Albert avec cache sur disque (même fichier que les autres scripts)."""
    cle = hashlib.sha1((MODELE + prompt).encode("utf-8")).hexdigest()
    if cle in cache:
        return cache[cle]
    if not API_KEY:
        raise Indisponible("ALBERT_KEY_KARIM absente")

    avec_reasoning = True
    for t in range(tentatives):
        payload = {
            "model": MODELE,
            "messages": [{"role": "user", "content": prompt}],
            "temperature": 0,
            "max_completion_tokens": 16000,
            "stream": False,
        }
        if avec_reasoning:
            payload["reasoning_effort"] = effort

        try:
            r = requests.post(URL, headers=HEADERS, json=payload, timeout=300)
        except requests.RequestException as e:
            print(f"  réseau : {e.__class__.__name__}, nouvel essai")
            time.sleep(5 * (t + 1))
            continue

        if r.status_code == 200:
            try:
                choix = r.json()["choices"][0]
                texte = choix["message"].get("content") or ""
            except Exception:
                texte, choix = "", {}
            if texte.strip():
                with verrou_cache:
                    cache[cle] = texte
                    tmp = CACHE + ".tmp"
                    with open(tmp, "w", encoding="utf-8") as f:
                        json.dump(cache, f, ensure_ascii=False)
                    os.replace(tmp, CACHE)
                return texte
            print(f"  réponse vide (finish_reason={choix.get('finish_reason')}), nouvel essai")
            time.sleep(3)
            continue

        print(f"  HTTP {r.status_code} : {r.text[:200]}")
        if r.status_code in (400, 422) and "reasoning_effort" in payload:
            avec_reasoning = False
            continue
        if r.status_code in (401, 403):
            raise Indisponible("clé ALBERT_KEY_KARIM invalide ou droits insuffisants")
        if r.status_code == 404:
            raise Indisponible(f"modèle introuvable : {MODELE}")
        if r.status_code == 429:
            time.sleep(float(r.headers.get("Retry-After", 10 * (t + 1))))
        else:
            time.sleep(5 * 2 ** t)

    raise Indisponible("Albert indisponible après plusieurs tentatives")


def _normaliser_motif(texte):
    """Casse, accents, apostrophes et espaces neutralisés pour comparer deux motifs."""
    texte = unicodedata.normalize("NFKD", str(texte))
    texte = "".join(c for c in texte if not unicodedata.combining(c))
    texte = texte.replace("’", "'").replace("‘", "'").replace("`", "'")
    texte = re.sub(r"\s+", " ", texte).strip().casefold()
    return texte.strip(" .,;:!?")


def _index_normalise(mapping):
    """Clé normalisée -> valeur ; une clé normalisée ambiguë est écartée."""
    index, ambigus = {}, set()
    for cle, valeur in mapping.items():
        normale = _normaliser_motif(cle)
        if not normale:
            continue
        if normale in index and index[normale] != valeur:
            ambigus.add(normale)
        index[normale] = valeur
    for normale in ambigus:
        index.pop(normale, None)
    return index


def _normaliser_pluriel(texte):
    """Normalisation insensible au pluriel simple : « problèmes » et « problème » se rejoignent."""
    mots = _normaliser_motif(texte).split(" ")
    return " ".join(mot[:-1] if len(mot) > 3 and mot.endswith("s") else mot for mot in mots)


def _index_pluriel(mapping):
    """Clé normalisée sans pluriel simple -> valeur ; une clé ambiguë est écartée."""
    index, ambigus = {}, set()
    for cle, valeur in mapping.items():
        normale = _normaliser_pluriel(cle)
        if not normale:
            continue
        if normale in index and index[normale] != valeur:
            ambigus.add(normale)
        index[normale] = valeur
    for normale in ambigus:
        index.pop(normale, None)
    return index


# « COVID 19 », « COVID-19 », « COVID19 », « COVID : » ... : marqueur de contexte, pas le concept lui-même.
_PREFIXE_COVID = re.compile(r"^\s*covid[\s\-–]*19?\s*[:\-–]?\s*(?P<reste>\S.*)$", re.IGNORECASE)

# Qualificatifs de contexte qui ne changent pas le concept de base.
_QUALIFICATIF = re.compile(
    r"\s+(?:professionnel(?:le)?|au\s+travail|li[ée]e?\s+au\s+travail|"
    r"dans\s+le\s+cadre\s+(?:professionnel|des\s+études|de\s+l['’]étude)|"
    r"li[ée]e?\s+aux\s+études|personnel(?:le)?)\s*$",
    re.IGNORECASE)


def _sans_prefixe_covid(texte):
    """Retourne le motif sous-jacent d'un motif « COVID 19 ... », sinon None."""
    trouve = _PREFIXE_COVID.match(texte)
    return trouve.group("reste").strip() if trouve else None


def _sans_qualificatif(texte):
    """Retire un qualificatif final de contexte ; retourne le texte inchangé s'il n'y en a pas."""
    return _QUALIFICATIF.sub("", texte).strip()


def _correspondance(texte, mapping, index, index_pluriel):
    """Clé exacte, puis normalisée, puis insensible au pluriel. None si aucune correspondance."""
    if texte in mapping:
        return mapping[texte]
    normale = _normaliser_motif(texte)
    if normale in index:
        return index[normale]
    return index_pluriel.get(_normaliser_pluriel(texte))


def _correspondance_contenu(texte, mapping):
    """Clé unique dont le libellé contient le texte (ou l'inverse), après normalisation.
    Sert aux concepts partiels : « Epuisement professionnel » -> « Epuisement professionnel / Surcharge de travail »,
    « Traumatisme » -> « Traumatisme / Deuil », « Deuil » -> « Traumatisme / Deuil »."""
    normale = _normaliser_motif(texte)
    if not normale:
        return None
    trouvees = {}
    for cle, valeur in mapping.items():
        if not cle:
            continue
        normale_cle = _normaliser_motif(cle)
        if not normale_cle or normale_cle == normale:
            continue
        if normale in normale_cle or normale_cle in normale:
            trouvees[cle] = valeur
    if len(trouvees) == 1:
        return next(iter(trouvees.values()))
    return None


def _categorie_covid(mapping):
    """Catégorie dédiée aux motifs COVID sans équivalent non-COVID (la clé COVID du dictionnaire)."""
    for cle, valeur in mapping.items():
        if cle and _normaliser_motif(cle).startswith("covid 19"):
            return valeur
    return None


def _decision_valide(valeur, decision, categories, critere):
    """Une entrée de mémoire est valide si elle vient du dictionnaire ou du critère courant."""
    if not isinstance(decision, dict):
        return False
    categorie = decision.get("categorie")
    if not isinstance(categorie, str) or not categorie:
        return False
    if decision.get("source") == "dictionnaire":
        return True
    if decision.get("critere") != critere:
        return False
    if decision.get("source") == "nouveau":
        return categorie == valeur
    return categorie in categories


def _lire_memoire(fichier, categories, critere):
    """Mémoire des valeurs déjà jugées : {valeur: {categorie, cle, raison, date}}."""
    try:
        with open(fichier, encoding="utf-8") as f:
            brut = json.load(f)
    except Exception:
        return {}
    return {valeur: decision for valeur, decision in brut.items()
            if _decision_valide(valeur, decision, categories, critere)}


def _sauver_memoire(fichier, memoire):
    """Écriture atomique de la mémoire (relue au prochain run)."""
    tmp = fichier + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(memoire, f, ensure_ascii=False, indent=1, sort_keys=True)
    os.replace(tmp, fichier)


def _memoire_avec_dictionnaire(memoire, mapping):
    """Ajoute d'emblée toutes les correspondances du dictionnaire à la mémoire.
    Le dictionnaire est la référence : une entrée « dictionnaire » est toujours rafraîchie s'il change.
    Les décisions déjà prises par Albert ne sont jamais écrasées."""
    date = time.strftime("%Y-%m-%d %H:%M")
    for cle, categorie in mapping.items():
        if not cle:
            continue
        existant = memoire.get(cle)
        if existant and existant.get("source") != "dictionnaire":
            continue
        memoire[cle] = {"categorie": categorie, "cle": cle,
                        "raison": "dictionnaire",
                        "source": "dictionnaire", "critere": "dictionnaire",
                        "date": date}
    return memoire


PROMPT_MOTIFS = """Voici le dictionnaire officiel des motifs. Chaque ligne donne une clé reconnue et sa catégorie :
{liste}

Règles de cohérence, à appliquer strictement :
1. Si le motif évoque quasiment la même chose qu'UNE clé (même concept, même situation, même si la formulation, le vocabulaire ou le niveau de précision diffèrent), réponds cette clé. Une simple ressemblance de mots ne suffit pas, mais une différence de formulation ne doit pas empêcher l'association.
2. Un préfixe de contexte « COVID 19 » ne change pas le concept : juge d'abord le motif sans ce préfixe (ex. « COVID 19 Epuisement professionnel » -> « Epuisement professionnel / Surcharge de travail »).
3. Un qualificatif comme « professionnel », « personnel », « dans le cadre des études » ou « lié au travail » ne change pas le concept de base (ex. « Traumatisme professionnel » -> « Traumatisme / Deuil »).
4. Un motif « COVID 19 ... » qui n'a aucun équivalent non-COVID et qui est spécifiquement lié au COVID se rattache à la clé COVID du dictionnaire (catégorie COVID-19).
5. Si le motif n'a vraiment rien à voir avec aucune clé, réponds AUCUNE : il sera classé dans « Autres ». N'invente pas de nouvelle clé.

Réponds une ligne par motif, dans l'ordre et sans rien d'autre. Recopie la clé exactement telle qu'elle apparaît dans le dictionnaire :
numéro | CLÉ DU DICTIONNAIRE ou AUCUNE | raison en 12 mots maximum

Motifs :
{lot}"""

PROMPT_METIERS = """Voici le dictionnaire officiel des métiers / branches professionnelles. Chaque ligne donne une clé reconnue et sa catégorie :
{liste}

Pour chaque métier / branche ci-dessous :
- s'il évoque quasiment la même chose qu'UNE clé du dictionnaire (même concept ou même situation, même si la formulation, le vocabulaire ou le niveau de précision diffèrent), réponds la clé correspondante. Une simple ressemblance de mots ne suffit pas, mais une différence de formulation ou une précision proche ne doit pas empêcher l'association ;
- sinon, réponds NOUVELLE : le métier / la branche deviendra sa propre catégorie.

Réponds une ligne par métier / branche, dans l'ordre et sans rien d'autre. Recopie la clé exactement telle qu'elle apparaît dans le dictionnaire :
numéro | CLÉ DU DICTIONNAIRE ou NOUVELLE | raison en 12 mots maximum

Métiers / branches :
{lot}"""


def _juger_valeurs(valeurs, mapping, prompt, autres, creer_nouvelle=True, tentatives=2):
    """Un appel reasoning high pour un lot de valeurs -> {valeur: (catégorie, clé, raison, source)}."""
    liste = "\n".join(f"- {cle} -> {valeur}" for cle, valeur in mapping.items() if cle)
    lot = "\n".join(f"{i} | {valeur}" for i, valeur in enumerate(valeurs, 1))
    reponse = appeler(prompt.format(liste=liste, lot=lot), effort=EFFORT, tentatives=tentatives)
    index = _index_normalise(mapping)
    index_pluriel = _index_pluriel(mapping)

    resultat, vus = {}, set()
    for ligne in reponse.splitlines():
        parts = [x.strip() for x in ligne.split("|", 2)]
        if len(parts) < 2 or not parts[0].isdigit():
            continue
        i = int(parts[0])
        if not (1 <= i <= len(valeurs)) or i in vus:
            continue
        choix = parts[1].strip()
        raison = parts[2] if len(parts) > 2 else ""
        if not choix:
            continue
        if choix.upper() in ("AUCUNE", "NOUVELLE"):
            if creer_nouvelle:
                resultat[valeurs[i - 1]] = (valeurs[i - 1], valeurs[i - 1], raison, "nouveau")
            else:
                resultat[valeurs[i - 1]] = (autres, "AUCUNE", raison, "aucun")
            vus.add(i)
        else:
            categorie = _correspondance(choix, mapping, index, index_pluriel)
            if categorie is not None:
                resultat[valeurs[i - 1]] = (categorie, choix, raison, "jugé (high)")
                vus.add(i)
    return resultat


def categorie_directe(valeur, mapping, index, index_pluriel, autres):
    """Catégorie sans appel : dictionnaire, normalisation, puis règles de cohérence.
    Retourne None si la valeur doit être jugée par Albert."""
    if valeur is None or pd.isna(valeur):
        return autres
    texte = str(valeur).strip()
    if not texte:
        return autres

    # 1. Clé exacte, normalisée (accents, casse, apostrophes) ou insensible au pluriel simple.
    categorie = _correspondance(texte, mapping, index, index_pluriel)
    if categorie is not None:
        return categorie

    # 2. « COVID 19 ... » : le préfixe est un contexte, on juge le concept sous-jacent.
    #    S'il n'a aucun équivalent, le motif reste spécifiquement COVID -> catégorie COVID.
    reste = _sans_prefixe_covid(texte)
    if reste is not None:
        categorie = _correspondance(reste, mapping, index, index_pluriel)
        if categorie is None:
            categorie = _correspondance_contenu(reste, mapping)
        if categorie is not None:
            return categorie
        return _categorie_covid(mapping)

    # 3. Qualificatif final de contexte : il ne change pas le concept de base.
    sans = _sans_qualificatif(texte)
    if sans and sans != texte:
        categorie = _correspondance(sans, mapping, index, index_pluriel)
        if categorie is None:
            categorie = _correspondance_contenu(sans, mapping)
        if categorie is not None:
            return categorie

    return None


def categoriser_valeurs(serie, mapping, fichier, prompt, autres, critere, taille_lot, workers, libelle,
                        creer_nouvelle=True):
    """Série de valeurs -> série de catégories.
    Ordre : dictionnaire, normalisation, règles de cohérence, mémoire des valeurs jugées, puis Albert reasoning high.
    Chaque décision est enregistrée dans `fichier` après chaque lot, pour être relue au run suivant.
    Si `creer_nouvelle` est faux, une valeur sans équivalent est classée dans `autres` au lieu de créer une clé."""
    categories_connues = set(mapping.values())
    index = _index_normalise(mapping)
    index_pluriel = _index_pluriel(mapping)
    memoire = _lire_memoire(fichier, categories_connues, critere)
    if not creer_nouvelle:
        # Les motifs ne créent pas de nouvelle clé : les anciennes nouvelles clés sont rejugées.
        memoire = {valeur: decision for valeur, decision in memoire.items()
                   if decision.get("source") != "nouveau"}
    memoire = _memoire_avec_dictionnaire(memoire, mapping)

    categories, a_juger = {}, []
    directs = memoires = 0
    for valeur in serie.dropna().unique():
        categorie = categorie_directe(valeur, mapping, index, index_pluriel, autres)
        if categorie is not None:
            categories[valeur] = categorie
            directs += 1
            if valeur not in mapping:
                # Résolution déterministe (normalisation, préfixe COVID, qualificatif) : on la mémorise.
                memoire[valeur] = {"categorie": categorie, "cle": valeur,
                                   "raison": "règle déterministe (normalisation / COVID / qualificatif)",
                                   "source": "règle", "critere": critere,
                                   "date": time.strftime("%Y-%m-%d %H:%M")}
        elif valeur in memoire:
            categories[valeur] = memoire[valeur]["categorie"]
            memoires += 1
        else:
            a_juger.append(valeur)

    _sauver_memoire(fichier, memoire)
    print(f"Correspondances {libelle} enregistrées : {len(memoire)} "
          f"(dictionnaire + décisions déjà jugées) -> {fichier}", flush=True)
    print(f"{libelle.capitalize()} : {len(categories) + len(a_juger)} uniques, "
          f"{directs} par le dictionnaire/normalisation/règles, {memoires} en mémoire, "
          f"{len(a_juger)} à juger en reasoning {EFFORT}", flush=True)

    # Le dictionnaire est étendu avec les nouvelles clés déjà créées lors des runs précédents.
    cles = dict(mapping)
    for valeur, decision in memoire.items():
        if decision.get("source") == "nouveau":
            cles[valeur] = decision["categorie"]

    if a_juger:
        total = len(a_juger)
        lots = [a_juger[debut:debut + taille_lot] for debut in range(0, total, taille_lot)]
        nb_lots = len(lots)
        faits, debut_temps = 0, time.time()

        def traiter(lot):
            try:
                return lot, _juger_valeurs(lot, cles, prompt, autres, creer_nouvelle)
            except Indisponible as e:
                print(f"  lot indisponible ({e}) : reprise valeur par valeur", flush=True)
                resultat = {}
                for valeur in lot:
                    try:
                        resultat.update(_juger_valeurs([valeur], cles, prompt, autres, creer_nouvelle,
                                                       tentatives=1))
                    except Indisponible:
                        print(f"    échec : {valeur!r} laissé en '{autres}' (sera rejugé)", flush=True)
                return lot, resultat

        with ThreadPoolExecutor(max_workers=workers) as executeur:
            futurs = [executeur.submit(traiter, lot) for lot in lots]
            for numero, futur in enumerate(as_completed(futurs), 1):
                lot, resultat = futur.result()
                for valeur in lot:
                    if valeur in resultat:
                        categorie, cle, raison, source = resultat[valeur]
                        categories[valeur] = categorie
                        memoire[valeur] = {"categorie": categorie, "cle": cle, "raison": raison,
                                           "source": source, "critere": critere,
                                           "date": time.strftime("%Y-%m-%d %H:%M")}
                    else:
                        # Échec ou réponse inexploitable : non mémorisé, la valeur sera rejugée au prochain run.
                        categories[valeur] = autres
                _sauver_memoire(fichier, memoire)
                faits += len(lot)
                print(f"  {numero}/{nb_lots} lots terminés : {faits}/{total} valeurs traitées "
                      f"({time.time() - debut_temps:.0f}s)", flush=True)

        nouveaux = [valeur for valeur in a_juger if memoire.get(valeur, {}).get("source") == "nouveau"]
        if nouveaux:
            print(f"  {len(nouveaux)} nouvelle(s) catégorie(s) créée(s) : {nouveaux[:10]}", flush=True)

    return serie.apply(lambda valeur: categories.get(valeur, autres) if not pd.isna(valeur) else autres)


def categoriser_motifs(serie):
    return categoriser_valeurs(serie, mapping_motifs, FICHIER_MOTIFS, PROMPT_MOTIFS,
                               AUTRES, CRITERE, TAILLE_LOT_MOTIFS, WORKERS_MOTIFS, "motifs",
                               creer_nouvelle=False)


def categoriser_metiers(serie):
    return categoriser_valeurs(serie, mapping_metiers, FICHIER_METIERS, PROMPT_METIERS,
                               AUTRES_METIERS, CRITERE_METIERS, TAILLE_LOT_METIERS, WORKERS_METIERS, "métiers",
                               creer_nouvelle=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Post-traitement du fichier final (colonnes d'analyse + catégorie de motif)")
    parser.add_argument("fichier_excel", help="Fichier produit par le script 3 (firstransform_transforme.xlsx)")
    args = parser.parse_args()

    # Lecture de l'entrée (fichier du script 3) : Date, Heure et Durée sont converties en objets datetime.
    dataset_test = pd.read_excel(
        args.fichier_excel,
        converters={'Date': lambda x: pd.to_datetime(x, format='%d/%m/%Y', errors='coerce'),
                    'Heure': lambda x: datetime.datetime.strptime(x, '%H:%M').time() if pd.notna(x) else None,
                    'Durée': lambda x: datetime.datetime.strptime(x, '%H:%M:%S').time() if pd.notna(x) else None}
    )
    dataset_test["Date"] = pd.to_datetime(dataset_test["Date"], errors="coerce")

    # Colonnes dérivées de Date / Heure.
    dataset_test["Années"] = dataset_test.apply(
        lambda row: row["Date"].year if(isinstance(row["Date"],datetime.date) or isinstance(row["Date"],datetime.datetime)) else np.nan,
                    axis = 1)


    dataset_test["Jour / Nuit"] = dataset_test.apply(lambda row: (
            "Nuit" if (row["Heure"] < datetime.time(8,0,0) or row["Heure"] >= datetime.time(22,0,0)) 
            else ("Journée" if (row["Heure"] < datetime.time(18,0,0)) else "Soirée")
            )
            if(isinstance(row["Heure"], datetime.time)) 
            else np.nan,
            axis=1
                    )

    dataset_test["Date_1"] = dataset_test.apply(
        lambda row: row["Date"].date()
        if(isinstance(row["Date"], datetime.date) or isinstance(row["Date"], datetime.datetime)) 
        else np.nan,
        axis = 1
    )

    dataset_test["Mois"] = dataset_test.apply(
        lambda row: months[row["Date"].month]
        if(isinstance(row["Date"], datetime.date) or isinstance(row["Date"], datetime.datetime)) 
        else np.nan,
        axis = 1
    )

    # Colonnes dérivées de Durée (en minutes, en secondes, puis par tranche).
    dataset_test["Durée en minute"] = dataset_test["Durée"].apply(
        lambda x: (
            x.total_seconds() // 60
            if isinstance(x, datetime.timedelta)
            else (x.hour * 60 + x.minute if isinstance(x, datetime.time) else np.nan)
        )
    )

    dataset_test["Durée en seconde"] = dataset_test["Durée"].apply(
        lambda x: (
            x.total_seconds() if isinstance(x, datetime.timedelta)
            else (x.hour * 3600 + x.minute * 60 + x.second) if isinstance(x, datetime.time)
            else np.nan
        )
    )


    dataset_test["Durée par tranche"] = dataset_test["Durée"].apply(
                                                lambda x: (
                                                    "Tranche 1 (1 à 15 min)" if ((x.total_seconds() if isinstance(x, datetime.timedelta) else (x.hour*3600 + x.minute*60 + x.second)) / 60) < 15
                                                    else "Tranche 2 (15 min à 1h)" if ((x.total_seconds() if isinstance(x, datetime.timedelta) else (x.hour*3600 + x.minute*60 + x.second)) / 60) < 60
                                                    else "Tranche 3 (1h à 2h)" if ((x.total_seconds() if isinstance(x, datetime.timedelta) else (x.hour*3600 + x.minute*60 + x.second)) / 60) < 120
                                                    else "Tranche 4 (2h à 2h41)"
                                                )
                                                if isinstance(x, (datetime.time, datetime.timedelta))
                                                else np.nan
                                )


    # Catégorie de motif : dictionnaire, normalisation, puis Albert reasoning high si le motif reste inconnu.
    dataset_test["CATEGORIE_MOTIF"] = categoriser_motifs(dataset_test["Motif"])

    dataset_test["Tranche d'âge "] = dataset_test["Âge"].apply(
        lambda x:
            "<=34" if isinstance(x, int) and x < 35 else
            "35-39" if isinstance(x, int) and x < 40 else
            "40-44" if isinstance(x, int) and x < 45 else
            "45-49" if isinstance(x, int) and x < 50 else
            "50-54" if isinstance(x, int) and x < 55 else
            "55-59" if isinstance(x, int) and x < 60 else
            "60-64" if isinstance(x, int) and x < 65 else
            ">=65" if isinstance(x, int) >= 65 else np.nan
    )


    dataset_test["TOUTES_BRANCHES_PRO (details)"] = dataset_test.apply(lambda row : row["BRANCHE PRO"] if(row["BRANCHE PRO"] not in  ["NC", "NON PRIS EN CHARGE"]) else (
        "AUTRES PROFESSIONNELS DE LA SANTE"
        if row["PROFIL APPELANT"] in ("PROFESSIONNEL DE SANTE", "ETUDIANT EN SANTE")
        else row["PROFIL APPELANT"]
    ), axis=1)


    dataset_test["PROFIL (professionnel de santé = toutes les branches liées à la santé)"] = dataset_test["PROFIL APPELANT"].apply(
        lambda profil : "PROFESSIONNEL DE SANTE" if(profil == "ETUDIANT EN SANTE") else profil)

    # Catégorie de métier : même logique que les motifs (dictionnaire, normalisation, mémoire, Albert si besoin).
    dataset_test["CATEGORIE_METIER.1"] = categoriser_metiers(dataset_test["TOUTES_BRANCHES_PRO (details)"])
    dataset_test["CATEGORIE_METIER"] = np.nan


    dataset_test["Gravité"] = dataset_test[
        "Gravité de l'appel (0 à 5)"
    ].apply(
        lambda gravite: int(0)
        if str(gravite) in ["0", "1", "2"]
        else int(1)
        if str(gravite) in ["3", "4", "4'", "5",'4"']
        else np.nan
    )

    dataset_test["ID"] = dataset_test.apply(lambda row : f"{row['Date']}, {row['Fin']}, {row['Durée']}",
                    axis=1)
    dataset_test["CATEGORIE_MOTIF.1"] = dataset_test["CATEGORIE_MOTIF"]
    dataset_test = dataset_test.rename(columns={"Statut Code": "L ou S"})
    dataset_test[dataset_test == "NAN"] = "NC"
    dataset_test[dataset_test["L ou S"]==""] = "NC"
    dataset_test.columns = [
            "dimanche",
            "heure",
            "date",
            "fin",
            "duree",
            "motif",
            "avis",
            "code_anact",
            "age",
            "metier",
            "aphp",
            "branche_pro",
            "profil_appelant",
            "l_ou_s",
            "departement",
            "region",
            "gravite_appel",
            "sexe",
            "orientation_conseillee",
            "nom_specialiste_conseille_1",
            "addiction_produit",
            "annees",
            "jour_nuit",
            "date_1",
            "mois",
            "duree_minute",
            "duree_seconde",
            "duree_par_tranche",
            "categorie_motif",
            "tranche_age",
            "toutes_branches_pro_details",
            "profil_professionnel_sante",
            "categorie_metier_1",
            "categorie_metier",
            "gravite",
            "id",
            "categorie_motif_1"
        ]

    dataset_test.to_csv("final_data.csv", index=False)