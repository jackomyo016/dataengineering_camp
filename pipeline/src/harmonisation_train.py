"""
Module pour harmoniser certaines colonnes (Métier, Motif, Orientation Conseillée, Sexe) + Branche

- Le profil n'est modifié qu'à l'étape 5 (AP-HP), puis à l'étape 7, APRÈS le calcul de la branche (d'après métier, branche, statut).
- La branche est déterminée d'après (MÉTIER, PROFIL, STATUT) ; résultats mémorisés dans corresp_metierxprofilxstatut.json.
  Santé quasi certaine mais domaine inconnu : BRANCHE_SANTE_INCONNUE.
"""

import os, re, json, time, hashlib, threading
import requests
import pandas as pd
from dotenv import load_dotenv
import argparse
from concurrent.futures import ThreadPoolExecutor
import unicodedata
import sys


load_dotenv()

BRANCHES = ['AUTRES PROFESSIONNELS DE LA SANTE',
 'MEDECIN',
 'INFIRMIER',
 'ADMINISTRATIF / CADRE SANTE',
 'NON PRIS EN CHARGE',
 'AGENT DE SERVICE ASH',
 'KINE',
 'SERVICE MEDICO SOCIAL',
 'AIDE SOIGNANT',
 'ORTHOPHONISTE',
 'PHARMACIEN',
 'PSYCHOLOGUE',
 'NC',
 'SAGE FEMME',
 'VETERINAIRE',
 'DENTISTE',
 'AUTRES PROFESSIONNEL DE LA SANTE',
 'JOURNALISTE']


# La clé ne doit JAMAIS être écrite en dur dans le code : elle se lit dans le fichier .env (ALBERT_KEY=...)
API_KEY = os.environ.get("ALBERT_KEY_KARIM", "")

URL = "https://albert.api.etalab.gouv.fr/v1/chat/completions"
MODELE = "openai/gpt-oss-120b"
HEADERS = {"accept": "application/json", "Authorization": f"Bearer {API_KEY}"}


COLONNES = ["Motif", "Sexe", "Orientation conseillée", "Métier"]
CHUNK = 100                       # valeurs par requête
CACHE = "cache_albert.json"       # réponses déjà obtenues : relancer ne refait aucun appel
appels = 0
avec_reasoning = [True]           # passe à False si Albert refuse le paramètre reasoning_effort
verrou_cache = threading.Lock()


REGLES = """PRINCIPE : deux valeurs sont regroupées uniquement si elles désignent EXACTEMENT la même chose, avec la même
précision, et ne diffèrent que par la façon de l'écrire. Toute précision qui qualifie la valeur
(spécialité, contexte, service, public, lieu, niveau, statut, fonction, cause) est une spécialisation
et doit être CONSERVÉE dans la valeur finale.

Sont regroupées (même chose, même précision) :
- fautes d'orthographe ou de frappe
- genre et nombre
- abréviations et sigles du MÊME intitulé
- mots de liaison seuls (de, du, des, et, en)
- ordre des mots différent

NE SONT PAS regroupées (la précision diffère, donc garde les valeurs séparées).
Si tu hésites entre deux valeurs, NE LES REGROUPE PAS.

Valeur finale : la valeur corrigée, avec TOUTES ses précisions, au singulier et au masculin,
en MAJUSCULES sans accents ni ponctuation. Valeurs sans information (NAN, NC, N, 0, NON, AU...) : NON RENSEIGNE."""

EXEMPLES = {
    "Métier": """Exemples de valeurs regroupées : INFRIMIER, INFIRMIERE -> INFIRMIER ; MEDCIN -> MEDECIN ;
AIDE SOIGANT, AIDE SOIGNANTE -> AIDE SOIGNANT ; KINE, KINESITHERAPEUTE -> KINESITHERAPEUTE ;
CADRE SANTE, CADRE DE SANTE -> CADRE DE SANTE.
Exemples de valeurs NON regroupées : INFIRMIER / INFIRMIER ANESTHESISTE / INFIRMIER PSYCHIATRIQUE / INFIRMIER COORDINATEUR ;
AIDE SOIGNANT / AIDE SOIGNANT A DOMICILE / AIDE SOIGNANT EN EHPAD ;
MEDECIN / MEDECIN GENERALISTE / MEDECIN COORDINATEUR / MEDECIN DU TRAVAIL ;
DIRECTEUR / DIRECTEUR ADJOINT ; ETUDIANT EN MEDECINE / MEDECIN ; DIETETICIEN / NUTRITIONNISTE.""",
}

PROMPT_ASSOC = """Colonne « {nom} ». Voici les VALEURS EXISTANTES de cette colonne :
{valeurs}

Chaîne à rattacher : {chaine}

Cherche si l'une des valeurs existantes désigne EXACTEMENT la même chose que cette chaîne, avec la même précision,
aux fautes d'orthographe, genre, nombre, sigle ou mots de liaison près.

{regles}
{exemples}

Réponds par UNE seule ligne :
- la valeur existante, recopiée À L'IDENTIQUE, si elle convient
- AUCUNE si aucune valeur existante ne convient (ou si tu hésites)
Aucun autre texte."""

PRECISIONS = """
DEFINITIONS OPERATIONNELLES DES BRANCHES PROFESSIONNELLES

Ces définitions précisent le périmètre de chaque branche.
Elles doivent être appliquées à tous les métiers, y compris ceux
qui ne sont pas explicitement connus ou rencontrés auparavant.

1. MEDECIN
Regroupe les professions médicales dont la fonction consiste
principalement à exercer la médecine : évaluation clinique,
diagnostic, prescription et traitement.
Une spécialisation médicale reste dans cette branche.

2. AIDE SOIGNANT
Regroupe la profession d'aide-soignant et les fonctions qui
correspondent réellement au périmètre professionnel retenu
pour cette catégorie.
Cette branche ne constitue pas une catégorie générale pour
toute activité d'aide, d'assistance ou d'accompagnement.

3. SERVICE MEDICO SOCIAL
Regroupe les fonctions dont la mission principale relève
de l'accompagnement social, éducatif, de l'autonomie,
de l'inclusion ou du soutien à la vie quotidienne.
Le rattachement dépend de la nature de la mission et non
du lieu d'exercice ou du public accompagné.

4. AUTRES PROFESSIONNEL DE LA SANTE
Regroupe les professions relevant réellement du domaine
sanitaire, paramédical ou des activités professionnelles
de santé, lorsqu'aucune autre branche spécifique ne convient.
Cette catégorie ne doit pas accueillir automatiquement
toutes les personnes travaillant dans un établissement de santé.


5. INFIRMIER
Regroupe les professions infirmières et leurs spécialisations
lorsqu'elles correspondent à une qualification infirmière.

6. KINE
Regroupe les professions de kinésithérapie.

7. PHARMACIEN
Regroupe les professions correspondant à la qualification
et à l'exercice du métier de pharmacien.
Les autres métiers intervenant dans le domaine pharmaceutique
ne sont pas automatiquement rattachés à cette branche.

8. PSYCHOLOGUE
Regroupe les professions correspondant à la qualification
et à l'exercice du métier de psychologue.
Une activité portant sur la psychologie ou l'accompagnement
psychologique ne suffit pas à établir cette qualification.

9. DENTISTE
Regroupe les professions correspondant à l'exercice
de la chirurgie dentaire.
Les fonctions d'assistance ou de soutien dentaire ne sont
pas automatiquement rattachées à cette branche.

10. ORTHOPHONISTE
Regroupe les professions d'orthophonie.

11. SAGE FEMME
Regroupe les professions de sage-femme.

12. VETERINAIRE
Regroupe les professions vétérinaires.

13. ADMINISTRATIF / CADRE SANTE
Regroupe les fonctions dont la mission principale relève
de l'administration, de la gestion, de l'organisation,
de la direction ou de l'encadrement dans le domaine sanitaire.
Une fonction de coordination ou de responsabilité ne suffit
pas à elle seule : la nature réelle de la fonction doit être établie.

14. AGENT DE SERVICE ASH
Regroupe les fonctions de service hospitalier, d'entretien,
d'hygiène et de logistique hôtelière.
Le simple fait de travailler dans un établissement de santé
ne justifie pas un classement dans cette branche.

15. NON PRIS EN CHARGE
Regroupe les professions et situations qui ne relèvent pas
du périmètre sanitaire ou médico-social défini.
Une profession inconnue ou insuffisamment détaillée ne doit
pas être considérée automatiquement comme hors santé.
Les métiers qui semblent n'avoir VRAIMENT aucun lien avec le domaine de la santé doivent être dans cette catégorie.
Si c'est pas de la santé, ça va dans cette catégorie et pas une autre

REGLES GENERALES DE DELIMITATION

- Une branche représente une famille de classement et non
  nécessairement une profession unique.
- Deux professions peuvent être complémentaires sans appartenir
  à la même branche.
- La proximité des activités ne prouve pas une équivalence.
- Le lieu de travail ne détermine pas à lui seul la branche.
- Le public accompagné ne détermine pas à lui seul la branche.
- Le secteur d'activité de l'établissement ne détermine pas
  à lui seul la branche.
- La fonction principale et la qualification explicitement
  indiquées sont prioritaires.
- Une branche spécifique doit être privilégiée uniquement
  lorsque son périmètre professionnel correspond réellement.
- AUTRES PROFESSIONNEL DE LA SANTE et SERVICE MEDICO SOCIAL
  ne sont pas des catégories interchangeables.
- En cas de doute, ne déduis jamais une qualification absente
  de l'intitulé.
- Ne force pas une affectation simplement pour obtenir
  une classification plus précise.

REGLES COMPLEMENTAIRES

- Les métiers du soin, de la petite enfance et de l'accompagnement font partie de la santé
  (auxiliaire de puériculture, puéricultrice, auxiliaire de vie, AMP, AES, ambulancier, brancardier,
  manipulateur radio, préparateur en pharmacie, technicien de laboratoire, diététicien, ergothérapeute,
  psychomotricien, éducateur spécialisé, assistant social...). Ils ne vont jamais dans NON PRIS EN CHARGE.
- Auxiliaire de puériculture et puéricultrice : AUTRES PROFESSIONNELS DE LA SANTE.
- SANS EMPLOI, DEMANDEUR D'EMPLOI, SANS PROFESSION, RETRAITE (sans métier de santé précisé) et GRAND PUBLIC :
  NON PRIS EN CHARGE.
- Un étudiant ou élève dans une filière de santé : branche du métier visé (étudiant infirmier : INFIRMIER).
  Un étudiant hors santé : NON PRIS EN CHARGE.
- Un professionnel de santé retraité garde la branche de son métier.

- Une fonction d'assistance, d'auxiliaire ou d'aide (assistant, auxiliaire, aide) n'est jamais rattachée à la branche du métier assisté :
  assistant dentaire, assistant vétérinaire, auxiliaire vétérinaire, assistant radiologue, assistant du médecin vont dans
  AUTRES PROFESSIONNELS DE LA SANTE, pas dans DENTISTE, VETERINAIRE ou MEDECIN.
- VETERINAIRE regroupe uniquement les vétérinaires. Un soigneur ou soignant animalier n'est pas un vétérinaire :
  AUTRES PROFESSIONNELS DE LA SANTE.
- AMP, AES, aide médico-psychologique et accompagnant éducatif et social : SERVICE MEDICO SOCIAL.
- Veilleur de nuit, surveillant de nuit et auxiliaire de nuit : une seule branche pour ces trois métiers (la même pour les trois).
"""

# Définitions alignées sur les noms de branches utilisés
PRECISIONS = PRECISIONS.replace("AUTRES PROFESSIONNEL DE LA SANTE", "AUTRES PROFESSIONNELS DE LA SANTE")
if "JOURNALISTE" not in PRECISIONS:
    PRECISIONS += """
16. JOURNALISTE
Regroupe les professions du journalisme et des médias (journaliste, reporter, journaliste reporter d'images,
rédacteur, chroniqueur).
"""

NC = "NC"
EFFORT_B = "high"
EXCLURE = {"NC"}                                   # valeurs qui ne sont pas de vraies branches : jamais proposées
SEP = "||"
PROFIL_NPEC = "NON PRIS EN CHARGE"
COL_PROFIL = "Profil de l'appelant"
verrou_corresp = threading.Lock()


cache = json.load(open(CACHE, encoding="utf-8")) if os.path.exists(CACHE) else {}

class Indisponible(Exception):
    pass


### 1.Harmonisation colonnes


