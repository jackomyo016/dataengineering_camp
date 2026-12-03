"""
SCRIPT 2/3 : étape 6, branche professionnelle d'après (MÉTIER, PROFIL, STATUT)

Le profil n'est PAS modifié ici. La branche de chaque ligne vient d'abord du dictionnaire métier -> branche
(corresp_metier_branche.json) quand sa valeur est unique ; sinon elle est jugée par Albert (reasoning high) pour chaque
combinaison inconnue, mémorisée dans corresp_metierxprofilxstatut.json. La liste de référence des professions de santé
empêche qu'une profession de santé soit classée hors santé, et une branche d'origine liée à la santé n'est jamais
remplacée par NON PRIS EN CHARGE.

ENTRÉE  : <...>_etape1.xlsx produit par le script 1 (feuille « donnees »)
SORTIES (nécessaires pour la suite) :
  - <entrée sans _etape1>_etape2.xlsx    -> ENTRÉE du script 3 (feuille « donnees », colonne « Branche professionnelle » recalculée)
  - corresp_metierxprofilxstatut.json    -> mémoire des décisions du modèle (relue à chaque run)
  - affectations_metier_branche.json     -> récapitulatif de toutes les affectations finales (dictionnaire + mémoire + modèle)
  - cache_albert.json                    -> cache des réponses Albert
  - <base>_suivi_branche.xlsx            -> suivi : decisions_branche, combinaisons_mps (informatif, non requis ensuite)
  - <base>_log_etape2.txt                -> log de la console
Prérequis : fichier .env avec ALBERT_KEY_KARIM=...
"""

import os, re, json, time, hashlib, threading, sys, argparse, unicodedata, difflib
from concurrent.futures import ThreadPoolExecutor
import requests
import pandas as pd
from dotenv import load_dotenv

load_dotenv()

API_KEY = os.environ.get("ALBERT_KEY_KARIM", "")
URL = "https://albert.api.etalab.gouv.fr/v1/chat/completions"
MODELE = "openai/gpt-oss-120b"
HEADERS = {"accept": "application/json", "Authorization": f"Bearer {API_KEY}"}

CACHE = "cache_albert.json"
appels = 0
avec_reasoning = [True]
verrou_cache = threading.Lock()

NC = "NC"
EFFORT_B = "high"
SEP = "||"
COL_PROFIL = "Profil de l'appelant"
COL_STATUT = "Statut de l'appelant"

# Repli utilisé seulement si les titres numérotés de PRECISIONS ne sont pas reconnus
BRANCHES = ['AUTRES PROFESSIONNELS DE LA SANTE', 'MEDECIN', 'INFIRMIER', 'ADMINISTRATIF / CADRE SANTE',
            'NON PRIS EN CHARGE', 'AGENT DE SERVICE ASH', 'KINE', 'SERVICE MEDICO SOCIAL', 'AIDE SOIGNANT',
            'ORTHOPHONISTE', 'PHARMACIEN', 'PSYCHOLOGUE', 'NC', 'SAGE FEMME', 'VETERINAIRE', 'DENTISTE',
            'AUTRES PROFESSIONNEL DE LA SANTE', 'JOURNALISTE']

# Profils (nécessaires pour normaliser la colonne profil dans la clé de mémoire)
PROFIL_SANTE = "PROFESSIONNEL DE SANTE"
PROFIL_ETUDIANT = "ETUDIANT EN SANTE"
PROFIL_NPEC = "NON PRIS EN CHARGE"
PROFILS = [PROFIL_ETUDIANT, PROFIL_SANTE, PROFIL_NPEC]


cache = json.load(open(CACHE, encoding="utf-8")) if os.path.exists(CACHE) else {}


class Indisponible(Exception):
    pass


def appeler(prompt, tentatives=5, effort="medium"):
    global appels
    cle = hashlib.sha1((MODELE + prompt).encode("utf-8")).hexdigest()
    if cle in cache:
        return cache[cle]
    if not API_KEY:
        raise SystemExit("ALBERT_KEY_KARIM absente : ajoute ALBERT_KEY_KARIM=... dans le fichier .env")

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
                with verrou_cache:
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
            avec_reasoning[0] = False
            continue
        if r.status_code in (401, 403):
            raise SystemExit("Clé ALBERT_KEY_KARIM invalide ou droits insuffisants.")
        if r.status_code == 404:
            raise SystemExit(f"Modèle introuvable : {MODELE}. Voir la liste via GET /v1/models.")
        if r.status_code == 429:
            time.sleep(float(r.headers.get("Retry-After", 10 * (t + 1))))
        else:
            time.sleep(5 * 2 ** t)

    raise Indisponible("Albert indisponible après plusieurs tentatives")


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


### Normalisations

def _cle_profil(s):
    """Forme comparable : majuscules, sans accents ni ponctuation."""
    s = unicodedata.normalize("NFD", str(s).upper())
    s = "".join(c for c in s if unicodedata.category(c) != "Mn")
    return re.sub(r"[^A-Z0-9]+", " ", s).strip()

CATEGORIES_PROFIL = {_cle_profil(p): p for p in PROFILS}
CATEGORIES_PROFIL["NON PRISE EN CHARGE"] = PROFIL_NPEC

def norm_profil(x):
    """Profil sous une forme stable pour la clé de mémoire : vide -> NC ; une des 3 catégories -> sa forme canonique ;
    sinon la valeur telle quelle (espaces retirés)."""
    if x is None or pd.isna(x) or not str(x).strip():
        return NC
    k = _cle_profil(x)
    if k in CATEGORIES_PROFIL:
        return CATEGORIES_PROFIL[k]
    return str(x).strip()