def appeler(prompt, tentatives=5, effort="medium"):
    global appels
    cle = hashlib.sha1((MODELE + prompt).encode("utf-8")).hexdigest()
    if cle in cache:
        return cache[cle]
    if not API_KEY:
        raise SystemExit("ALBERT_KEY absente : ajoute ALBERT_KEY=... dans le fichier .env")

    for t in range(tentatives):
        payload = {
            "model": MODELE,
            "messages": [{"role": "user", "content": prompt}],
            "temperature": 0,
            "max_completion_tokens": 16000,
            "stream": False,
        }
        if avec_reasoning[0]:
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
                with verrou_cache:                   # appels depuis plusieurs threads : écriture du cache protégée
                    appels += 1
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
            avec_reasoning[0] = False                # Albert refuse ce paramètre : on le retire
            continue
        if r.status_code in (401, 403):
            raise SystemExit("Clé ALBERT_KEY invalide ou droits insuffisants.")
        if r.status_code == 404:
            raise SystemExit(f"Modèle introuvable : {MODELE}. Voir la liste via GET /v1/models.")
        if r.status_code == 429:
            time.sleep(float(r.headers.get("Retry-After", 10 * (t + 1))))
        else:
            time.sleep(5 * 2 ** t)                   # 500, 502, 503... : attente progressive

    raise Indisponible("Albert indisponible après plusieurs tentatives")

def associer(col, chaine):
    """Retourne la valeur de la colonne à laquelle la chaîne est rattachée.
    Référence : correspondance_colonnes.xlsx (feuille = colonne ; label -> nouvelle_valeur).
    - chaîne déjà présente dans la colonne « label » du fichier : sa nouvelle_valeur est renvoyée, ni appel, ni écriture
    - sinon : valeur trouvée localement (casse/accents), ou candidats proches puis Albert, ou nouvelle valeur
        et la ligne label = chaîne, nouvelle_valeur = résultat est ajoutée au fichier
    - Albert indisponible : renvoie None, rien n'est enregistré
    Le fichier est relu à l'appel si sa date de modification a changé. Écriture : associer.flush_tous ajouts
    (défaut 1 = immédiate), à la fin du programme (atexit), ou à la demande avec associer.sauver().
    Cadence Albert : associer.max_par_minute requêtes/minute (défaut 30)."""
    import difflib, unicodedata, atexit
    from collections import deque

    chaine = str(chaine).strip()
    if not chaine:
        return None

    fichier = "correspondance_colonnes.xlsx"
    feuille = col[:31]
    COLS = ["label", "nouvelle_valeur", "nb_lignes"]

    def norm(s):
        s = unicodedata.normalize("NFD", str(s).upper())
        s = "".join(c for c in s if unicodedata.category(c) != "Mn")
        return re.sub(r"[^A-Z0-9 ]", " ", s).split()

    def mtime():
        return os.path.getmtime(fichier) if os.path.exists(fichier) else None

    etat = associer.__dict__.setdefault("etat", {})

    # --- écriture dans le fichier (définie une seule fois) ---
    if not hasattr(associer, "sauver"):
        def sauver():
            en_attente = {c: e for c, e in etat.items() if e["nouveaux"]}
            if not en_attente:
                print("  sauver : rien à écrire")
                return
            # relecture du fichier au moment de l'écriture : on n'écrit que les labels absents de la colonne « label »
            feuilles = (pd.read_excel(fichier, sheet_name=None, dtype=str, keep_default_na=False)
                        if os.path.exists(fichier) else {})
            maj = {}
            for c, e in en_attente.items():
                base = feuilles.get(c[:31], pd.DataFrame(columns=COLS))
                for k in COLS:
                    if k not in base:
                        base[k] = ""
                presents = set(base["label"].astype(str).str.strip())
                a_ecrire = [n for n in e["nouveaux"] if n["label"] not in presents]
                if a_ecrire:
                    base = pd.concat([base, pd.DataFrame(a_ecrire)], ignore_index=True)
                    base = base.sort_values(["nouvelle_valeur", "label"]).reset_index(drop=True)
                    feuilles[c[:31]] = base
                maj[c] = (base, len(a_ecrire))
            n = sum(k for _, k in maj.values())
            if n:
                tmp = fichier.replace(".xlsx", "_tmp.xlsx")
                try:
                    with pd.ExcelWriter(tmp) as xl:
                        for nom, d in feuilles.items():
                            d.to_excel(xl, sheet_name=nom, index=False)
                    os.replace(tmp, fichier)
                except Exception as ex:
                    print(f"  ÉCRITURE ÉCHOUÉE ({ex.__class__.__name__}) : {ex}. "
                          f"Fichier ouvert dans Excel ? Les ajouts restent en mémoire, relancez associer.sauver().")
                    return
            for c, (d, _) in maj.items():
                etat[c]["df"], etat[c]["nouveaux"] = d, []
            for e in etat.values():
                e["mtime"] = mtime()                  # le fichier vient d'être écrit par nous : pas de relecture inutile
            print(f"  sauver : {n} ligne(s) écrite(s) dans {fichier}" if n
                  else "  sauver : rien à écrire (labels déjà présents dans le fichier)")

        associer.sauver = sauver
        associer.appels_ts = deque()
        atexit.register(sauver)

    # --- (re)chargement de la feuille de la colonne : au premier appel, ou si le fichier a changé ---
    def charger():
        d = pd.DataFrame(columns=COLS)
        if os.path.exists(fichier):
            try:
                d = pd.read_excel(fichier, sheet_name=feuille, dtype=str, keep_default_na=False)
            except ValueError:                       # feuille absente
                pass
        for k in COLS:
            if k not in d:
                d[k] = ""
        d["label"] = d["label"].astype(str).str.strip()
        d["nouvelle_valeur"] = d["nouvelle_valeur"].astype(str).str.strip()
        d = d[(d["label"] != "") & (d["nouvelle_valeur"] != "")].reset_index(drop=True)

        en_attente = etat[col]["nouveaux"] if col in etat else []       # ajouts pas encore écrits : conservés
        labels = dict(zip(d["label"], d["nouvelle_valeur"]))
        valeurs = {v: norm(v) for v in set(d["nouvelle_valeur"])}
        for n in en_attente:
            labels.setdefault(n["label"], n["nouvelle_valeur"])
            valeurs.setdefault(n["nouvelle_valeur"], norm(n["nouvelle_valeur"]))
        index = {" ".join(norm(l)): v for l, v in labels.items()}
        index.update({" ".join(m): v for v, m in valeurs.items()})
        etat[col] = {"df": d, "valeurs": valeurs, "index": index, "labels": labels,
                     "nouveaux": en_attente, "mtime": mtime()}

    if col not in etat or etat[col]["mtime"] != mtime():
        charger()
    e = etat[col]

    # 0. La chaîne est déjà dans la colonne « label » du fichier : valeur renvoyée, AUCUNE écriture
    if chaine in e["labels"]:
        return e["labels"][chaine]

    mots_c = norm(chaine)
    texte_c = " ".join(mots_c)

    # 1. Connue à la casse/aux accents près (label ou valeur finale), sans appel
    if texte_c in e["index"]:
        resultat = e["index"][texte_c]
    else:
        # 2. Préfiltrage local des candidats
        scores = []
        sm = difflib.SequenceMatcher(None, "", texte_c)
        for v, mots_v in e["valeurs"].items():
            texte_v = " ".join(mots_v)
            prefixe = any(len(a) >= 3 and len(b) >= 3 and a[:3] == b[:3] for a in mots_c for b in mots_v)
            sigle = len(mots_c) == 1 and len(texte_c) >= 2 and texte_c == "".join(m[0] for m in mots_v)
            score = 0.0
            sm.set_seq1(texte_v)
            if sm.real_quick_ratio() >= 0.5 and sm.quick_ratio() >= 0.5:
                score = sm.ratio()
            if score >= 0.5 or prefixe or sigle:
                scores.append((score + (0.5 if sigle else 0), v))
        candidats = [v for _, v in sorted(scores, reverse=True)[:40]]

        if not candidats:
            resultat = chaine                        # rien de proche : nouvelle valeur, sans appel
        else:
            # 3. Albert tranche parmi les candidats (cadence limitée)
            ts, limite = associer.appels_ts, getattr(associer, "max_par_minute", 30)
            while ts and time.time() - ts[0] > 60:
                ts.popleft()
            if len(ts) >= limite:
                time.sleep(max(0, 61 - (time.time() - ts[0])))
            try:
                reponse = appeler(PROMPT_ASSOC.format(
                    nom=col, valeurs="\n".join(candidats), chaine=chaine,
                    regles=REGLES, exemples=EXEMPLES.get(col, "")), effort="high")
            except Indisponible:
                print(f"  « {chaine} » non traitée (Albert indisponible), à relancer plus tard")
                return None
            ts.append(time.time())
            choix = reponse.strip().splitlines()[0].strip().strip("`\"' ")
            resultat = choix if choix in candidats else chaine

        if resultat not in e["valeurs"]:             # nouvelle valeur finale : mémoire à jour
            e["valeurs"][resultat] = norm(resultat)
            e["index"][" ".join(e["valeurs"][resultat])] = resultat
        e["index"][texte_c] = resultat

    # 4. La chaîne n'est pas dans la colonne « label » : on ajoute label = chaîne, nouvelle_valeur = résultat
    e["labels"][chaine] = resultat
    e["nouveaux"].append({"label": chaine, "nouvelle_valeur": resultat, "nb_lignes": "1"})
    if sum(len(x["nouveaux"]) for x in etat.values()) >= getattr(associer, "flush_tous", 1):
        associer.sauver()

    return resultat

def associer_colonne(serie, col):
    """Applique associer() aux valeurs uniques d'une colonne.
    - dédoublonne avant d'appeler associer (une seule résolution par valeur distincte)
    - les lignes à ajouter sont écrites une seule fois à la fin (sinon chaque ajout réécrirait le fichier)
    - une valeur non traitée (Albert indisponible) reste inchangée"""
    uniques = serie.dropna().astype(str).str.strip().unique()
    resultat = {}
    debut = time.time()
    ancien_seuil = getattr(associer, "flush_tous", 1)
    associer.flush_tous = 10 ** 9                     # pas d'écriture pendant la boucle
    try:
        for n, s in enumerate(uniques, 1):
            resultat[s] = associer(col, s)
            if n % 25 == 0 or n == len(uniques):
                print(f"  {col} : {n}/{len(uniques)} ({time.time() - debut:.0f}s)")
    finally:
        associer.flush_tous = ancien_seuil
        if hasattr(associer, "sauver"):
            associer.sauver()                         # écriture unique, même en cas d'erreur
    return serie.map(lambda x: (resultat.get(str(x).strip()) or x) if pd.notna(x) else x)


### 2.Traitement du profil (DÉSACTIVÉ par défaut : MODIFIER_PROFIL = False)
#
# Principe : le modèle ne juge QUE le profil (cas 1 / 2 / 3). La décision finale est appliquée par le CODE :
#   (0) profil déjà une des 3 catégories                    -> inchangé
#   (1) profil très lié à la santé                           -> statut étudiant ? ETUDIANT EN SANTE : PROFESSIONNEL DE SANTE
#   (2) profil absolument sans lien avec la santé            -> NON PRIS EN CHARGE
#   (3) profil vague / ambigu (GRAND PUBLIC compris)         -> branche liée à la santé ?
#                                                               statut étudiant ? ETUDIANT EN SANTE : PROFESSIONNEL DE SANTE
#                                                               sinon NON PRIS EN CHARGE

PROFIL_SANTE = "PROFESSIONNEL DE SANTE"
PROFIL_ETUDIANT = "ETUDIANT EN SANTE"
PROFILS = [PROFIL_ETUDIANT, PROFIL_SANTE, PROFIL_NPEC]
EFFORT_PROFIL = "high"
COL_STATUT = "Statut de l'appelant"
COL_BRANCHE = "Branche professionnelle"
FICHIER_TRANSFO = "transformations_profil_v2.xlsx"
COLS_TRANSFO = ["cas", "profil_base", "statut", "branche", "profil_final", "nature_profil", "base_decision",
                "source", "raison", "description", "nb_lignes", "premiere_decision"]
COLS_CAS = ["profil", "cas", "raison", "date"]
NATURE_CAS = {"1": "PRECIS_SANTE", "2": "PRECIS_HORS_SANTE", "3": "VAGUE"}
CAS_TEXTE = {
    "1": "profil très lié à la santé : étudiant ou professionnel déduit du statut",
    "2": "profil sans aucun lien avec la santé : NON PRIS EN CHARGE",
    "3": "profil vague : décision d'après la branche (lien avec la santé ?) puis le statut"}
SANS_INFO_PROFIL = {"", "NC", "NAN", "NA", "N", "NON RENSEIGNE", "NONE", "NULL", "0", "X", "AUCUN", "AUCUNE",
                    "RAS", "INCONNU", "SANS OBJET", "NON CONCERNE", "TEST", "ERREUR"}
VAGUES_PROFIL = {"GRAND PUBLIC", "AUTRE", "AUTRES", "ETUDIANT", "SALARIE", "LIBERAL", "RETRAITE"}
journal_profil = []                  # trace : (valeur, catégorie, source, raison)


def _cle_profil(s):
    """Forme comparable : majuscules, sans accents ni ponctuation."""
    s = unicodedata.normalize("NFD", str(s).upper())
    s = "".join(c for c in s if unicodedata.category(c) != "Mn")
    return re.sub(r"[^A-Z0-9]+", " ", s).strip()

CATEGORIES_PROFIL = {_cle_profil(p): p for p in PROFILS}
CATEGORIES_PROFIL["NON PRISE EN CHARGE"] = PROFIL_NPEC

def norm_profil(x):
    """Profil sous une forme stable pour la clé de mémoire : vide -> NC ; une des 3 catégories -> sa forme canonique
    (NON PRISE EN CHARGE = NON PRIS EN CHARGE) ; sinon la valeur telle quelle (espaces retirés)."""
    if x is None or pd.isna(x) or not str(x).strip():
        return NC
    k = _cle_profil(x)
    if k in CATEGORIES_PROFIL:
        return CATEGORIES_PROFIL[k]
    return str(x).strip()

def _val(x):
    return "NC" if pd.isna(x) or not str(x).strip() else str(x).strip()

def _sans_info(x):
    """Statut ou branche sans information exploitable (NC, vide, NON PRIS EN CHARGE...) = pas de lien avec la santé."""
    k = _cle_profil(x)
    return k in SANS_INFO_PROFIL or k in ("NON PRIS EN CHARGE", "NON PRISE EN CHARGE")

ETU_STATUT = {}      # {statut: True/False} : jugé par Albert (reasoning), mémorisé dans la feuille « statuts_etudiant »
COLS_STATUT = ["statut", "etudiant", "raison", "date"]

def _statut_etudiant(statut):
    """Le statut est-il lié à un étudiant ? Valeur jugée par Albert (ETU_STATUT), jamais par mots-clés."""
    return ETU_STATUT.get(statut, False)

SANTE_BRANCHE = {}   # {branche: True/False} : jugé par Albert (reasoning), mémorisé dans la feuille « branches_sante »
COLS_BRANCHE = ["branche", "lien_sante", "raison", "date"]

def _branche_sante(branche):
    """La branche a-t-elle un réel lien avec la santé ? Valeur jugée par Albert (SANTE_BRANCHE)."""
    return SANTE_BRANCHE.get(branche, False)

PROMPT_BRANCHE_SANTE = """Colonne « Branche professionnelle » : branche attribuée à une personne qui contacte un service d'aide
aux professionnels de santé (exemples : MEDECIN, INFIRMIER, SERVICE MEDICO SOCIAL, ADMINISTRATIF / CADRE SANTE, AGENT DE SERVICE ASH,
NON PRIS EN CHARGE, NC...). Pour chaque branche, juge si elle a un RÉEL LIEN AVEC LA SANTÉ (soin, paramédical, pharmacie,
médico-social, social, petite enfance, vétérinaire, fonctions administratives/logistiques/techniques de la santé) ou non.
NON PRIS EN CHARGE, NC et les valeurs sans information n'ont pas de lien avec la santé. Ne déduis rien qui ne soit pas dans la valeur.

Réponds uniquement par des lignes au format :
numéro | OUI ou NON | raison en 10 mots maximum
Chaque numéro doit apparaître exactement une fois. Aucun autre texte.

{lot}"""

PROMPT_STATUT = """Colonne « Statut de l'appelant » : statut d'une personne qui contacte un service d'aide aux professionnels
de santé. Pour chaque statut, juge s'il est LIÉ À UN ÉTUDIANT (personne en formation : étudiant, élève, interne, externe,
apprenti, stagiaire en formation, ou toute formulation équivalente, fautes et abréviations comprises) ou non.
Un statut de professionnel en activité (SALARIE, LIBERAL, RETRAITE...) ou sans information (NC...) n'est pas lié à un étudiant.
Ne déduis rien qui ne soit pas dans la valeur.

Réponds uniquement par des lignes au format :
numéro | OUI ou NON | raison en 10 mots maximum
Chaque numéro doit apparaître exactement une fois. Aucun autre texte.

{lot}"""

def _cas_de(l):
    if l.get("cas") in ("1", "2", "3"):
        return l["cas"]
    return {v: k for k, v in NATURE_CAS.items()}.get(l.get("nature_profil", ""), "")


def decider(cas, statut, branche):
    """Règles (1), (2), (3) appliquées par le code. Retourne (catégorie, base, raison)."""
    etu = _statut_etudiant(statut)
    if cas == "2":
        return PROFIL_NPEC, "PROFIL", "profil sans aucun lien avec la santé"
    if cas == "1":
        return ((PROFIL_ETUDIANT, "STATUT", f"profil lié à la santé, statut {statut} = étudiant") if etu else
                (PROFIL_SANTE, "STATUT", f"profil lié à la santé, statut {statut} = pas étudiant"))
    # cas 3 : on se base sur la branche
    if not _branche_sante(branche):
        return PROFIL_NPEC, "BRANCHE", f"profil vague et branche {branche} sans lien avec la santé"
    return ((PROFIL_ETUDIANT, "STATUT+BRANCHE", f"profil vague, branche {branche} liée à la santé, statut {statut} = étudiant") if etu else
            (PROFIL_SANTE, "STATUT+BRANCHE", f"profil vague, branche {branche} liée à la santé, statut {statut} = pas étudiant"))


LISTE_PROFESSIONS_SANTE = """Professions médicales et de la pharmacie : chirurgien-dentiste, médecin, pharmacien, physicien médical,
préparateur en pharmacie, sage-femme.
Auxiliaires médicaux : aide-soignant, ambulancier, assistant dentaire, assistant de régulation médicale, audioprothésiste,
auxiliaire de puériculture, diététicien, épithésiste, ergothérapeute, infirmier, manipulateur en électroradiologie,
masseur-kinésithérapeute, opticien-lunetier, orthésiste, orthophoniste, orthoptiste, pédicure-podologue, psychomotricien,
technicien de laboratoire médical.
Autres professions réglementées : accompagnateur à la mobilité, accompagnateur de personnes âgées, AESH, agent de crèche,
agent de service médico-social, aide à domicile, aide médico-psychologique (AMP/AES), aide ménager, assistant audioprothésiste,
assistant en soins en gérontologie, assistant familial, assistant médical, assistante maternelle, autres personnels socio-éducatifs,
auxiliaire de vie sociale (AVS), auxiliaire vétérinaire, cadre d'intervention socio-éducative, cadre de santé,
cadre et agent administratif (finance, RH...), cadre et agent logistique (archiviste, secrétaire, comptable...),
cadre et agent technique (agent des services hospitaliers, brancardier, plombier...), chiropracteur,
conseiller en économie sociale et familiale, délégué de l'assurance maladie, directeur des soins,
éducateur (spécialisé, de jeunes enfants, technique spécialisé), encadrant et responsable d'unité d'intervention sociale,
enseignant en activité physique adaptée (APA), ingénieur (biomédical, qualité, informatique...),
métiers de l'industrie pharmaceutique (production, R&D, qualité, réglementaire, promotion...), moniteur éducateur, ostéopathe,
ostéopathe animalier, prothésiste dentaire, psychologue, psychothérapeute, sapeur-pompier, secrétaire médical,
technicien de l'intervention sociale et familiale, vétérinaire, visiteur médical.
Autres professions non réglementées : brancardier, directeur et coordonnateur de MSP et CPTS, médiateur en santé,
optométriste, psychanalyste, sophrologue."""

PROMPT_PROFIL_LOT = """Colonne « Profil de l'appelant » : valeur saisie librement par une personne qui contacte un service d'aide
aux professionnels de santé. Tu juges UNIQUEMENT le PROFIL (tu ne connais ni son statut ni sa branche, et tu n'as pas à les deviner).

Classe chaque profil dans UN des 3 cas :

CAS 1 : le profil est TRÈS LIÉ À LA SANTÉ : profession de la liste ci-dessous ou voisine, soin, paramédical, pharmacie,
médico-social, social, petite enfance, vétérinaire, fonction administrative/logistique/technique d'un établissement de santé ;
ou service, structure, secteur de santé (EHPAD, HOPITAL, CLINIQUE, PMI, SSIAD, AP-HP...). Les fautes, abréviations et variantes
comptent (IDE, AS, ASH, kiné...). Un étudiant/élève/interne dans une filière de santé est aussi cas 1.

CAS 2 : le profil n'a ABSOLUMENT AUCUN lien avec la santé et tu en es TOTALEMENT SÛR (JOURNALISTE, AVOCAT, BOULANGER,
étudiant en droit...).

CAS 3 : le profil est VAGUE ou AMBIGU : il ne permet pas, seul, de savoir si la personne relève de la santé. Par exemple :
GRAND PUBLIC (qui peut parfois avoir un lien avec la santé), PARTICULIER, USAGER, AUTRES, DIVERS, statut générique (SALARIE,
LIBERAL, RETRAITE, EMPLOYE, STAGIAIRE, BENEVOLE), « étudiant » sans filière, fonction sans domaine (AGENT, CADRE, RESPONSABLE,
ASSISTANT, TECHNICIEN, DIRECTEUR), valeur sans information (NC, NAN, INCONNU...), valeur inintelligible.

Au moindre doute entre cas 1 et cas 3, ou entre cas 2 et cas 3 : cas 3. Ne déduis rien qui ne soit pas dans la valeur.

LISTE DES PROFESSIONNELS DE SANTÉ CIBLÉS (non exhaustive) :
{liste}

Réponds uniquement par des lignes au format :
numéro | cas | raison en 12 mots maximum
Chaque numéro doit apparaître exactement une fois. Aucun autre texte.

{lot}"""


def _description(c, d):
    p, s, b = c
    cas = d.get("cas", "")
    return (f"Cas {cas or '?'} ({CAS_TEXTE.get(cas, 'cas non déterminé')}). "
            f"Profil « {p} », statut {s}, branche {b} -> {d['cat']}. "
            f"Décidé d'après {d.get('base') or 'non renseigné'}. Source du cas : {d['source']}. Raison : {d['raison']}.")

def _lire_transfos():
    """Mémoire des décisions par combinaison : {(profil_base, statut, branche): ligne}."""
    if not os.path.exists(FICHIER_TRANSFO):
        return {}
    try:
        d = pd.read_excel(FICHIER_TRANSFO, sheet_name="transformations", dtype=str, keep_default_na=False)
    except ValueError:
        return {}
    for k in COLS_TRANSFO:
        if k not in d:
            d[k] = ""
    return {(r.profil_base, r.statut, r.branche): r._asdict() for r in d[COLS_TRANSFO].itertuples(index=False)}

def _lire_cas_profils():
    """Mémoire du cas de chaque profil : {profil: (cas, raison)}. Un profil présent ici n'est JAMAIS re-raisonné."""
    if not os.path.exists(FICHIER_TRANSFO):
        return {}
    try:
        d = pd.read_excel(FICHIER_TRANSFO, sheet_name="cas_profils", dtype=str, keep_default_na=False)
    except ValueError:
        return {}
    return {r.profil: (r.cas, r.raison) for r in d.itertuples(index=False) if r.cas in ("1", "2", "3")}

def _lire_statuts():
    """Mémoire des statuts jugés : {statut: (etudiant bool, raison, date)}."""
    if not os.path.exists(FICHIER_TRANSFO):
        return {}
    try:
        d = pd.read_excel(FICHIER_TRANSFO, sheet_name="statuts_etudiant", dtype=str, keep_default_na=False)
    except ValueError:
        return {}
    return {r.statut: (r.etudiant == "OUI", r.raison, r.date) for r in d.itertuples(index=False)
            if r.etudiant in ("OUI", "NON")}

def _lire_branches():
    """Mémoire des branches jugées : {branche: (lien_sante bool, raison, date)}."""
    if not os.path.exists(FICHIER_TRANSFO):
        return {}
    try:
        d = pd.read_excel(FICHIER_TRANSFO, sheet_name="branches_sante", dtype=str, keep_default_na=False)
    except ValueError:
        return {}
    return {r.branche: (r.lien_sante == "OUI", r.raison, r.date) for r in d.itertuples(index=False)
            if r.lien_sante in ("OUI", "NON")}