### Branche d'après MÉTIER x PROFIL x STATUT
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
if len(BRANCHES_MPS) < 10:
    BRANCHES_MPS = [b for b in dict.fromkeys(BRANCHES) if _cle_n(b) not in {"NC", "JOURNALISTE", "AUTRES PROFESSIONNEL DE LA SANTE"}]
CHOIX_MPS = BRANCHES_MPS + [BRANCHE_SANTE_INCONNUE]
noms_mps = {_cle_n(b): b for b in CHOIX_MPS}
liste_mps = "\n".join(f"- {b}" for b in CHOIX_MPS)
print(f"{len(CHOIX_MPS)} branches possibles (métier x profil x statut) : {CHOIX_MPS}")

# Dictionnaire métier -> branche (corresp_metier_branche.json). Prioritaire sur la mémoire
# métier x profil x statut quand la valeur est unique ; les valeurs multiples restent ambiguës.
FICHIER_METIER_BRANCHE = "corresp_metier_branche.json"

def _charger_metier_branche():
    try:
        with open(FICHIER_METIER_BRANCHE, encoding="utf-8") as f:
            brut = json.load(f)
    except Exception:
        print(f"  (dictionnaire {FICHIER_METIER_BRANCHE} absent ou illisible : repli sur métier x profil x statut)")
        return {}, set()
    uniques, ambigus = {}, set()
    for nom, valeur in brut.items():
        cle = _cle_n(nom)
        if not cle:
            continue
        if isinstance(valeur, str):
            valeurs = [valeur]
        elif isinstance(valeur, list) and len(valeur) == 1:
            valeurs = valeur
        else:
            ambigus.add(cle)
            continue
        b = noms_mps.get(_cle_n(valeurs[0]))
        if b:
            uniques[cle] = b
        else:
            ambigus.add(cle)
    print(f"Dictionnaire métier -> branche : {len(uniques)} valeur(s) unique(s), "
          f"{len(ambigus)} ambiguë(s) ou invalide(s) ignorée(s)")
    return uniques, ambigus

METIER_BRANCHE_UNIQUE, METIER_BRANCHE_AMBIGU = _charger_metier_branche()

# --- Liste de référence des professions de santé : jamais classées hors santé ---
PROFESSIONS_SANTE_REFERENCE = {
    "chirurgien-dentiste": "DENTISTE",
    "medecin": "MEDECIN",
    "pharmacien": "PHARMACIEN",
    "preparateur en pharmacie": "AUTRES PROFESSIONNELS DE LA SANTE",
    "physicien medical": "AUTRES PROFESSIONNELS DE LA SANTE",
    "sage-femme": "SAGE FEMME",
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
    "auxiliaire veterinaire": "AUTRES PROFESSIONNELS DE LA SANTE",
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
    "nutritionniste": "AUTRES PROFESSIONNELS DE LA SANTE",
    "ostéopathe": "AUTRES PROFESSIONNELS DE LA SANTE",
    "osteopathe animalier": "AUTRES PROFESSIONNELS DE LA SANTE",
    "prothesiste dentaire": "AUTRES PROFESSIONNELS DE LA SANTE",
    "psychologue": "PSYCHOLOGUE",
    "psychotherapeute": "AUTRES PROFESSIONNELS DE LA SANTE",
    "sapeur-pompier": "AUTRES PROFESSIONNELS DE LA SANTE",
    "secretaire medical": "ADMINISTRATIF / CADRE SANTE",
    "technicien de l'intervention sociale et familiale": "SERVICE MEDICO SOCIAL",
    "veterinaire": "VETERINAIRE",
    "visiteur medical": "AUTRES PROFESSIONNELS DE LA SANTE",
    "directeur et coordonnateur de msp et cpts": "ADMINISTRATIF / CADRE SANTE",
    "mediateur en sante": "AUTRES PROFESSIONNELS DE LA SANTE",
    "optometriste": "AUTRES PROFESSIONNELS DE LA SANTE",
    "psychanalyste": "AUTRES PROFESSIONNELS DE LA SANTE",
    "sophrologue": "AUTRES PROFESSIONNELS DE LA SANTE",
}

# Spécialités et libellés fréquents qui relèvent explicitement d'une branche de santé.
SPECIALITES_SANTE_REFERENCE = {
    # Spécialités médicales
    "anesthesiste": "MEDECIN",
    "angiologue": "MEDECIN",
    "cancerologue": "MEDECIN",
    "cardiologue": "MEDECIN",
    "chirurgien": "MEDECIN",
    "dermatologue": "MEDECIN",
    "generaliste": "MEDECIN",
    "geriatre": "MEDECIN",
    "gynecologue": "MEDECIN",
    "pediatre": "MEDECIN",
    "psychiatre": "MEDECIN",
    "radiologue": "MEDECIN",
    "urgentiste": "MEDECIN",
    # Dentaire
    "chirurgie dentaire": "DENTISTE",
    "dentiste": "DENTISTE",
    "implotologue": "DENTISTE",
    "orthodentiste": "DENTISTE",
    "pedo-dentiste": "DENTISTE",
    # Pharmacie
    "pharmatien-toxicologue": "PHARMACIEN",
    "psharmacien": "PHARMACIEN",
    # Soins infirmiers
    "ibode": "INFIRMIER",
    "pericultrice": "INFIRMIER",
    # Libellés paramédicaux fréquents (fautes comprises)
    "asistant dentaire": "AUTRES PROFESSIONNELS DE LA SANTE",
    "auxillaire de puericulture": "AUTRES PROFESSIONNELS DE LA SANTE",
    "auxiliaire puericultrice": "AUTRES PROFESSIONNELS DE LA SANTE",
    "ergoth2rapeute": "AUTRES PROFESSIONNELS DE LA SANTE",
    "kinesitherapie": "KINE",
}
PROFESSIONS_SANTE_REFERENCE.update(SPECIALITES_SANTE_REFERENCE)