def _ecrire_transfos(lignes, decisions_run, nouvelles, resume, cas_profils, statuts=None, branches=None):
    """Écriture atomique : transformations (mémoire cumulée), decisions_run, nouvelles_decisions, resume, cas_profils."""
    d = pd.DataFrame(list(lignes.values()), columns=COLS_TRANSFO)
    d = d.sort_values(["cas", "profil_final", "profil_base", "statut", "branche"]).reset_index(drop=True)
    r = (pd.DataFrame(decisions_run, columns=COLS_TRANSFO)
         .sort_values(["cas", "profil_base", "statut", "branche"]).reset_index(drop=True))
    n = pd.DataFrame(nouvelles, columns=COLS_TRANSFO)
    cp = pd.DataFrame([{"profil": p, "cas": c, "raison": rs, "date": dt} for p, (c, rs, dt) in cas_profils.items()],
                      columns=COLS_CAS).sort_values(["cas", "profil"]).reset_index(drop=True)

    st = pd.DataFrame([{"statut": s, "etudiant": "OUI" if e else "NON", "raison": rs, "date": dt}
                       for s, (e, rs, dt) in (statuts or {}).items()], columns=COLS_STATUT)
    st = st.sort_values(["etudiant", "statut"]).reset_index(drop=True)

    br = pd.DataFrame([{"branche": b, "lien_sante": "OUI" if e else "NON", "raison": rs, "date": dt}
                       for b, (e, rs, dt) in (branches or {}).items()], columns=COLS_BRANCHE)
    br = br.sort_values(["lien_sante", "branche"]).reset_index(drop=True)

    def ecrire(chemin):
        tmp = chemin.replace(".xlsx", "_tmp.xlsx")
        with pd.ExcelWriter(tmp) as xl:
            br.to_excel(xl, sheet_name="branches_sante", index=False)
            st.to_excel(xl, sheet_name="statuts_etudiant", index=False)
            d.to_excel(xl, sheet_name="transformations", index=False)
            r.to_excel(xl, sheet_name="decisions_run", index=False)
            n.to_excel(xl, sheet_name="nouvelles_decisions", index=False)
            resume.to_excel(xl, sheet_name="resume", index=False)
            cp.to_excel(xl, sheet_name="cas_profils", index=False)
        os.replace(tmp, chemin)

    chemin = FICHIER_TRANSFO
    try:
        ecrire(chemin)
    except Exception as ex:
        chemin = FICHIER_TRANSFO.replace(".xlsx", time.strftime("_%Y%m%d_%H%M%S.xlsx"))
        print(f"  !!! ÉCRITURE DE {FICHIER_TRANSFO} ÉCHOUÉE ({ex.__class__.__name__}) : fichier ouvert dans Excel ? "
              f"Décisions écrites dans {chemin} (à renommer pour qu'elles servent de mémoire).")
        try:
            ecrire(chemin)
        except Exception as ex2:
            print(f"  !!! ÉCRITURE IMPOSSIBLE ({ex2.__class__.__name__}) : {ex2}")
            return False

    relu = pd.read_excel(chemin, sheet_name="decisions_run", dtype=str, keep_default_na=False)
    present = set(zip(relu["profil_base"], relu["statut"], relu["branche"]))
    attendu = {(l["profil_base"], l["statut"], l["branche"]) for l in decisions_run}
    manque = attendu - present
    print(f"  vérification : {len(attendu) - len(manque)}/{len(attendu)} décisions retrouvées dans {chemin}")
    if manque:
        print(f"  !!! décisions absentes du fichier : {sorted(manque)[:20]}")
    return not manque


def traiter_profil(serie, statut=None, branche=None, memoriser=True, chunk=20, workers=1, effort=EFFORT_PROFIL):
    """Classe « Profil de l'appelant » en PROFESSIONNEL DE SANTE / ETUDIANT EN SANTE / NON PRIS EN CHARGE.
    - cas 0 : profil déjà une des 3 catégories -> inchangé, ni requête ni enregistrement
    - le CAS (1, 2, 3) de chaque profil unique est jugé une seule fois par Albert (reasoning), puis mémorisé
    - la décision de chaque combinaison (profil, statut, branche) est appliquée par decider() (règles du code)
    - toute décision des cas 1, 2, 3 est enregistrée explicitement dans FICHIER_TRANSFO"""
    idx = serie.index
    statut = statut if statut is not None else pd.Series("NC", index=idx)
    branche = branche if branche is not None else pd.Series("NC", index=idx)
    df = pd.DataFrame({"p": serie.map(_val), "s": statut.reindex(idx).map(_val), "b": branche.reindex(idx).map(_val)})
    nb = df.groupby(["p", "s", "b"]).size()
    combos = list(nb.index)
    aujourd_hui = time.strftime("%Y-%m-%d %H:%M")

    # --- 1. cas de chaque profil unique ---
    memoire = _lire_cas_profils()                                   # {profil: (cas, raison)}
    cas_profils = {p: (c, r, "") for p, (c, r) in memoire.items()}   # écrit à la fin (avec date)
    ancien = pd.read_excel(FICHIER_TRANSFO, sheet_name="cas_profils", dtype=str, keep_default_na=False) \
        if os.path.exists(FICHIER_TRANSFO) and memoire else None
    if ancien is not None:
        cas_profils = {r.profil: (r.cas, r.raison, r.date) for r in ancien.itertuples(index=False) if r.cas in ("1", "2", "3")}

    cas_source, a_juger = {}, []
    for p in sorted(set(df["p"])):
        k = _cle_profil(p)
        if k in CATEGORIES_PROFIL:
            cas_source[p] = ("0", "inchangé", "le profil est déjà une des 3 catégories")
        elif p in cas_profils:
            cas_source[p] = (cas_profils[p][0], "mémoire", cas_profils[p][1])
        else:
            a_juger.append(p)
    print(f"{len(set(df['p']))} profils uniques : {sum(v[1] == 'inchangé' for v in cas_source.values())} cas 0, "
          f"{sum(v[1] == 'mémoire' for v in cas_source.values())} en mémoire, "
          f"{len(a_juger)} à juger en reasoning {effort}")

    def albert(liste):
        ids = dict(enumerate(liste))
        res = {}

        def classer(liste_ids):
            lot = "\n".join(f"{i}|{ids[i]}" for i in liste_ids)
            rep = appeler(PROMPT_PROFIL_LOT.format(lot=lot, liste=LISTE_PROFESSIONS_SANTE), effort=effort)
            for ligne in rep.splitlines():
                parts = [x.strip() for x in ligne.strip().strip("`").split("|", 2)]
                if len(parts) < 2 or not parts[0].isdigit():
                    continue
                m = re.search(r"[123]", parts[1])
                i = int(parts[0])
                if m and i in liste_ids:
                    res.setdefault(ids[i], (m.group(0), parts[2] if len(parts) > 2 else ""))

        def rec(sous):
            try:
                classer(sous)
            except Indisponible:
                if len(sous) <= 1:
                    print(f"  {ids[sous[0]]} non classé (Albert indisponible)")
                    return
                m = len(sous) // 2
                rec(sous[:m]); rec(sous[m:])

        def passe(liste_ids, taille):
            lots = [liste_ids[k:k + taille] for k in range(0, len(liste_ids), taille)]
            if workers > 1:
                with ThreadPoolExecutor(workers) as ex:
                    list(ex.map(rec, lots))
            else:
                for n, l in enumerate(lots, 1):
                    rec(l)
                    print(f"  {n}/{len(lots)} lots")

        passe(list(ids), chunk)
        manquants = [i for i in ids if ids[i] not in res]
        if manquants:
            print(f"  {len(manquants)} profils oubliés, nouvel essai")
            passe(manquants, 3)
        return res

    if a_juger:
        for p, (cas, raison) in albert(a_juger).items():
            cas_source[p] = (cas, "albert", raison)
            cas_profils[p] = (cas, raison, aujourd_hui)
    echecs = [p for p in a_juger if p not in cas_source]
    if echecs:
        print(f"  {len(echecs)} profils non jugés (valeur inchangée, retentés au prochain run) : {echecs}")

    # --- 1 bis. chaque statut unique : lié à un étudiant ? (jugé par Albert, mémorisé) ---
    statuts_mem = _lire_statuts()
    ETU_STATUT.clear()
    a_juger_s = []
    for s in sorted(set(df["s"])):
        if s in statuts_mem:
            ETU_STATUT[s] = statuts_mem[s][0]
        elif _cle_profil(s) in SANS_INFO_PROFIL:                       # NC, vide... : aucune information
            ETU_STATUT[s] = False
            statuts_mem[s] = (False, "statut sans information", aujourd_hui)
        else:
            a_juger_s.append(s)
    print(f"{len(set(df['s']))} statuts uniques : {len(statuts_mem)} en mémoire, {len(a_juger_s)} à juger en reasoning {effort}")
    if a_juger_s:
        ids_s = dict(enumerate(a_juger_s))

        def juger_statuts(liste_ids):
            lot = "\n".join(f"{i}|{ids_s[i]}" for i in liste_ids)
            rep = appeler(PROMPT_STATUT.format(lot=lot), effort=effort)
            for ligne in rep.splitlines():
                parts = [x.strip() for x in ligne.strip().strip("`").split("|", 2)]
                if len(parts) < 2 or not parts[0].isdigit() or parts[1].upper()[:3] not in ("OUI", "NON"):
                    continue
                i = int(parts[0])
                if i in ids_s and ids_s[i] not in ETU_STATUT:
                    e = parts[1].upper().startswith("OUI")
                    ETU_STATUT[ids_s[i]] = e
                    statuts_mem[ids_s[i]] = (e, parts[2] if len(parts) > 2 else "", aujourd_hui)

        for tentative in range(2):                                     # 2e passe pour les oubliés
            restes = [i for i in ids_s if ids_s[i] not in ETU_STATUT]
            for k in range(0, len(restes), chunk):
                print(f"  statuts : lot {k // chunk + 1}/{-(-len(restes) // chunk)} (passe {tentative + 1})", flush=True)
                try:
                    juger_statuts(restes[k:k + chunk])
                except Indisponible:
                    print("  Albert indisponible pour des statuts, retentés au prochain run")
        non_juges = [s for s in a_juger_s if s not in ETU_STATUT]
        if non_juges:
            print(f"  statuts non jugés (traités comme non étudiants ce run, NON mémorisés) : {non_juges}")

    # --- 1 ter. chaque branche unique : lien avec la santé ? (jugé par Albert, mémorisé) ---
    branches_mem = _lire_branches()
    SANTE_BRANCHE.clear()
    a_juger_b = []
    for b in sorted(set(df["b"])):
        if b in branches_mem:
            SANTE_BRANCHE[b] = branches_mem[b][0]
        elif _sans_info(b):                                            # NC, vide, NON PRIS EN CHARGE : aucune branche attribuée
            SANTE_BRANCHE[b] = False
            branches_mem[b] = (False, "aucune branche attribuée (NC / NON PRIS EN CHARGE)", aujourd_hui)
        else:
            a_juger_b.append(b)
    print(f"{len(set(df['b']))} branches uniques : {len(branches_mem)} en mémoire, {len(a_juger_b)} à juger en reasoning {effort}")
    if a_juger_b:
        ids_b = dict(enumerate(a_juger_b))

        def juger_branches(liste_ids):
            lot = "\n".join(f"{i}|{ids_b[i]}" for i in liste_ids)
            rep = appeler(PROMPT_BRANCHE_SANTE.format(lot=lot), effort=effort)
            for ligne in rep.splitlines():
                parts = [x.strip() for x in ligne.strip().strip("`").split("|", 2)]
                if len(parts) < 2 or not parts[0].isdigit() or parts[1].upper()[:3] not in ("OUI", "NON"):
                    continue
                i = int(parts[0])
                if i in ids_b and ids_b[i] not in SANTE_BRANCHE:
                    e = parts[1].upper().startswith("OUI")
                    SANTE_BRANCHE[ids_b[i]] = e
                    branches_mem[ids_b[i]] = (e, parts[2] if len(parts) > 2 else "", aujourd_hui)

        for tentative in range(2):                                     # 2e passe pour les oubliés
            restes = [i for i in ids_b if ids_b[i] not in SANTE_BRANCHE]
            for k in range(0, len(restes), chunk):
                print(f"  branches : lot {k // chunk + 1}/{-(-len(restes) // chunk)} (passe {tentative + 1}) "
                      f"- {len(SANTE_BRANCHE)} branches jugées au total", flush=True)
                try:
                    juger_branches(restes[k:k + chunk])
                except Indisponible:
                    print("  Albert indisponible pour des branches, retentées au prochain run")
        non_juges = [b for b in a_juger_b if b not in SANTE_BRANCHE]
        if non_juges:
            print(f"  branches non jugées (traitées comme sans lien avec la santé ce run, NON mémorisées) : {non_juges}")

    # --- 2. décision de chaque combinaison, par les règles du code ---
    deja = _lire_transfos()
    mapping = {}
    for c in combos:
        p, s, b = c
        if p not in cas_source:
            continue
        cas, src, raison_cas = cas_source[p]
        if cas == "0":
            mapping[c] = dict(cat=CATEGORIES_PROFIL[_cle_profil(p)], cas="0", base="PROFIL", source=src, raison=raison_cas)
        else:
            cat, base, raison = decider(cas, s, b)
            mapping[c] = dict(cat=cat, cas=cas, base=base, source=f"{src} (cas du profil) + règles",
                              raison=f"{raison} ; cas du profil : {raison_cas}" if raison_cas else raison)
            journal_profil.append((" | ".join(c), cat, mapping[c]["source"], mapping[c]["raison"]))

    # --- 3. enregistrement explicite ---
    if memoriser:
        lignes, nouvelles, decisions_run = dict(deja), [], []
        for c in combos:
            d = mapping.get(c)
            if d is None or d["cas"] == "0":
                continue
            ligne = {"cas": d["cas"], "profil_base": c[0], "statut": c[1], "branche": c[2],
                     "profil_final": d["cat"], "nature_profil": NATURE_CAS.get(d["cas"], ""),
                     "base_decision": d["base"], "source": d["source"], "raison": d["raison"],
                     "description": _description(c, d), "nb_lignes": str(int(nb[c])),
                     "premiere_decision": deja[c]["premiere_decision"] if c in deja else aujourd_hui}
            if c not in deja or deja[c]["profil_final"] != d["cat"]:
                nouvelles.append(ligne)
            lignes[c] = ligne
            decisions_run.append(ligne)
        if decisions_run or a_juger or a_juger_s or a_juger_b:
            resume = (pd.DataFrame([{"profil_base": l["profil_base"], "profil_final": l["profil_final"],
                                     "nb_lignes": int(l["nb_lignes"])} for l in decisions_run],
                                   columns=["profil_base", "profil_final", "nb_lignes"])
                      .groupby(["profil_base", "profil_final"], as_index=False)["nb_lignes"].sum()
                      .sort_values(["profil_final", "nb_lignes"], ascending=[True, False]))
            if _ecrire_transfos(lignes, decisions_run, nouvelles, resume, cas_profils, statuts_mem, branches_mem):
                print(f"  {FICHIER_TRANSFO} : {len(nouvelles)} nouvelle(s) décision(s), {len(decisions_run)} pour ce fichier, "
                      f"{len(cas_profils)} profils en mémoire")
                for l in nouvelles[:20]:
                    print("   +", l["description"])
        else:
            print("  aucune décision à enregistrer (tout est cas 0)")

    resultat = pd.Series([mapping[(p, s, b)]["cat"] if (p, s, b) in mapping else orig
                          for p, s, b, orig in zip(df["p"], df["s"], df["b"], serie)], index=idx)
    print(resultat.value_counts(dropna=False).to_string())
    return resultat


FICHIER_COMBOS = "toutes_combinaisons_profil.xlsx"

def exporter_toutes_combinaisons(profil_base, profil_entree, statut, branche_avant, profil_final, branche_finale):
    """Écrit TOUTES les combinaisons rencontrées dans les données (cas 0 compris), avec la décision, dans
    toutes_combinaisons_profil.xlsx. Utilisé uniquement si MODIFIER_PROFIL = True."""
    d = pd.DataFrame({"profil_base": profil_base.map(_val), "profil_entree": profil_entree.map(_val),
                      "statut": statut.map(_val), "branche_avant": branche_avant.map(_val),
                      "profil_final": profil_final.map(_val), "branche_finale": branche_finale.map(_val)})
    t = d.groupby(list(d.columns), as_index=False).size().rename(columns={"size": "nb_lignes"})
    deja = _lire_transfos()
    lignes = []
    for r in t.itertuples(index=False):
        l = deja.get((r.profil_entree, r.statut, r.branche_avant))
        if r.profil_base != r.profil_entree:                          # profil réécrit avant la classification (étape 5)
            cas, source = "étape 5", "règle étape 5"
            raison = f"profil {r.profil_base} réécrit d'après le statut {r.statut}"
            desc = f"Étape 5 : profil « {r.profil_base} » réécrit d'après le statut {r.statut} -> {r.profil_final}"
        elif l:
            cas, source, raison, desc = _cas_de(l) or "?", l["source"], l["raison"], l["description"]
        elif _cle_profil(r.profil_entree) in CATEGORIES_PROFIL:
            cas, source, raison = "0", "inchangé", "le profil était déjà une des 3 catégories"
            desc = f"Cas 0 : profil « {r.profil_entree} » déjà une des 3 catégories, inchangé"
        else:
            cas, source, raison, desc = "?", "non classé", "", "Non classé (voir les messages de la console)"
        lignes.append({"cas": cas, "profil_base": r.profil_base, "statut": r.statut, "branche_avant": r.branche_avant,
                       "branche_finale": r.branche_finale,
                       "branche_modifiee": "OUI" if r.branche_avant != r.branche_finale else "NON",
                       "profil_final": r.profil_final, "source": source, "raison": raison,
                       "nb_lignes": r.nb_lignes, "description": desc})
    out = (pd.DataFrame(lignes).sort_values(["cas", "profil_base", "statut", "branche_avant", "branche_finale"])
           .reset_index(drop=True))
    chemin = FICHIER_COMBOS
    try:
        out.to_excel(chemin, index=False)
    except Exception as ex:
        chemin = FICHIER_COMBOS.replace(".xlsx", time.strftime("_%Y%m%d_%H%M%S.xlsx"))
        print(f"  !!! ÉCRITURE DE {FICHIER_COMBOS} ÉCHOUÉE ({ex.__class__.__name__}) : écrit dans {chemin}")
        out.to_excel(chemin, index=False)
    print(f"  {chemin} : {len(out)} combinaisons uniques rencontrées "
          f"({int((out['branche_modifiee'] == 'OUI').sum())} où la branche a changé à l'étape 6)")
    return out



### 3.Branche d'après MÉTIER x PROFIL x STATUT
# Mémoire : corresp_metierxprofilxstatut.json   clé "métier||profil||statut" -> {"branche", "raison", "date"}

FICHIER_MPS = "corresp_metierxprofilxstatut.json"
BRANCHE_SANTE_INCONNUE = "BRANCHE_SANTE_INCONNUE"     # santé quasi certaine, domaine précis inconnu
verrou_mps = threading.Lock()
journal_mps = []                                       # (métier, profil, statut, branche, source, raison)

def _cle_n(s):
    """Comparaison de noms : sans accents ni ponctuation, majuscules, PROFESSIONNELS = PROFESSIONNEL."""
    s = unicodedata.normalize("NFKD", str(s)).encode("ascii", "ignore").decode()
    return re.sub(r"[^A-Za-z0-9_]+", " ", s).upper().strip().replace("PROFESSIONNELS", "PROFESSIONNEL")

# Branches possibles = titres numérotés de PRECISIONS + BRANCHE_SANTE_INCONNUE
BRANCHES_MPS = [m.group(1).strip() for m in re.finditer(r"^\s*\d{1,2}\.\s+([A-Z][A-Z /\-']+?)\s*$", PRECISIONS, re.M)]
BRANCHES_MPS = [b.replace("AUTRES PROFESSIONNEL DE LA SANTE", "AUTRES PROFESSIONNELS DE LA SANTE") for b in dict.fromkeys(BRANCHES_MPS)]
if len(BRANCHES_MPS) < 10:                              # titres non reconnus : repli sur BRANCHES
    BRANCHES_MPS = [b for b in dict.fromkeys(BRANCHES) if _cle_n(b) not in {"NC", "JOURNALISTE", "AUTRES PROFESSIONNEL DE LA SANTE"}]
CHOIX_MPS = BRANCHES_MPS + [BRANCHE_SANTE_INCONNUE]
noms_mps = {_cle_n(b): b for b in CHOIX_MPS}
liste_mps = "\n".join(f"- {b}" for b in CHOIX_MPS)
print(f"{len(CHOIX_MPS)} branches possibles (métier x profil x statut) : {CHOIX_MPS}")

# --- Liste de référence des professions de santé (LISTE_PROFESSIONS_SANTE) -------------------------------
# Chaque entrée de la liste est reliée à sa branche. Ces professions ne peuvent JAMAIS être classées hors santé
# (NON PRIS EN CHARGE / JOURNALISTE / BRANCHE_SANTE_INCONNUE) : la liste de référence prime sur le jugement du
# modèle, qui a déjà déclassé le sapeur-pompier en NON PRIS EN CHARGE.
PROFESSIONS_SANTE_REFERENCE = {
    # Professions médicales et de la pharmacie
    "chirurgien-dentiste": "DENTISTE",
    "medecin": "MEDECIN",
    "pharmacien": "PHARMACIEN",
    "preparateur en pharmacie": "AUTRES PROFESSIONNELS DE LA SANTE",
    "physicien medical": "AUTRES PROFESSIONNELS DE LA SANTE",
    "sage-femme": "SAGE FEMME",
    # Auxiliaires médicaux
    "aide-soignant": "AIDE SOIGNANT",
    "ambulancier": "AUTRES PROFESSIONNELS DE LA SANTE",
    "assistant dentaire": "AUTRES PROFESSIONNELS DE LA SANTE",
    "assistant de regulation medicale": "AUTRES PROFESSIONNELS DE LA SANTE",
    "audioprothesiste": "AUTRES PROFESSIONNELS DE LA SANTE",
    "auxiliaire de puericulture": "AUTRES PROFESSIONNELS DE LA SANTE",
    "dieteticien": "AUTRES PROFESSIONNELS DE LA SANTE",
    "epithesiste": "AUTRES PROFESSIONNELS DE LA SANTE",
    "ergotherapeute": "AUTRES PROFESSIONNELS DE LA SANTE",
    "infirmier": "INFIRMIER",
    "manipulateur en electroradiologie": "AUTRES PROFESSIONNELS DE LA SANTE",
    "masseur-kinesitherapeute": "KINE",
    "opticien-lunetier": "AUTRES PROFESSIONNELS DE LA SANTE",
    "orthesiste": "AUTRES PROFESSIONNELS DE LA SANTE",
    "orthophoniste": "ORTHOPHONISTE",
    "orthoptiste": "AUTRES PROFESSIONNELS DE LA SANTE",
    "pedicure-podologue": "AUTRES PROFESSIONNELS DE LA SANTE",
    "psychomotricien": "AUTRES PROFESSIONNELS DE LA SANTE",
    "technicien de laboratoire medical": "AUTRES PROFESSIONNELS DE LA SANTE",
    "kine": "KINE",
    "kinesitherapeute": "KINE",
    "ide": "INFIRMIER",
    "ash": "AGENT DE SERVICE ASH",
    # Autres professions réglementées (secteur sanitaire, médico-social et social)
    "accompagnateur a la mobilite": "SERVICE MEDICO SOCIAL",
    "accompagnateur de personnes agees": "SERVICE MEDICO SOCIAL",
    "aesh": "SERVICE MEDICO SOCIAL",
    "agent de creche": "SERVICE MEDICO SOCIAL",
    "agent de service medico-social": "AGENT DE SERVICE ASH",
    "aide a domicile": "SERVICE MEDICO SOCIAL",
    "aide medico-psychologique": "SERVICE MEDICO SOCIAL",
    "aide menager": "AGENT DE SERVICE ASH",
    "assistant audioprothesiste": "AUTRES PROFESSIONNELS DE LA SANTE",
    "assistant en soins en gerontologie": "AIDE SOIGNANT",
    "assistant familial": "SERVICE MEDICO SOCIAL",
    "assistant medical": "AUTRES PROFESSIONNELS DE LA SANTE",
    "assistante maternelle": "SERVICE MEDICO SOCIAL",
    "auxiliaire de vie sociale": "SERVICE MEDICO SOCIAL",
    "avs": "SERVICE MEDICO SOCIAL",
    "amp": "SERVICE MEDICO SOCIAL",
    "aes": "SERVICE MEDICO SOCIAL",
    "auxiliaire veterinaire": "VETERINAIRE",
    "cadre d'intervention socio-educative": "SERVICE MEDICO SOCIAL",
    "cadre de sante": "ADMINISTRATIF / CADRE SANTE",
    "cadre et agent administratif": "ADMINISTRATIF / CADRE SANTE",
    "cadre et agent logistique": "AGENT DE SERVICE ASH",
    "cadre et agent technique": "AGENT DE SERVICE ASH",
    "agent des services hospitaliers": "AGENT DE SERVICE ASH",
    "brancardier": "AUTRES PROFESSIONNELS DE LA SANTE",
    "chiropracteur": "AUTRES PROFESSIONNELS DE LA SANTE",
    "conseiller en economie sociale et familiale": "SERVICE MEDICO SOCIAL",
    "delegue de l'assurance maladie": "ADMINISTRATIF / CADRE SANTE",
    "directeur des soins": "ADMINISTRATIF / CADRE SANTE",
    "educateur specialise": "SERVICE MEDICO SOCIAL",
    "educateur de jeunes enfants": "SERVICE MEDICO SOCIAL",
    "eje": "SERVICE MEDICO SOCIAL",
    "educateur technique specialise": "SERVICE MEDICO SOCIAL",
    "encadrant et responsable d'unite d'intervention sociale": "SERVICE MEDICO SOCIAL",
    "enseignant en activite physique adaptee": "AUTRES PROFESSIONNELS DE LA SANTE",
    "ingenieur biomedical": "AUTRES PROFESSIONNELS DE LA SANTE",
    "metiers de l'industrie pharmaceutique": "AUTRES PROFESSIONNELS DE LA SANTE",
    "moniteur educateur": "SERVICE MEDICO SOCIAL",
    "ostéopathe": "AUTRES PROFESSIONNELS DE LA SANTE",
    "osteopathe animalier": "VETERINAIRE",
    "prothesiste dentaire": "AUTRES PROFESSIONNELS DE LA SANTE",
    "psychologue": "PSYCHOLOGUE",
    "psychotherapeute": "AUTRES PROFESSIONNELS DE LA SANTE",
    "sapeur-pompier": "AUTRES PROFESSIONNELS DE LA SANTE",
    "secretaire medical": "ADMINISTRATIF / CADRE SANTE",
    "technicien de l'intervention sociale et familiale": "SERVICE MEDICO SOCIAL",
    "veterinaire": "VETERINAIRE",
    "visiteur medical": "AUTRES PROFESSIONNELS DE LA SANTE",
    # Autres professions non réglementées
    "directeur et coordonnateur de msp et cpts": "ADMINISTRATIF / CADRE SANTE",
    "mediateur en sante": "AUTRES PROFESSIONNELS DE LA SANTE",
    "optometriste": "AUTRES PROFESSIONNELS DE LA SANTE",
    "psychanalyste": "AUTRES PROFESSIONNELS DE LA SANTE",
    "sophrologue": "AUTRES PROFESSIONNELS DE LA SANTE",
}