_MOTS_VIDES = {"A", "AU", "AUX", "D", "DE", "DES", "DU", "EN", "ET", "L", "LA", "LE", "LES", "POUR", "SUR"}
# Mots qui changent le métier : « ASSISTANT DU MEDECIN » ou « DRH CLINIQUE VETERINAIRE » ne sont pas médecins/vétérinaires.
_MOTS_QUALIFICATIFS = {"ASSISTANT", "ASSISTANTE", "AUXILIAIRE", "CADRE", "CHARGE", "CHEF", "CHEFFE",
                       "CONSULTANT", "COORDINATEUR", "COORDINATRICE", "DELEGUE", "DIRECTEUR", "DIRECTRICE", "DRH",
                       "GESTIONNAIRE", "RESPONSABLE", "SECRETAIRE", "TECHNICIEN", "TECHNICIENNE"}


def _mots_cle(texte):
    """Mots significatifs d'un nom de métier ou d'une entrée de la liste (sans mots vides, pluriels ramenés au singulier)."""
    mots = {w for w in _cle_n(texte).split() if w not in _MOTS_VIDES}
    return {w[:-1] if len(w) >= 4 and w.endswith("S") else w for w in mots}


# Candidats du dictionnaire métier -> branche, préparés pour la recherche de clé ressemblante.
_METIER_BRANCHE_CANDIDATS = [
    (_cle_n(k), b, " ".join(_cle_n(k).replace("_", " ").split()), _mots_cle(k), _mots_cle(k) & _MOTS_QUALIFICATIFS)
    for k, b in METIER_BRANCHE_UNIQUE.items()
]
_cache_metier_branche = {}


_REF_SANTE = sorted(((_mots_cle(p), b) for p, b in PROFESSIONS_SANTE_REFERENCE.items()), key=lambda x: -len(x[0]))
_BRANCHES_HORS_SANTE = {_cle_n(b) for b in ("NON PRIS EN CHARGE", "JOURNALISTE", BRANCHE_SANTE_INCONNUE)}
# Branches réellement sans lien avec la santé : BRANCHE_SANTE_INCONNUE reste, elle, une branche de santé.
_BRANCHES_NON_SANTE = {_cle_n(b) for b in ("NON PRIS EN CHARGE", "JOURNALISTE")}

# Profils qui ne renseignent pas le secteur d'activité : « AUTRES » veut dire « autre / non précisé »,
# jamais « AUTRES PROFESSIONNELS DE LA SANTE ».
PROFILS_SANS_INFO_BRANCHE = {_cle_n("AUTRES")}

# Éléments explicitement liés à la santé, pour encadrer BRANCHE_SANTE_INCONNUE.
PROFILS_SANTE_MPS = {_cle_n("PROFESSIONNEL DE SANTE"), _cle_n("ETUDIANT EN SANTE")}
STATUTS_SANTE_MPS = {_cle_n("ETUDIANT EN SANTE")}

# Libellés d'origine explicitement sans lien avec la santé : à ne jamais conserver comme branche santé.
_BRANCHES_EXPLICITEMENT_HORS_SANTE = {_cle_n(x) for x in (
    "HORS SANTE", "ETUDIANT HORS SANTE", "ETUDIANTE HORS SANTE HORS SANTE",
    "ETUDIANT HORS MEDICAL", "ETUDIANT HORS MEDECINE", "NON SOIGNANT",
    "GRAND PUBLIC", "PARTICULIER", "SANS EMPLOI", "DEMANDEUR D EMPLOI",
    "PERTE EMPLOI", "SANS PROFESSION", "NON ELIGIBLE", "ETUDIANT LYCEE", "LYCEN",
    "JOURNALISTE", "JOURNALISTE EN SANTE",
    "ETUDIANT EN COMMUNICATION", "ETUDIANT EN MANAGEMENT", "ETUDIANT EN MARKETING",
    "ETUDIANT EN RH", "ETUDIANT EN INFORMATIQUE", "ETUDIANT INFORMATIQUE",
    "ETUDIANT EN ANGLAIS", "ETUDIANT EN LANGUES", "ETUDIANT LANGUES ETRANGERES",
    "ETUDIANT EN SCIENCES", "ETUDIANT EN SCIENCES DE L EDUCATION", "ETUDIANT LITTERATURE",
    "ETUDIANT THEATRE", "ETUDIANT DROIT", "ETUDIANTE DROIT", "ETUDIANT ART",
    "ETUDIANT EN ESPACE VERT", "ETUDIANTE PME", "ETUDUANT COMMERCE",
    "ETUDIANTE ARCHITECTURE", "ETUDIANT INGENIEUR", "ETUDIANT UNIVERSITE",
)}