_MOTS_VIDES = {"A", "AU", "AUX", "D", "DE", "DES", "DU", "EN", "ET", "L", "LA", "LE", "LES", "POUR", "SUR"}
# Mots qui changent le métier : « ASSISTANT DU MEDECIN » ou « DRH CLINIQUE VETERINAIRE » ne sont pas médecins/vétérinaires.
_MOTS_QUALIFICATIFS = {"ASSISTANT", "ASSISTANTE", "AUXILIAIRE", "CADRE", "CHARGE", "CHARGE", "CHEF", "CHEFFE",
                       "CONSULTANT", "COORDINATEUR", "COORDINATRICE", "DELEGUE", "DIRECTEUR", "DIRECTRICE", "DRH",
                       "GESTIONNAIRE", "RESPONSABLE", "SECRETAIRE", "TECHNICIEN", "TECHNICIENNE"}


def _mots_cle(texte):
    """Mots significatifs d'un nom de métier ou d'une entrée de la liste (sans mots vides, pluriels ramenés au singulier)."""
    mots = {w for w in _cle_n(texte).split() if w not in _MOTS_VIDES}
    return {w[:-1] if len(w) >= 4 and w.endswith("S") else w for w in mots}


_REF_SANTE = sorted(((_mots_cle(p), b) for p, b in PROFESSIONS_SANTE_REFERENCE.items()), key=lambda x: -len(x[0]))
_BRANCHES_HORS_SANTE = {_cle_n(b) for b in ("NON PRIS EN CHARGE", "JOURNALISTE", BRANCHE_SANTE_INCONNUE)}

# Professions que le modèle a déjà déclassées hors santé alors que la liste les protège : branche imposée, toujours.
PROFESSIONS_SANTE_IMPOSEES = {
    "SAPEUR POMPIER": "AUTRES PROFESSIONNELS DE LA SANTE",
    "SAPEUR POMPIER PROFESSIONNEL": "AUTRES PROFESSIONNELS DE LA SANTE",
}


def _branche_reference(metier):
    """Branche de la liste de référence si le métier nomme explicitement une de ses professions (sinon None).
    Le métier doit contenir tous les mots de l'entrée (« SAPEUR POMPIER PROFESSIONNEL » contient « sapeur-pompier »),
    pour qu'un mot vague seul (AGENT, CADRE, ASSISTANT) ne déclenche pas la règle. Un métier introduit par un mot
    qui change la fonction (ASSISTANT DU MEDECIN, DRH CLINIQUE VETERINAIRE...) n'est reconnu que sur correspondance exacte."""
    mots = _mots_cle(metier)
    if not mots:
        return None
    for ref, branche in _REF_SANTE:
        if ref and ref == mots:
            return branche
    if mots & _MOTS_QUALIFICATIFS:
        return None
    for ref, branche in _REF_SANTE:
        if ref and ref <= mots:
            return branche
    return None


def _branche_imposee(metier):
    """Branche imposée par la liste de référence, sinon None (appliquée quel que soit le jugement du modèle)."""
    return PROFESSIONS_SANTE_IMPOSEES.get(_cle_n(metier))


def _branche_secours(metier, branche):
    """Une profession de la liste de référence ne peut pas rester hors santé : renvoie sa branche, sinon None."""
    if _cle_n(branche) not in _BRANCHES_HORS_SANTE:
        return None
    return _branche_reference(metier)

def cle_mps(metier, profil, statut):
    """(métier, profil normalisé, statut) ; métier ou statut vide / NAN / NON RENSEIGNE -> NC."""
    def v(x):
        return NC if x is None or pd.isna(x) or str(x).strip().upper() in {"", "NAN", "NON RENSEIGNE"} else str(x).strip()
    return (v(metier), norm_profil(profil), v(statut))

def _lire_mps():
    try:
        with open(FICHIER_MPS, encoding="utf-8") as f:
            brut = json.load(f)
    except Exception:
        return {}
    return {k: x for k, x in brut.items() if isinstance(x, dict) and _cle_n(x.get("branche", "")) in noms_mps}

def _sauver_mps(mem):
    """Écriture atomique, à appeler sous verrou_mps."""
    tmp = FICHIER_MPS + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(mem, f, ensure_ascii=False, indent=1, sort_keys=True)
    os.replace(tmp, FICHIER_MPS)

PROMPT_MPS = """Voici les BRANCHES PROFESSIONNELLES possibles (réponds par le NOM EXACT d'une de ces branches) :
{branches}

- BRANCHE_SANTE_INCONNUE : à utiliser UNIQUEMENT quand le MÉTIER lui-même est inconnu ou vague (NC, SANTE, ETUDIANT sans
  filière, RETRAITE, SALARIE...) alors que le profil ou le statut indique la santé. Ce n'est pas une branche par défaut :
  si le métier est une profession, une fonction ou une spécialité explicite, choisis une branche concrète.

{precisions}

Pour chaque ligne ci-dessous, tu connais le MÉTIER, le PROFIL et le STATUT de l'appelant (un service d'aide aux professionnels
de santé). Détermine sa branche professionnelle.

RÈGLES :
- Le MÉTIER est l'indice principal : sa fonction réelle et son périmètre selon les définitions ci-dessus. Le PROFIL et le STATUT
  complètent (secteur d'activité, étudiant ou en activité, retraité...).
- Métier vague, générique ou « NC » (CADRE, ENSEIGNANT, FORMATEUR, ANALYSTE, CONSEILLER, NC...) : appuie-toi sur le profil
  et le statut. Profil ou statut de santé -> branche de santé (ou BRANCHE_SANTE_INCONNUE si le domaine reste inconnu).
- Si tu devines que la personne est dans la santé mais que tu ignores le domaine : BRANCHE_SANTE_INCONNUE.
- Un métier explicite n'est PAS un métier inconnu : CHERCHEUR, FORMATEUR, ANIMATEUR, COORDINATEUR, CONSEILLER, AGENT,
  ASSISTANT, MANAGER, TECHNICIEN, THERAPEUTE, ENSEIGNANT, DOCTORANT, etc. doivent recevoir une branche concrète
  (AUTRES PROFESSIONNELS DE LA SANTE par défaut, ou SERVICE MEDICO SOCIAL / ADMINISTRATIF / CADRE SANTE /
  AGENT DE SERVICE ASH selon la fonction). Ne réponds BRANCHE_SANTE_INCONNUE que si le métier est réellement inconnu.
- Si ni le métier, ni le profil, ni le statut n'ont de lien avec la santé : NON PRIS EN CHARGE.
- Un profil NON PRIS EN CHARGE n'impose rien : si le métier est clairement une profession de santé (liste ci-dessous),
  choisis sa branche de santé.
- Statut d'étudiant : la branche est celle de la filière d'études si elle est identifiable dans le métier
  (PSYCHOLOGIE -> PSYCHOLOGUE) ; filière de santé inconnue -> BRANCHE_SANTE_INCONNUE ; filière hors santé -> NON PRIS EN CHARGE.
- Si le MÉTIER est une profession explicite (même si le statut est ETUDIANT ou ETUDIANT EN SANTE), la branche reste celle de
  cette profession : le statut d'étudiant ne fait pas basculer en BRANCHE_SANTE_INCONNUE. Exemples :
  ADDICTOLOGUE -> AUTRES PROFESSIONNELS DE LA SANTE ; SECRETAIRE -> ADMINISTRATIF / CADRE SANTE ;
  ADMINISTRATIF -> ADMINISTRATIF / CADRE SANTE ; AUTRE PROFESSIONNEL DE LA SANTE -> AUTRES PROFESSIONNELS DE LA SANTE.
  BRANCHE_SANTE_INCONNUE est réservé aux métiers vagues (NC, SANTE, AGENT, ASSISTANT...) ou aux filières non identifiables.
- N'invente aucune branche. Une réponse est obligatoire pour chaque ligne.

CAS PARTICULIERS (issus de la relecture manuelle) :
- AS EHPAD et AS DE NUIT : « AS » signifie aide-soignant -> AIDE SOIGNANT (et non AGENT DE SERVICE ASH).
- ASSISTANT ADMINISTRATIF avec un profil professionnel de santé : fonction administrative -> ADMINISTRATIF / CADRE SANTE,
  comme AGENT ADMINISTRATIF et ADJOINT ADMINISTRATIF.
- EDUCATEUR SPECIALISE : métier médico-social explicite -> SERVICE MEDICO SOCIAL, y compris avec un statut étudiant,
  un profil étudiant en santé ou un profil non pris en charge.
- Métiers génériques mais explicites : AGENT -> AGENT DE SERVICE ASH ; ASSISTANT -> ADMINISTRATIF / CADRE SANTE ;
  ANIMATEUR -> SERVICE MEDICO SOCIAL ; ANALYSTE, DOCTORANT, FORMATEUR, MEDIATEUR, THERAPEUTE -> AUTRES PROFESSIONNELS
  DE LA SANTE. Ne pas les envoyer en BRANCHE_SANTE_INCONNUE : ce sont des métiers connus.

LISTE DES PROFESSIONS DE SANTÉ — RÉFÉRENCE À RESPECTER :
Toute profession citée ci-dessous EST une profession de santé : elle ne peut JAMAIS recevoir NON PRIS EN CHARGE,
même si tu penses qu'elle n'exerce pas un soin (ex. SAPEUR POMPIER, AMBULANCIER, BRANCARDIER, SECRETAIRE MEDICAL).
Si aucune branche précise ne lui correspond, choisis AUTRES PROFESSIONNELS DE LA SANTE.
{liste}

Réponds par UNE ligne par entrée, dans l'ordre et sans rien d'autre.
Recopie EXACTEMENT le métier, le profil et le statut de l'entrée, chacun dans sa colonne :
numéro | métier | profil | statut | NOM EXACT DE LA BRANCHE | raison en 12 mots maximum

Chaque numéro doit apparaître exactement une fois. Aucun autre texte.

Entrées (numéro | MÉTIER | PROFIL | STATUT) :
{lot}"""

def _juger_mps(cles):
    """Un appel reasoning high pour un lot de clés -> {clé: (branche, raison)} (réponses valides seulement).

    Le modèle doit recopier le métier, le profil et le statut. Une ligne n'est acceptée que si son numéro
    ET la clé recopiée correspondent à l'entrée envoyée. Sans cette vérification, une ligne sautée,
    dupliquée ou décalée par le modèle était attribuée à la mauvaise combinaison : tout le reste du lot
    glissait d'un cran, puis l'erreur était figée dans corresp_metierxprofilxstatut.json."""
    texte = "\n".join(f"{i} | {m} | {p} | {s}" for i, (m, p, s) in enumerate(cles, 1))
    rep = appeler(PROMPT_MPS.format(branches=liste_mps, precisions=PRECISIONS, liste=LISTE_PROFESSIONS_SANTE, lot=texte),
                  effort=EFFORT_B)
    res, vus = {}, set()
    for ligne in rep.splitlines():
        parts = [x.strip() for x in ligne.split("|", 5)]
        if len(parts) < 6 or not parts[0].isdigit():
            continue
        i = int(parts[0])
        if not (1 <= i <= len(cles)) or i in vus:
            continue
        attendu = cles[i - 1]
        m, p, s, nom_branche, raison = parts[1], parts[2], parts[3], parts[4], parts[5]
        if tuple(_cle_n(x) for x in (m, p, s)) != tuple(_cle_n(x) for x in attendu):
            continue                                   # clé recopiée ≠ entrée : ligne rejetée
        b = noms_mps.get(_cle_n(nom_branche))
        if not b:
            continue                                   # branche inconnue : ligne rejetée
        vus.add(i)
        res[attendu] = (b, raison)
    return res