# Alias de libellés d'origine liés à la santé vers une branche canonique.
_ALIAS_BRANCHES_SANTE = {
    # Étudiants / personnes en formation dans une filière de santé
    _cle_n("ETUDIANT SANTE"): BRANCHE_SANTE_INCONNUE,
    _cle_n("ETUDIANT en santé numérique"): BRANCHE_SANTE_INCONNUE,
    _cle_n("ETUDIANT INFIRMIER"): "INFIRMIER",
    _cle_n("ETUDIANT PSYCHOLOGIE"): "PSYCHOLOGUE",
    _cle_n("ETUDIANT MEDECINE"): "MEDECIN",
    _cle_n("ETUDIANT EN KINESITHERAPIE"): "KINE",
    _cle_n("ETUDIANT EN PHARMACIE"): "PHARMACIEN",
    _cle_n("ETUDIANT EN DIETETIQUE"): "AUTRES PROFESSIONNELS DE LA SANTE",
    _cle_n("ETUDIANT EN SANTE"): BRANCHE_SANTE_INCONNUE,
    _cle_n("BTS DIETETIQUE"): "AUTRES PROFESSIONNELS DE LA SANTE",
    _cle_n("RESPONSABLE LABORATOIRE"): "AUTRES PROFESSIONNELS DE LA SANTE",
    _cle_n("ETUDIANT EDUCATEUR SPE"): "SERVICE MEDICO SOCIAL",
    _cle_n("ETDIANT SAGE FEMME"): "SAGE FEMME",
    # Abréviations et libellés génériques
    _cle_n("AS"): "AIDE SOIGNANT",
    _cle_n("AS EN EHPAD"): "AIDE SOIGNANT",
    _cle_n("ASH"): "AGENT DE SERVICE ASH",
    _cle_n("ASH EN EHPAD"): "AGENT DE SERVICE ASH",
    _cle_n("AMP"): "SERVICE MEDICO SOCIAL",
    _cle_n("SANTE"): BRANCHE_SANTE_INCONNUE,
    _cle_n("SOIGNANT"): BRANCHE_SANTE_INCONNUE,
    _cle_n("MEDECINE"): BRANCHE_SANTE_INCONNUE,
    _cle_n("CHU"): BRANCHE_SANTE_INCONNUE,
    _cle_n("PROFESSIONNEL DE SANTE RETRAITE"): BRANCHE_SANTE_INCONNUE,
    _cle_n("KINESITHERAPIE"): "KINE",
    # Administratif / cadre de santé
    _cle_n("CADRE DE SANTE"): "ADMINISTRATIF / CADRE SANTE",
    _cle_n("CADRE INFIRMIER"): "ADMINISTRATIF / CADRE SANTE",
    _cle_n("SECRETAIRE MEDICALE"): "ADMINISTRATIF / CADRE SANTE",
    _cle_n("ASSISTANT MEDICO ADMINISTRATIVE"): "ADMINISTRATIF / CADRE SANTE",
    _cle_n("CHARGE D ASSISTANCE MEDICALE"): "ADMINISTRATIF / CADRE SANTE",
    _cle_n("CADRE CHEF DE SERVICE SOCIAL"): "ADMINISTRATIF / CADRE SANTE",
    # Spécialités médicales
    **{_cle_n(x): "MEDECIN" for x in (
        "ANESTHESISTE", "ANGIOLOGUE", "CANCEROLOGUE", "CARDIOLOGUE", "CHIRURGIEN",
        "DERMATOLOGUE", "GENERALISTE", "GERIATRE", "GYNECOLOGUE", "PEDIATRE",
        "PSYCHIATRE", "RADIOLOGUE", "URGENTISTE", "URGENTISTES REANIMATEUR",
    )},
    # Dentaire
    **{_cle_n(x): "DENTISTE" for x in (
        "CHIRURGIE DENTAIRE", "IMPLOTOLOGUE", "ORTHODENTISTE", "PEDO-DENTISTE",
    )},
    # Pharmacie
    **{_cle_n(x): "PHARMACIEN" for x in ("PHARMATIEN-TOXICOLOGUE", "PSHARMACIEN")},
    # Soins infirmiers
    **{_cle_n(x): "INFIRMIER" for x in ("IBODE", "INFIRMIERE REANIMATION", "PERICULTRICE")},
    # Paramédical / médico-technique
    **{_cle_n(x): "AUTRES PROFESSIONNELS DE LA SANTE" for x in (
        "ART THERAPEUTE", "ERGOTH2RAPEUTE", "MUSICOTHERAPEUTE", "THERAPEUTE FAMILIAL",
        "THERAPEUTE MANUEL", "MANIPULATEUR RADIO", "LABORANTIN", "LABORATOIRE",
        "BIOLOGIE", "BIOLOGISTE", "TECHNICIEN DE LABORATOIRE", "PREPARATEUR EN LABORATOIRE",
        "PREPARATRICE EN PHARMACIE", "ASSISTANT VETERINAIRE", "AIDE VETERINAIRE",
        "AUXILIAIRE PUERICULTRICE", "AUXILLIAIRE DE PUERICULTURE", "ASSISTANT MEDICAL",
        "ASSISTANT DENTAIRE", "ASISTANT DENTAIRE", "BRANCARDIER", "AMBULANCIER",
        "MEDIATEUR DE SANTE", "OSTEOPATHE", "DIETETICIEN", "PSYCHOMOTRICIEN", "SOPHROLOGUE",
    )},
    # Social / médico-social
    **{_cle_n(x): "SERVICE MEDICO SOCIAL" for x in (
        "ASSISTANT SOCIAL", "TRAVAILLEUR SOCIAL", "REFERENT SOCIAL", "AUXILIAIRE DE VIE",
        "AUXILIAIRE DE VIE SCOLAIRE", "EDUCATEUR JEUNES ENFANTS HANDICAPES",
        "ACCOMPAGNANT ENFANTS HANDICAPES", "AIDE EDUCATEUR", "AIDE SPECIALISE",
        "AIDE MEDICO PSYCHOLOGISTE", "ASSISTANT MATERNELLE",
        "EDUCATRICE", "MONITRICE EDUCATRICE", "FONCTION MEDICO SOCIAL", "MEDICO SOCIAL",
        "CHEF SERVICE MEDICO-SOCIAL", "ANIMATEUR EN EHPAD", "SURVEILLANT DE NUIT",
        "SURVEILLANT DE NUIT EN EHPAD", "ESAT", "FAMILLE D ACCUEIL",
    )},
}

# Professions que le modèle a déjà déclassées hors santé alors que la liste les protège : branche imposée, toujours.
PROFESSIONS_SANTE_IMPOSEES = {
    "SAPEUR POMPIER": "AUTRES PROFESSIONNELS DE LA SANTE",
    "SAPEUR POMPIER PROFESSIONNEL": "AUTRES PROFESSIONNELS DE LA SANTE",
}


def _branche_reference(metier):
    """Branche de la liste de référence si le métier nomme explicitement une de ses professions (sinon None)."""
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


def _branche_sante_origine(valeur):
    """Branche canonique si la valeur d'origine est une branche de santé reconnue, sinon None.
    Reconnaît les branches canoniques, les alias santé fréquents (ASH, KINESITHERAPEUTE, ETUDIANT SANTE...), puis la
    liste de référence des professions de santé. Les libellés explicitement hors santé ne sont jamais retenus."""
    if valeur is None or pd.isna(valeur):
        return None
    cle = _cle_n(valeur)
    if cle in _BRANCHES_EXPLICITEMENT_HORS_SANTE or cle in _BRANCHES_NON_SANTE:
        return None
    if cle in _ALIAS_BRANCHES_SANTE:
        return _ALIAS_BRANCHES_SANTE[cle]
    b = noms_mps.get(cle)
    if b:
        return b if _cle_n(b) not in _BRANCHES_NON_SANTE else None
    return _branche_reference(valeur)


def _metier_sante_explicite(valeur):
    """True si la valeur nomme explicitement une profession / filière de santé (référence ou alias reconnu)."""
    if valeur is None or pd.isna(valeur):
        return False
    b = _branche_sante_origine(valeur)
    return b is not None and _cle_n(b) not in _BRANCHES_NON_SANTE


def _element_sante(metier, profil, statut):
    """True si au moins un des trois éléments (métier, profil, statut) est explicitement lié à la santé.
    Un seul suffit : un profil PROFESSIONNEL DE SANTE reste un élément de santé même si le statut est
    ETUDIANT HORS SANTE. BRANCHE_SANTE_INCONNUE n'est interdite que si les trois éléments sont hors santé."""
    return (_metier_sante_explicite(metier)
            or _cle_n(profil) in PROFILS_SANTE_MPS
            or _cle_n(statut) in STATUTS_SANTE_MPS)


def _profil_sans_info_branche(profil):
    """True pour un profil « AUTRES » : autre / non précisé, sans information sur le secteur."""
    return _cle_n(profil) in PROFILS_SANS_INFO_BRANCHE


def branche_metier_reference(metier):
    """Branche issue de corresp_metier_branche.json, sinon None.
    1. correspondance exacte (nom normalisé) à valeur unique ;
    2. clé à valeur unique fortement ressemblante : mêmes mots, ou indice de similarité >= 0,85 avec au moins
       un mot en commun et les mêmes mots qualificatifs (assistant, cadre, directeur...).
    Une valeur multiple, vide ou invalide ne donne jamais de branche : on retombe sur métier x profil x statut.
    Une clé ressemblante ne peut pas déclasser un métier explicitement de santé vers NON PRIS EN CHARGE."""
    cle = _cle_n(metier)
    if cle in _cache_metier_branche:
        return _cache_metier_branche[cle]

    b = METIER_BRANCHE_UNIQUE.get(cle)
    if b:
        _cache_metier_branche[cle] = b
        return b

    b_ex = _branche_sante_origine(metier)
    explicite = b_ex is not None and _cle_n(b_ex) not in _BRANCHES_NON_SANTE
    cm = " ".join(cle.replace("_", " ").split())
    tm = _mots_cle(metier)
    qm = tm & _MOTS_QUALIFICATIFS
    candidats = []
    if cm and tm:
        for kc, bc, ck, tk, qk in _METIER_BRANCHE_CANDIDATS:
            if not tk or qm != qk or not (tm & tk):
                continue
            if explicite and _cle_n(bc) in _BRANCHES_NON_SANTE:
                continue
            ratio = difflib.SequenceMatcher(None, cm, ck).ratio()
            if tm == tk or ratio >= 0.85:
                candidats.append((ratio, kc, bc))
    if not candidats:
        _cache_metier_branche[cle] = None
        return None
    candidats.sort(reverse=True)
    meilleur = candidats[0][0]
    branches_proches = {bc for r, _, bc in candidats if r >= meilleur - 0.03}
    resultat = candidats[0][2] if len(branches_proches) == 1 else None
    _cache_metier_branche[cle] = resultat
    return resultat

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
- Profil « AUTRES » : il signifie « autre profil / non précisé ». Ce n'est JAMAIS « AUTRES PROFESSIONNELS DE LA SANTE » et
  il n'apporte aucune information de santé. Ne choisis une branche de santé que si le MÉTIER ou le STATUT l'indique
  explicitement ; sinon NON PRIS EN CHARGE.