def appliquer_branches_statut(df, col_m="Métier", col_b="Branche professionnelle", col_profil=COL_PROFIL,
                              col_statut=COL_STATUT, chunk=10, workers=4, max_nouvelles=None):
    """Branche de chaque ligne d'après (métier, profil, statut). Une combinaison jamais vue est jugée en reasoning high
    puis enregistrée dans corresp_metierxprofilxstatut.json (sauvegarde après chaque lot) ; une combinaison connue est reprise
    de la mémoire sans appel. Échec / Albert indisponible : l'ancienne branche de la ligne reste inchangée, rien n'est enregistré
    (ré-essayé au prochain run). max_nouvelles limite le nombre de combinaisons inconnues jugées : les autres gardent leur
    branche actuelle (None = pas de limite, 0 = aucune nouvelle combinaison)."""
    mem = _lire_mps()
    cles = pd.Series([cle_mps(m, p, s) for m, p, s in zip(df[col_m], df[col_profil], df[col_statut])], index=df.index)
    uniques = list(dict.fromkeys(cles))
    sep = lambda k: SEP.join(k)
    inconnues = sorted(k for k in uniques if sep(k) not in mem)
    a_juger = inconnues
    if max_nouvelles is not None and len(a_juger) > max_nouvelles:
        print(f"  limite : {max_nouvelles} nouvelle(s) combinaison(s) jugée(s) sur {len(inconnues)} ; "
              f"{len(inconnues) - max_nouvelles} gardent leur branche actuelle")
        a_juger = a_juger[:max_nouvelles]
    print(f"Branches (métier x profil x statut) : {len(uniques)} combinaisons uniques : "
          f"{len(uniques) - len(inconnues)} en mémoire, {len(inconnues)} inconnues, "
          f"{len(a_juger)} jugée(s) en reasoning {EFFORT_B}")
    hors_sante = [k for k in uniques
                  if _branche_secours(k[0], mem.get(sep(k), {}).get("branche", ""))]
    if hors_sante:
        print(f"  ATTENTION : {len(hors_sante)} profession(s) de la liste de référence classée(s) hors santé en mémoire, "
              f"branche imposée à la sortie : {[sep(k) for k in hors_sante[:5]]}")
    for k in uniques:
        if sep(k) in mem:
            journal_mps.append((*k, mem[sep(k)]["branche"], "mémoire", mem[sep(k)].get("raison", "")))

    etat = {"faites": 0}
    debut, echecs = time.time(), []

    def traiter(lot):
        try:
            res = _juger_mps(lot)
            manquantes = [k for k in lot if k not in res]
            if manquantes:
                print(f"  lot incomplet ou ambigu : {len(res)}/{len(lot)} lignes valides, "
                      f"{len(manquantes)} rejugée(s) individuellement", flush=True)
            for k in manquantes:                                   # 2e chance : une combinaison à la fois
                res.update(_juger_mps([k]))
        except Indisponible:
            print("  Albert indisponible : lot laissé inchangé", flush=True)
            res = {}
        with verrou_mps:
            for k in lot:
                if k in res:
                    b, raison = res[k]
                    imposee = _branche_imposee(k[0]) or _branche_secours(k[0], b)
                    if imposee and _cle_n(b) != _cle_n(imposee):
                        raison = f"{raison} Profession de la liste de référence -> {imposee}."
                        b = imposee
                    mem[sep(k)] = {"branche": b, "raison": raison, "date": time.strftime("%Y-%m-%d %H:%M")}
                    journal_mps.append((*k, b, "jugé (high)", raison))
                else:
                    echecs.append(k)
                    journal_mps.append((*k, "", "ÉCHEC (branche inchangée)", ""))
            _sauver_mps(mem)
            etat["faites"] += len(lot)
            print(f"  {etat['faites']}/{len(a_juger)} combinaisons jugées ({time.time() - debut:.0f}s)", flush=True)

    lots = [a_juger[d:d + chunk] for d in range(0, len(a_juger), chunk)]
    with ThreadPoolExecutor(workers) as ex:
        list(ex.map(traiter, lots))
    if echecs:
        print(f"  {len(echecs)} combinaison(s) non traitée(s), branche inchangée : {echecs[:20]}")
    nb_inc = sum(1 for k in uniques if mem.get(sep(k), {}).get("branche") == BRANCHE_SANTE_INCONNUE)
    print(f"  dont {nb_inc} combinaison(s) en {BRANCHE_SANTE_INCONNUE}")

    def branche_finale(k, old):
        b = mem[sep(k)]["branche"] if sep(k) in mem else old
        return _branche_imposee(k[0]) or _branche_secours(k[0], b) or b

    return pd.Series([branche_finale(k, old) for k, old in zip(cles, df[col_b])], index=df.index)

def tableau_mps(df):
    """Résumé enregistrable : une ligne par combinaison de la mémoire présente dans les données, avec nb_lignes."""
    colonnes = ["métier", "profil", "statut", "branche", "raison", "nb_lignes"]
    mem = _lire_mps()
    cles = pd.Series([cle_mps(m, p, s) for m, p, s in zip(df["Métier"], df[COL_PROFIL], df[COL_STATUT])])
    nb = cles.value_counts()
    lignes = [{"métier": k[0], "profil": k[1], "statut": k[2], "branche": mem[SEP.join(k)]["branche"],
               "raison": mem[SEP.join(k)].get("raison", ""), "nb_lignes": int(n)}
              for k, n in nb.items() if SEP.join(k) in mem]
    return pd.DataFrame(lignes, columns=colonnes).sort_values("nb_lignes", ascending=False)


### 4.Profil d'après MÉTIER x BRANCHE x STATUT (à coller AVANT le bloc « MAIN », après tableau_mps)
# Mémoire : corresp_profil_metierxbranchexstatut.json   clé "métier||branche||statut" -> {"profil", "raison", "date"}

FICHIER_PBS = "corresp_profil_metierxbranchexstatut.json"
verrou_pbs = threading.Lock()
journal_pbs = []                                       # (métier, branche, statut, profil, source, raison)
BRANCHES_HORS_SANTE_PBS = {_cle_n("NON PRIS EN CHARGE"), _cle_n("JOURNALISTE")}
noms_profils = {_cle_n(p): p for p in PROFILS}
liste_profils = "\n".join(f"- {p}" for p in PROFILS)


def cle_pbs(metier, branche, statut):
    """(métier, branche, statut) ; vide / NAN / NON RENSEIGNE -> NC."""
    def v(x):
        return NC if x is None or pd.isna(x) or str(x).strip().upper() in {"", "NAN", "NON RENSEIGNE"} else str(x).strip()
    return (v(metier), v(branche), v(statut))


def _lire_pbs():
    try:
        with open(FICHIER_PBS, encoding="utf-8") as f:
            brut = json.load(f)
    except Exception:
        return {}
    return {k: x for k, x in brut.items() if isinstance(x, dict) and _cle_n(x.get("profil", "")) in noms_profils}


def _sauver_pbs(mem):
    """Écriture atomique, à appeler sous verrou_pbs."""
    tmp = FICHIER_PBS + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(mem, f, ensure_ascii=False, indent=1, sort_keys=True)
    os.replace(tmp, FICHIER_PBS)


STATUTS_ETUDIANT_PBS = {_cle_n("ETUDIANT"), _cle_n("ETUDIANT EN SANTE")}
STATUTS_NPEC_PBS = {_cle_n("NON PRIS EN CHARGE"), _cle_n("ETUDIANT HORS SANTE")}
_RE_METIER_FORMATION = re.compile(r"^(ETUDIANT|ETUDIANTE|ELEVE|INTERNE|EXTERNE)\b")


def profil_par_regle(metier, branche, statut):
    """Profil imposé par le code (None = laissé au jugement du modèle). Ces règles priment sur la mémoire JSON, ce qui
    corrige aussi d'anciennes décisions incohérentes. Ordre de priorité :
    1. statut NON PRIS EN CHARGE ou ETUDIANT HORS SANTE                    -> NON PRIS EN CHARGE
       (le même statut recevait des profils différents : ADMINISTRATIF CADRE DE SANTE -> PROFESSIONNEL, INFIRMIER -> NPEC)
    2. branche NON PRIS EN CHARGE / JOURNALISTE (sauf profession de la liste de référence) -> NON PRIS EN CHARGE
    3. statut ETUDIANT ou ETUDIANT EN SANTE (branche de santé)              -> ETUDIANT EN SANTE
    4. métier qui commence par ETUDIANT / ELEVE / INTERNE / EXTERNE (branche de santé) -> ETUDIANT EN SANTE
       (INTERNE avec statut SALARIE était classé PROFESSIONNEL alors que INTERNE MEDECINE l'était en ETUDIANT)
    Retourne (profil, raison) ou None."""
    sc, bc = _cle_n(statut), _cle_n(branche)
    if sc in STATUTS_NPEC_PBS:
        return PROFIL_NPEC, f"règle : statut {statut} -> non pris en charge"
    if bc in BRANCHES_HORS_SANTE_PBS and not _branche_reference(metier):
        return PROFIL_NPEC, f"règle : branche {branche} sans lien avec la santé"
    if sc in STATUTS_ETUDIANT_PBS:
        return PROFIL_ETUDIANT, f"règle : statut {statut} avec branche de santé -> étudiant en santé"
    if _RE_METIER_FORMATION.match(_cle_n(metier)):
        return PROFIL_ETUDIANT, f"règle : métier {metier} = personne en formation, branche de santé"
    return None


PROMPT_PBS = """Voici les PROFILS possibles pour une personne qui contacte un service d'aide aux professionnels de santé
(réponds par le NOM EXACT d'un de ces profils) :
{profils}

Pour chaque ligne ci-dessous, tu connais le MÉTIER, la BRANCHE professionnelle (déjà déterminée) et le STATUT de l'appelant.
Détermine son profil.

RÈGLES :
- PROFESSIONNEL DE SANTE : la personne exerce (ou a exercé, si retraitée) un métier lié à la santé, au soin, au paramédical,
  à la pharmacie, au médico-social, au social, à la petite enfance, au vétérinaire ou à une fonction administrative,
  logistique ou technique de la santé, et n'est PAS en formation.
- ETUDIANT EN SANTE : la personne est EN FORMATION (étudiant, élève, interne, externe, apprenti, stagiaire en formation, ou
  toute formulation équivalente, fautes et abréviations comprises) dans une filière de santé ou liée à la santé.
  Le statut est l'indice principal pour savoir si la personne est en formation.
- NON PRIS EN CHARGE : la personne n'a aucun lien avec la santé (branche NON PRIS EN CHARGE ou JOURNALISTE, métier sans lien avec
  la santé), ou n'a pas de métier (SANS EMPLOI, DEMANDEUR D'EMPLOI, SANS PROFESSION, GRAND PUBLIC), ou est étudiante hors santé.
- La BRANCHE est l'indice principal du lien avec la santé : une branche de santé (MEDECIN, INFIRMIER, SERVICE MEDICO SOCIAL,
  AUTRES PROFESSIONNELS DE LA SANTE, BRANCHE_SANTE_INCONNUE...) donne ETUDIANT EN SANTE ou PROFESSIONNEL DE SANTE selon le statut.
  Un statut SALARIE, LIBERAL, RETRAITE ou NC avec une branche de santé donne PROFESSIONNEL DE SANTE.
- Branche NON PRIS EN CHARGE ou JOURNALISTE : NON PRIS EN CHARGE, sauf si le MÉTIER est explicitement une profession de la
  liste ci-dessous (alors profil de santé selon le statut).
- Un statut d'étudiant avec une branche hors santé : NON PRIS EN CHARGE.
- Statut ETUDIANT HORS SANTE ou statut NON PRIS EN CHARGE : toujours NON PRIS EN CHARGE, quelle que soit la branche.
- Statut ETUDIANT ou ETUDIANT EN SANTE avec une branche de santé : toujours ETUDIANT EN SANTE.
- Un métier qui désigne une personne en formation (ETUDIANT, ELEVE, INTERNE, EXTERNE...) avec une branche de santé :
  ETUDIANT EN SANTE, même si le statut est SALARIE.
- Ne déduis rien qui ne soit pas dans le métier, la branche ou le statut.

LISTE DES PROFESSIONS DE SANTÉ (référence) :
{liste}

Réponds par UNE ligne par entrée, dans l'ordre et sans rien d'autre.
Recopie EXACTEMENT le métier, la branche et le statut de l'entrée, chacun dans sa colonne :
numéro | métier | branche | statut | NOM EXACT DU PROFIL | raison en 12 mots maximum

Chaque numéro doit apparaître exactement une fois. Aucun autre texte.

Entrées (numéro | MÉTIER | BRANCHE | STATUT) :
{lot}"""