- Si tu devines que la personne est dans la santé mais que tu ignores le domaine : BRANCHE_SANTE_INCONNUE.
- BRANCHE_SANTE_INCONNUE n'est autorisée QUE si au moins un des trois éléments (MÉTIER, PROFIL, STATUT) est
  explicitement lié à la santé. Si aucun ne l'est, réponds NON PRIS EN CHARGE : on ne peut pas affecter une
  branche de santé sans aucun élément de santé. Un profil PROFESSIONNEL DE SANTE ou ETUDIANT EN SANTE suffit.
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
    Une ligne n'est acceptée que si son numéro ET la clé recopiée correspondent à l'entrée envoyée."""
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
            continue
        b = noms_mps.get(_cle_n(nom_branche))
        if not b:
            continue
        vus.add(i)
        res[attendu] = (b, raison)
    return res

def appliquer_branches_statut(df, col_m="Métier", col_b="Branche professionnelle", col_profil=COL_PROFIL,
                              col_statut=COL_STATUT, chunk=10, workers=4, max_nouvelles=None):
    """Branche de chaque ligne : dictionnaire métier -> branche (valeur unique ou clé fortement ressemblante) en priorité,
    sinon (métier, profil, statut). Une combinaison jamais vue est jugée en reasoning high puis enregistrée dans
    corresp_metierxprofilxstatut.json (sauvegarde après chaque lot) ; une combinaison connue est reprise de la mémoire
    sans appel. Une branche d'origine liée à la santé n'est jamais remplacée par NON PRIS EN CHARGE.
    Échec / Albert indisponible : l'ancienne branche de la ligne reste inchangée, rien n'est enregistré
    (ré-essayé au prochain run). max_nouvelles limite le nombre de combinaisons inconnues jugées (None = pas de limite, 0 = aucune)."""
    mem = _lire_mps()
    cles = pd.Series([cle_mps(m, p, s) for m, p, s in zip(df[col_m], df[col_profil], df[col_statut])], index=df.index)
    uniques = list(dict.fromkeys(cles))
    sep = lambda k: SEP.join(k)

    # Dictionnaire métier -> branche : prioritaire dès qu'une valeur unique existe. Il est lu en lecture seule :
    # la mémoire corresp_metierxprofilxstatut.json reste réservée aux décisions du modèle.
    dico = {k: branche_metier_reference(k[0]) for k in uniques}
    avec_dico = {k for k, b in dico.items() if b}
    if avec_dico:
        print(f"  {len(avec_dico)} combinaison(s) couverte(s) par {FICHIER_METIER_BRANCHE} (lecture seule)")

    # Branches d'origine liées à la santé, par combinaison : une branche de santé ne doit pas être déclassée en
    # NON PRIS EN CHARGE. On ne corrige la mémoire que si toutes les lignes de la combinaison partagent la même
    # branche santé ; sinon la conservation se fait ligne par ligne (voir branche_finale).
    anciennes_sante = {}
    for k, old in zip(cles, df[col_b]):
        anciennes_sante.setdefault(k, []).append(_branche_sante_origine(old))

    def ancienne_sante_unique(k):
        valeurs = anciennes_sante.get(k)
        if not valeurs or any(v is None for v in valeurs):
            return None
        branches = set(valeurs)
        return next(iter(branches)) if len(branches) == 1 else None

    # La mémoire peut contenir d'anciennes décisions NON PRIS EN CHARGE contraires à la règle : elles sont corrigées.
    corriges = []
    for k in uniques:
        if k in avec_dico or sep(k) not in mem:
            continue
        b = mem[sep(k)]["branche"]
        ancienne = ancienne_sante_unique(k)
        if ancienne and _cle_n(b) == _cle_n("NON PRIS EN CHARGE"):
            corriges.append((*k, b, ancienne))
            mem[sep(k)] = {"branche": ancienne,
                           "raison": (mem[sep(k)].get("raison", "") +
                                      " Branche de santé d'origine conservée.").strip(),
                           "date": time.strftime("%Y-%m-%d %H:%M")}
    if corriges:
        with verrou_mps:
            _sauver_mps(mem)
        print(f"  {len(corriges)} ancienne(s) décision(s) NON PRIS EN CHARGE corrigée(s) : "
              f"branche de santé d'origine conservée {corriges[:10]}")

    # Une branche imposée par la liste de référence corrige aussi la mémoire (ex. SAPEUR POMPIER).
    corriges_imposees = []
    for k in uniques:
        if k in avec_dico or sep(k) not in mem:
            continue
        imposee = _branche_imposee(k[0])
        if imposee and _cle_n(mem[sep(k)]["branche"]) != _cle_n(imposee):
            corriges_imposees.append((*k, mem[sep(k)]["branche"], imposee))
            mem[sep(k)] = {"branche": imposee,
                           "raison": (mem[sep(k)].get("raison", "") +
                                      " Branche imposée par la liste de référence.").strip(),
                           "date": time.strftime("%Y-%m-%d %H:%M")}
    if corriges_imposees:
        with verrou_mps:
            _sauver_mps(mem)
        print(f"  {len(corriges_imposees)} décision(s) corrigée(s) par une branche imposée : {corriges_imposees[:10]}")

    # BRANCHE_SANTE_INCONNUE n'est valide que si au moins un élément (métier, profil, statut) est lié à la santé.
    # Sans cela, la branche est requalifiée NON PRIS EN CHARGE, y compris si le modèle l'avait déduite à tort.
    corriges_inconnue = []
    for k in uniques:
        if k in avec_dico or sep(k) not in mem:
            continue
        b = mem[sep(k)]["branche"]
        if _cle_n(b) != _cle_n(BRANCHE_SANTE_INCONNUE) or _element_sante(*k):
            continue
        corriges_inconnue.append((*k, b, "NON PRIS EN CHARGE"))
        mem[sep(k)] = {"branche": "NON PRIS EN CHARGE",
                       "raison": (mem[sep(k)].get("raison", "") +
                                  " Aucun élément de santé : BRANCHE_SANTE_INCONNUE interdite.").strip(),
                       "date": time.strftime("%Y-%m-%d %H:%M")}
    if corriges_inconnue:
        with verrou_mps:
            _sauver_mps(mem)
        print(f"  {len(corriges_inconnue)} décision(s) BRANCHE_SANTE_INCONNUE corrigée(s) faute d'élément de santé : "
              f"{corriges_inconnue[:10]}")

    # Un profil « AUTRES » ne dit rien du secteur : il ne doit jamais être lu comme « autres professionnels de la
    # santé ». Sans métier ni statut explicitement de santé, la combinaison relève de NON PRIS EN CHARGE ; si toutes
    # les lignes partagent la même branche santé d'origine, cette branche est conservée pour la combinaison.
    # La conservation ligne par ligne reste assurée par branche_finale pour les combinaisons hétérogènes.
    corriges_autres = []
    for k in uniques:
        if k in avec_dico or sep(k) not in mem or not _profil_sans_info_branche(k[1]):
            continue
        if _metier_sante_explicite(k[0]) or _metier_sante_explicite(k[2]):
            continue
        b = mem[sep(k)]["branche"]
        if _cle_n(b) in _BRANCHES_NON_SANTE:
            continue
        cible = ancienne_sante_unique(k) or "NON PRIS EN CHARGE"
        if _cle_n(cible) == _cle_n(b):
            continue
        corriges_autres.append((*k, b, cible))
        mem[sep(k)] = {"branche": cible,
                       "raison": (mem[sep(k)].get("raison", "") +
                                  " Profil AUTRES non informatif : branche de santé non déduite.").strip(),
                       "date": time.strftime("%Y-%m-%d %H:%M")}
    if corriges_autres:
        with verrou_mps:
            _sauver_mps(mem)
        print(f"  {len(corriges_autres)} décision(s) de profil AUTRES corrigée(s) : "
              f"branche de santé non déduite {corriges_autres[:10]}")

    inconnues = sorted(k for k in uniques if sep(k) not in mem and k not in avec_dico)
    a_juger = inconnues
    if max_nouvelles is not None and len(a_juger) > max_nouvelles:
        print(f"  limite : {max_nouvelles} nouvelle(s) combinaison(s) jugée(s) sur {len(inconnues)} ; "
              f"{len(inconnues) - max_nouvelles} gardent leur branche actuelle")
        a_juger = a_juger[:max_nouvelles]
    print(f"Branches (métier x profil x statut) : {len(uniques)} combinaisons uniques : "
          f"{len(uniques) - len(inconnues)} en mémoire, {len(inconnues)} inconnues, "
          f"{len(a_juger)} jugée(s) en reasoning {EFFORT_B}")
    hors_sante = [k for k in uniques if k not in avec_dico
                  and _branche_secours(k[0], mem.get(sep(k), {}).get("branche", ""))]
    if hors_sante:
        print(f"  ATTENTION : {len(hors_sante)} profession(s) de la liste de référence classée(s) hors santé en mémoire, "
              f"branche imposée à la sortie : {[sep(k) for k in hors_sante[:5]]}")
    for k in uniques:
        if k in avec_dico:
            journal_mps.append((*k, dico[k], "dictionnaire métier", f"{FICHIER_METIER_BRANCHE} : valeur unique"))
        elif sep(k) in mem:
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
            for k in manquantes:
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
                    if _cle_n(b) == _cle_n("NON PRIS EN CHARGE"):
                        ancienne = ancienne_sante_unique(k)
                        if ancienne:
                            raison = f"{raison} Branche de santé d'origine conservée -> {ancienne}."
                            b = ancienne
                    # Profil AUTRES = information absente : aucune branche santé ne peut en être déduite.
                    if (_profil_sans_info_branche(k[1])
                            and not (_metier_sante_explicite(k[0]) or _metier_sante_explicite(k[2]))
                            and _cle_n(b) not in _BRANCHES_NON_SANTE):
                        cible = ancienne_sante_unique(k) or "NON PRIS EN CHARGE"
                        if _cle_n(cible) != _cle_n(b):
                            raison = f"{raison} Profil AUTRES non informatif -> {cible}."
                            b = cible
                    # BRANCHE_SANTE_INCONNUE exige au moins un élément de santé (métier, profil ou statut).
                    if _cle_n(b) == _cle_n(BRANCHE_SANTE_INCONNUE) and not _element_sante(*k):
                        raison = f"{raison} Aucun élément de santé -> NON PRIS EN CHARGE."
                        b = "NON PRIS EN CHARGE"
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
        if k in avec_dico:
            # Le dictionnaire métier -> branche est prioritaire, sans réinterprétation par le modèle.
            b = dico[k]
        else:
            b = mem[sep(k)]["branche"] if sep(k) in mem else old
            b = _branche_imposee(k[0]) or _branche_secours(k[0], b) or b
        # Dernier garde-fou : BRANCHE_SANTE_INCONNUE n'est autorisée qu'avec un élément de santé.
        if _cle_n(b) == _cle_n(BRANCHE_SANTE_INCONNUE) and not _element_sante(*k):
            return "NON PRIS EN CHARGE"
        if _cle_n(b) == _cle_n("NON PRIS EN CHARGE"):
            # Conservation ligne par ligne : si la branche d'origine de cette ligne est une branche de santé,
            # elle prime sur le classement NON PRIS EN CHARGE.
            return _branche_sante_origine(old) or b
        return b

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


def recapitulatif_affectations(df, entree, sortie):
    """Affectations finales de toutes les combinaisons (dictionnaire métier + mémoire + modèle), par
    métier x profil x statut. La mémoire n'est pas modifiée ; ce récapitulatif est écrit dans un JSON dédié."""
    cles = pd.Series([cle_mps(m, p, s) for m, p, s in zip(df["Métier"], df[COL_PROFIL], df[COL_STATUT])],
                     index=df.index)
    finales = df["Branche professionnelle"].map(
        lambda b: noms_mps.get(_cle_n(b), b) if pd.notna(b) and str(b).strip() else b
    )
    par_combinaison = {}
    for k, b in zip(cles, finales):
        info = par_combinaison.setdefault(k, {"nb_lignes": 0, "branches_finales": {}})
        info["nb_lignes"] += 1
        info["branches_finales"][b] = info["branches_finales"].get(b, 0) + 1
    decisions = {}
    for metier, profil, statut, branche, source, raison in journal_mps:
        decisions.setdefault((metier, profil, statut), (branche, source, raison))
    affectations = {}
    for k in dict.fromkeys(cles):
        branche, source, raison = decisions.get(k, ("", "", ""))
        info = par_combinaison.get(k, {"nb_lignes": 0, "branches_finales": {}})
        item = {
            "metier": k[0],
            "profil": k[1],
            "statut": k[2],
            "branche": branche,
            "source": source or "branche d'origine (inchangée)",
            "raison": raison,
            "nb_lignes": info["nb_lignes"],
        }
        if len(info["branches_finales"]) > 1:
            item["branches_finales"] = dict(sorted(info["branches_finales"].items(), key=lambda x: -x[1]))
        affectations[SEP.join(k)] = item
    return {
        "genere_le": time.strftime("%Y-%m-%d %H:%M:%S"),
        "fichier_entree": entree,
        "fichier_sortie": sortie,
        "nombre_combinaisons": len(affectations),
        "nombre_lignes": int(len(df)),
        "affectations": affectations,
    }


### Utilitaires

class Tee:
    """Tout ce qui s'affiche dans la console est aussi écrit dans le fichier de log."""
    def __init__(self, chemin):
        self.f = open(chemin, "w", encoding="utf-8")
        self.out = sys.stdout
    def write(self, s):
        self.out.write(s)
        self.f.write(s)
    def flush(self):
        self.out.flush()
        self.f.flush()


def ecrire_excel(feuilles, chemin):
    """Écrit {nom_feuille: DataFrame} dans un .xlsx (atomique). Fichier ouvert dans Excel : écrit dans un fichier horodaté."""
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


# =====================================================================================================
# MAIN
# =====================================================================================================
if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Script 2/3 : étape 6 (branche d'après métier x profil x statut)")
    parser.add_argument("fichier_excel", help="Fichier produit par le script 1 (<...>_etape1.xlsx)")
    parser.add_argument("--sortie", default=None, help="Fichier XLSX de sortie (défaut : <entrée sans _etape1>_etape2.xlsx)")
    parser.add_argument("--max-nouvelles-mps", type=int, default=None,
                        help="Nombre maximum de nouvelles combinaisons métier x profil x statut à juger. "
                             "0 = aucune ; les combinaisons non jugées gardent leur branche actuelle.")
    args = parser.parse_args()

    base_nom = os.path.splitext(args.fichier_excel)[0]
    if base_nom.endswith("_etape1"):
        base_nom = base_nom[:-len("_etape1")]
    sortie = args.sortie or base_nom + "_etape2.xlsx"
    sys.stdout = Tee(base_nom + "_log_etape2.txt")
    print(f"=== Script 2 - run du {time.strftime('%Y-%m-%d %H:%M:%S')} : {args.fichier_excel} ===")

    df = pd.read_excel(args.fichier_excel)
    df["Date"] = pd.to_datetime(df["Date"], errors="coerce")
    print(f"{len(df)} lignes lues")

    # Etape 6 : branche d'après (métier, profil, statut) ; décisions dans corresp_metierxprofilxstatut.json
    df["Branche professionnelle"] = appliquer_branches_statut(df, max_nouvelles=args.max_nouvelles_mps)
    # Uniformise les libellés hérités quand ils désignent déjà une branche autorisée
    df["Branche professionnelle"] = df["Branche professionnelle"].map(
        lambda b: noms_mps.get(_cle_n(b), b) if pd.notna(b) and str(b).strip() else b
    )

    dec_branche = pd.DataFrame(journal_mps, columns=["metier", "profil", "statut", "branche", "source", "raison"])
    resume_mps = tableau_mps(df)

    chemin_final = ecrire_excel({"donnees": df}, sortie)
    chemin_suivi = ecrire_excel({"decisions_branche": dec_branche, "combinaisons_mps": resume_mps},
                                base_nom + "_suivi_branche.xlsx")
    recapitulatif = recapitulatif_affectations(df, args.fichier_excel, sortie)
    chemin_affectations = "affectations_metier_branche.json"
    tmp_affectations = chemin_affectations + ".tmp"
    with open(tmp_affectations, "w", encoding="utf-8") as f:
        json.dump(recapitulatif, f, ensure_ascii=False, indent=2)
    os.replace(tmp_affectations, chemin_affectations)

    print("\n=== Enregistré ===")
    print(f"  données (entrée du script 3)    : {chemin_final} ({len(df)} lignes)")
    print(f"  suivi du run                    : {chemin_suivi}")
    print(f"  affectations finales            : {chemin_affectations} "
          f"({recapitulatif['nombre_combinaisons']} combinaisons)")
    print(f"  mémoire métier x profil x statut : {FICHIER_MPS} (décisions du modèle uniquement)")
    print(f"  log de la console               : {base_nom}_log_etape2.txt")