def _juger_pbs(cles):
    """Un appel reasoning high pour un lot de clés -> {clé: (profil, raison)}.
    Une ligne n'est acceptée que si son numéro ET la clé recopiée correspondent à l'entrée envoyée."""
    texte = "\n".join(f"{i} | {m} | {b} | {s}" for i, (m, b, s) in enumerate(cles, 1))
    rep = appeler(PROMPT_PBS.format(profils=liste_profils, liste=LISTE_PROFESSIONS_SANTE, lot=texte), effort=EFFORT_B)
    res, vus = {}, set()
    for ligne in rep.splitlines():
        parts = [x.strip() for x in ligne.split("|", 5)]
        if len(parts) < 6 or not parts[0].isdigit():
            continue
        i = int(parts[0])
        if not (1 <= i <= len(cles)) or i in vus:
            continue
        attendu = cles[i - 1]
        if tuple(_cle_n(x) for x in parts[1:4]) != tuple(_cle_n(x) for x in attendu):
            continue                                   # clé recopiée ≠ entrée : ligne rejetée
        p = noms_profils.get(_cle_n(parts[4]))
        if not p:
            continue                                   # profil inconnu : ligne rejetée
        vus.add(i)
        res[attendu] = (p, parts[5])
    return res


def appliquer_profil_apres_branche(df, col_m="Métier", col_b="Branche professionnelle", col_profil=COL_PROFIL,
                                   col_statut=COL_STATUT, chunk=10, workers=4, max_nouvelles=None):
    """Profil de chaque ligne d'après (métier, branche, statut), à appeler APRÈS le calcul de la branche.
    - règles du code (profil_par_regle) : statuts NON PRIS EN CHARGE / ETUDIANT HORS SANTE / ETUDIANT, branche hors santé,
      métier en formation -> décidé sans appel, et prioritaire sur la mémoire
    - combinaison jamais vue : jugée en reasoning high, enregistrée dans corresp_profil_metierxbranchexstatut.json
      (sauvegarde après chaque lot) ; combinaison connue : reprise de la mémoire, sans appel
    - échec / Albert indisponible : le profil actuel de la ligne reste inchangé, rien n'est enregistré (ré-essayé au prochain run)"""
    mem = _lire_pbs()
    cles = pd.Series([cle_pbs(m, b, s) for m, b, s in zip(df[col_m], df[col_b], df[col_statut])], index=df.index)
    uniques = list(dict.fromkeys(cles))
    sep = lambda k: SEP.join(k)

    def par_le_code(k):
        return profil_par_regle(*k)

    # La mémoire peut contenir d'anciennes décisions contraires aux règles : elles sont corrigées et resauvegardées.
    corriges = []
    for k in uniques:
        r = par_le_code(k)
        if r and sep(k) in mem and _cle_n(mem[sep(k)]["profil"]) != _cle_n(r[0]):
            corriges.append((*k, mem[sep(k)]["profil"], r[0]))
            mem[sep(k)] = {"profil": r[0], "raison": r[1] + " (ancienne décision corrigée)",
                           "date": time.strftime("%Y-%m-%d %H:%M")}
    if corriges:
        with verrou_pbs:
            _sauver_pbs(mem)
        print(f"  {len(corriges)} ancienne(s) décision(s) de la mémoire corrigée(s) par les règles : {corriges[:10]}")

    inconnues = sorted(k for k in uniques if sep(k) not in mem and not par_le_code(k))
    a_juger = inconnues if max_nouvelles is None else inconnues[:max_nouvelles]
    print(f"Profils (métier x branche x statut) : {len(uniques)} combinaisons uniques : "
          f"{sum(1 for k in uniques if par_le_code(k))} décidées par le code, "
          f"{sum(sep(k) in mem for k in uniques)} en mémoire, {len(inconnues)} inconnues, "
          f"{len(a_juger)} jugée(s) en reasoning {EFFORT_B}")
    for k in uniques:
        if par_le_code(k):
            journal_pbs.append((*k, par_le_code(k)[0], "règle (code)", par_le_code(k)[1]))
        elif sep(k) in mem:
            journal_pbs.append((*k, mem[sep(k)]["profil"], "mémoire", mem[sep(k)].get("raison", "")))

    etat, debut, echecs = {"faites": 0}, time.time(), []

    def traiter(lot):
        try:
            res = _juger_pbs(lot)
            manquantes = [k for k in lot if k not in res]
            if manquantes:
                print(f"  lot incomplet : {len(res)}/{len(lot)} valides, {len(manquantes)} rejugée(s) individuellement", flush=True)
            for k in manquantes:
                res.update(_juger_pbs([k]))
        except Indisponible:
            print("  Albert indisponible : lot laissé inchangé", flush=True)
            res = {}
        with verrou_pbs:
            for k in lot:
                if k in res:
                    p, raison = res[k]
                    mem[sep(k)] = {"profil": p, "raison": raison, "date": time.strftime("%Y-%m-%d %H:%M")}
                    journal_pbs.append((*k, p, "jugé (high)", raison))
                else:
                    echecs.append(k)
                    journal_pbs.append((*k, "", "ÉCHEC (profil inchangé)", ""))
            _sauver_pbs(mem)
            etat["faites"] += len(lot)
            print(f"  {etat['faites']}/{len(a_juger)} combinaisons jugées ({time.time() - debut:.0f}s)", flush=True)

    lots = [a_juger[d:d + chunk] for d in range(0, len(a_juger), chunk)]
    with ThreadPoolExecutor(workers) as ex:
        list(ex.map(traiter, lots))
    if echecs:
        print(f"  {len(echecs)} combinaison(s) non traitée(s), profil inchangé : {echecs[:20]}")

    def profil_final(k, old):
        r = par_le_code(k)
        if r:                                          # les règles priment toujours sur la mémoire
            return r[0]
        if sep(k) in mem:
            return noms_profils[_cle_n(mem[sep(k)]["profil"])]
        return old

    resultat = pd.Series([profil_final(k, old) for k, old in zip(cles, df[col_profil])], index=df.index)
    print(resultat.value_counts(dropna=False).to_string())
    return resultat


# =====================================================================================================
# MAIN
# Le profil est modifié à l'étape 5 (AP-HP), puis à l'étape 7, après la branche (appliquer_profil_apres_branche).
# =====================================================================================================
MODIFIER_PROFIL = False


class Tee:
    """Tout ce qui s'affiche dans la console est aussi écrit dans le fichier de log."""
    def __init__(self, chemin):
        self.f = open(chemin, "w", encoding="utf-8")
        self.out = sys.stdout
    def write(self, s):
        self.out.write(s)
        self.f.write(s)
        self.f.flush()
    def flush(self):
        self.out.flush()
        self.f.flush()


def ecrire_excel(feuilles, chemin):
    """Écrit {nom_feuille: DataFrame} dans un .xlsx (atomique). Fichier ouvert dans Excel : écrit dans un fichier horodaté,
    rien n'est jamais perdu. Retourne le chemin réellement écrit."""
    def ecrire(c):
        tmp = c.replace(".xlsx", "_tmp.xlsx")
        with pd.ExcelWriter(tmp) as xl:
            for nom, d in feuilles.items():
                d.to_excel(xl, sheet_name=nom[:31], index=False)
        os.replace(tmp, c)
    try:
        ecrire(chemin)
        return chemin
    except Exception as ex:
        alt = chemin.replace(".xlsx", time.strftime("_%Y%m%d_%H%M%S.xlsx"))
        print(f"  !!! ÉCRITURE DE {chemin} ÉCHOUÉE ({ex.__class__.__name__}) : fichier ouvert dans Excel ? Écrit dans {alt}")
        ecrire(alt)
        return alt

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Transforme du fichier via le tuto")
    parser.add_argument("fichier_excel", help="Chemin du fichier XLSX à traiter")
    parser.add_argument("--sortie", default=None, help="Fichier XLSX de sortie (défaut : <entrée>_transforme.xlsx)")
    parser.add_argument("--max-nouvelles-mps", type=int, default=None,
                        help="Nombre maximum de nouvelles combinaisons métier x profil x statut à juger. "
                             "0 = aucune ; les combinaisons non jugées gardent leur branche actuelle.")
    args = parser.parse_args()

    base_nom = os.path.splitext(args.fichier_excel)[0]
    sortie = args.sortie or base_nom + "_transforme.xlsx"
    sys.stdout = Tee(base_nom + "_log.txt")           # LOG COMPLET de la console
    print(f"=== Run du {time.strftime('%Y-%m-%d %H:%M:%S')} : {args.fichier_excel} ===")

    df = pd.read_excel(
        args.fichier_excel,
        converters={'Date': lambda x: pd.to_datetime(x, format='%d/%m/%Y', errors='coerce')},
    )
    df["Date"] = pd.to_datetime(df["Date"], errors="coerce")
    print(f"{len(df)} lignes lues")

    # Etape 5 (seule modification du profil avant la branche)
    df.loc[(df["Profil de l'appelant"] == "AP-HP") & (df["Statut de l'appelant"] == "ETUDIANT EN SANTE"), "Profil de l'appelant"] = "ETUDIANT EN SANTE"
    df.loc[(df["Profil de l'appelant"] == "AP-HP") & (df["Statut de l'appelant"] == "NC"), "Profil de l'appelant"] = "NON PRIS EN CHARGE"
    df.loc[(df["Profil de l'appelant"] == "AP-HP") & (df["Statut de l'appelant"].isin(["SALARIE", "LIBERAL", "RETRAITE"])), "Profil de l'appelant"] = "PROFESSIONNEL DE SANTE"

    # Etape 4
    df.loc[df["Orientation conseillée"] == "Psychologue en face à face Réseau SPS",
           "Nom du spécialiste conseillée"] = "Psychologue SPS"
    df.loc[df["Orientation conseillée"] == "Psychologue en face à face Réseau SPS",
           "Orientation conseillée"] = "Psychologue en face à face"
    df.loc[df["Statut de l'appelant"] == "NON PRIS EN CHARGE", "Statut Code"] = "NC"

    # Etape 3 : harmonisation des colonnes (la branche est recalculée à l'étape 6)
    for col in ["Motif", "Sexe", "Orientation conseillée", "Métier", "Branche professionnelle"]:
        df[col] = associer_colonne(df[col], col) 
    df["Métier"] = df["Métier"].apply(lambda x: "NC" if (x == "NON RENSEIGNE") else x)

    # Etape 6 : branche d'après (métier, profil, statut) ; décisions dans corresp_metierxprofilxstatut.json
    df["Branche professionnelle"] = appliquer_branches_statut(df, max_nouvelles=args.max_nouvelles_mps)
    # Uniformise les libellés hérités quand ils désignent déjà une branche autorisée :
    # AUTRES PROFESSIONNEL DE LA SANTE -> AUTRES PROFESSIONNELS DE LA SANTE, SAGE-FEMME -> SAGE FEMME,
    # ADMINISTRATIF/CADRE SANTE -> ADMINISTRATIF / CADRE SANTE, etc.
    df["Branche professionnelle"] = df["Branche professionnelle"].map(
        lambda b: noms_mps.get(_cle_n(b), b) if pd.notna(b) and str(b).strip() else b
    )
    # --- Enregistrement de TOUT ---
    dec_branche = pd.DataFrame(journal_mps, columns=["metier", "profil", "statut", "branche", "source", "raison"])
    resume_mps = tableau_mps(df)

    # Etape 7 : profil d'après (métier, branche, statut), juste après la branche ; décisions dans corresp_profil_metierxbranchexstatut.json
    # (placé après tableau_mps pour que ce résumé utilise encore le profil d'origine, clé de la mémoire des branches)
    df[COL_PROFIL] = appliquer_profil_apres_branche(df, max_nouvelles=args.max_nouvelles_mps)
    dec_profil = pd.DataFrame(journal_pbs, columns=["metier", "branche", "statut", "profil", "source", "raison"])

    df = df.sort_values(by=["Date", "Heure"], ascending=[False, False])
    df.columns = ["PROFIL APPELANT" if name_col == "Profil de l'appelant"
                  else ("BRANCHE PRO" if name_col == "Branche professionnelle" else name_col)
                  for name_col in df.columns]
    #df = df.drop(columns=["Statut de l'appelant"])

    chemin_final = ecrire_excel({"donnees": df}, sortie)
    feuilles_suivi = {"decisions_branche": dec_branche, "combinaisons_mps": resume_mps, "decisions_profil": dec_profil}
    chemin_suivi = ecrire_excel(feuilles_suivi, base_nom + "_suivi.xlsx")

    print(f"\n=== Enregistré ===")
    print(f"  données finales        : {chemin_final} ({len(df)} lignes)")
    print(f"  suivi du run           : {chemin_suivi} ({', '.join(feuilles_suivi)})")
    print(f"  mémoire métier x profil x statut : {FICHIER_MPS}")
    print(f"  mémoire profil (métier x branche x statut) : {FICHIER_PBS}")
    print(f"  correspondance colonnes: correspondance_colonnes.xlsx")
    print(f"  log de la console      : {base_nom}_log.txt")
    print(df.head(20))