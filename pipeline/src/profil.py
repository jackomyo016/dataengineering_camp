"""
SCRIPT 3/3 : étape 7, profil d'après (MÉTIER, BRANCHE, STATUT), puis finalisation

À lancer APRÈS le script 2 : la branche est déjà calculée et sert d'indice principal. Règles du code prioritaires
(statuts NON PRIS EN CHARGE / ETUDIANT HORS SANTE / ETUDIANT, branche hors santé, métier en formation), sinon décision
jugée par Albert (reasoning high) et mémorisée dans corresp_profil_metierxbranchexstatut.json.
Finalisation : tri par Date/Heure décroissantes, renommage PROFIL APPELANT et BRANCHE PRO, écriture du fichier final.

ENTRÉE  : <...>_etape2.xlsx produit par le script 2 (feuille « donnees »)
SORTIES :
  - <base>_transforme.xlsx                  -> FICHIER FINAL (feuille « donnees »)
  - corresp_profil_metierxbranchexstatut.json -> mémoire des décisions (relue à chaque run)
  - cache_albert.json                       -> cache des réponses Albert
  - <base>_suivi_profil.xlsx                -> suivi : decisions_profil
  - <base>_log_etape3.txt                   -> log de la console
Prérequis : fichier .env avec ALBERT_KEY_KARIM=...
"""

import os, re, json, time, hashlib, threading, sys, argparse, unicodedata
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
VALEURS_SANS_INFO = {"", "NAN", "NA", "NONE", "NULL", "NON RENSEIGNE"}
EFFORT_B = "high"
SEP = "||"
COL_PROFIL = "Profil de l'appelant"
COL_STATUT = "Statut de l'appelant"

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


def _cle_n(s):
    """Comparaison de noms : sans accents ni ponctuation, majuscules, PROFESSIONNELS = PROFESSIONNEL."""
    s = unicodedata.normalize("NFKD", str(s)).encode("ascii", "ignore").decode()
    return re.sub(r"[^A-Za-z0-9_]+", " ", s).upper().strip().replace("PROFESSIONNELS", "PROFESSIONNEL")


# --- Liste de référence : sert ici à ne pas classer en NON PRIS EN CHARGE une profession de santé explicite ---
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
    "pharmacien-toxicologue": "PHARMACIEN",
    "pharmacienne": "PHARMACIEN",
    # Soins infirmiers
    "ibode": "INFIRMIER",
    "infirmiere": "INFIRMIER",
    "puericultrice": "INFIRMIER",
    # Variantes féminines fréquentes
    "aide-soignante": "AIDE SOIGNANT",
    "assistante dentaire": "AUTRES PROFESSIONNELS DE LA SANTE",
    "assistante medicale": "AUTRES PROFESSIONNELS DE LA SANTE",
    "secretaire medicale": "ADMINISTRATIF / CADRE SANTE",
    # Variantes de libellés fréquentes
    "auxiliaire ambulancier": "AUTRES PROFESSIONNELS DE LA SANTE",
    "auxiliaire de vie": "SERVICE MEDICO SOCIAL",
    "auxiliaire medical": "AUTRES PROFESSIONNELS DE LA SANTE",
    # Filières de formation explicites
    "etudiant en medecine": "MEDECIN",
    "externe en medecine": "MEDECIN",
    "interne en medecine": "MEDECIN",
    "doctorant en medecine": "MEDECIN",
    # Libellés paramédicaux fréquents (fautes comprises)
    "asistant dentaire": "AUTRES PROFESSIONNELS DE LA SANTE",
    "auxillaire de puericulture": "AUTRES PROFESSIONNELS DE LA SANTE",
    "auxiliaire puericultrice": "AUTRES PROFESSIONNELS DE LA SANTE",
    "ergoth2rapeute": "AUTRES PROFESSIONNELS DE LA SANTE",
    "kinesitherapie": "KINE",
}
PROFESSIONS_SANTE_REFERENCE.update(SPECIALITES_SANTE_REFERENCE)

_MOTS_VIDES = {"A", "AU", "AUX", "D", "DE", "DES", "DU", "EN", "ET", "L", "LA", "LE", "LES", "POUR", "SUR"}
_MOTS_QUALIFICATIFS = {"ASSISTANT", "ASSISTANTE", "AUXILIAIRE", "CADRE", "CHARGE", "CHEF", "CHEFFE",
                       "CONSULTANT", "COORDINATEUR", "COORDINATRICE", "DELEGUE", "DIRECTEUR", "DIRECTRICE", "DRH",
                       "GESTIONNAIRE", "RESPONSABLE", "SECRETAIRE", "TECHNICIEN", "TECHNICIENNE"}


def _mots_ordre(texte):
    """Mots significatifs dans l'ordre du libellé (sans mots vides, pluriels ramenés au singulier)."""
    mots = [w for w in _cle_n(texte).split() if w not in _MOTS_VIDES]
    return [w[:-1] if len(w) >= 4 and w.endswith("S") else w for w in mots]


def _mots_cle(texte):
    """Mots significatifs d'un nom de métier ou d'une entrée de la liste (sans mots vides, pluriels ramenés au singulier)."""
    return set(_mots_ordre(texte))


_REF_SANTE = sorted(((_mots_cle(p), b) for p, b in PROFESSIONS_SANTE_REFERENCE.items()), key=lambda x: -len(x[0]))
_REF_SANTE_ORDRE = sorted(((_mots_ordre(p), b) for p, b in PROFESSIONS_SANTE_REFERENCE.items()), key=lambda x: -len(x[0]))


def _branche_reference(metier):
    """Branche de la liste de référence si le métier nomme explicitement une de ses professions (sinon None).
    La profession doit être exacte ou commencer le libellé : les mots ajoutés après (RESPONSABLE, HOSPITALIER...)
    ne changent pas la fonction. Un métier introduit par un qualificatif (ASSISTANT DU MEDECIN...) n'est reconnu
    que sur correspondance exacte, pour ne pas confondre l'assistant avec la profession citée."""
    mots = _mots_ordre(metier)
    if not mots:
        return None
    for ref, branche in _REF_SANTE:
        if ref and ref == set(mots):
            return branche
    # Profession en tête de libellé : MEDECIN RESPONSABLE, CADRE DE SANTE HOSPITALIER...
    for ref, branche in _REF_SANTE_ORDRE:
        if ref and mots[:len(ref)] == ref:
            return branche
    # Profession présente plus loin, acceptée seulement sans qualificatif devant (ANCIEN MEDECIN...).
    if set(mots) & _MOTS_QUALIFICATIFS:
        return None
    for ref, branche in _REF_SANTE:
        if ref and ref <= set(mots):
            return branche
    return None


### Profil d'après MÉTIER x BRANCHE x STATUT
# Mémoire : corresp_profil_metierxbranchexstatut.json   clé "métier||branche||statut" -> {"profil", "raison", "date"}

FICHIER_PBS = "corresp_profil_metierxbranchexstatut.json"
verrou_pbs = threading.Lock()
journal_pbs = []                                       # (métier, branche, statut, profil, source, raison)
BRANCHES_HORS_SANTE_PBS = {_cle_n("NON PRIS EN CHARGE"), _cle_n("JOURNALISTE")}
BRANCHES_SANS_INFO_PBS = {_cle_n(x) for x in ("NC",) + tuple(VALEURS_SANS_INFO)}
noms_profils = {_cle_n(p): p for p in PROFILS}
liste_profils = "\n".join(f"- {p}" for p in PROFILS)


def cle_pbs(metier, branche, statut):
    """(métier, branche, statut) ; vide / NAN / NA / NONE / NULL / NON RENSEIGNE -> NC."""
    def v(x):
        return NC if x is None or pd.isna(x) or str(x).strip().upper() in VALEURS_SANS_INFO else str(x).strip()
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
STATUTS_ACTIFS_PBS = {_cle_n("SALARIE"), _cle_n("LIBERAL"), _cle_n("RETRAITE"), _cle_n("NC")}
_RE_METIER_FORMATION = re.compile(
    r"^(ETUDIANT|ETUDIANTE|ELEVE|INTERNE|EXTERNE|APPRENTI|APPRENTIE|STAGIAIRE|DOCTORANT|DOCTORANTE)\b")


def _branche_liee_sante(branche):
    """Branche exploitable et liée à la santé : ni vide, ni NC, ni NON PRIS EN CHARGE / JOURNALISTE."""
    if branche is None or pd.isna(branche) or not str(branche).strip():
        return False
    c = _cle_n(branche)
    return c not in BRANCHES_HORS_SANTE_PBS and c not in BRANCHES_SANS_INFO_PBS


def profil_par_regle(metier, branche, statut):
    """Profil imposé par le code (None = laissé au jugement du modèle). Ces règles priment sur la mémoire JSON, ce qui
    corrige aussi d'anciennes décisions incohérentes. Ordre de priorité :
    1. statut NON PRIS EN CHARGE ou ETUDIANT HORS SANTE                    -> NON PRIS EN CHARGE
    2. branche NON PRIS EN CHARGE / JOURNALISTE (sauf profession de la liste de référence) -> NON PRIS EN CHARGE
    3. statut ETUDIANT ou ETUDIANT EN SANTE (branche de santé)              -> ETUDIANT EN SANTE
    4. métier qui commence par ETUDIANT / ELEVE / INTERNE / EXTERNE / APPRENTI / STAGIAIRE / DOCTORANT
       (branche de santé)                                                   -> ETUDIANT EN SANTE
    5. branche de santé avec statut SALARIE / LIBERAL / RETRAITE / NC       -> PROFESSIONNEL DE SANTE
    Retourne (profil, raison) ou None."""
    sc, bc = _cle_n(statut), _cle_n(branche)
    if sc in STATUTS_NPEC_PBS:
        return PROFIL_NPEC, f"règle : statut {statut} -> non pris en charge"
    if bc in BRANCHES_HORS_SANTE_PBS and not _branche_reference(metier):
        return PROFIL_NPEC, f"règle : branche {branche} sans lien avec la santé"
    branche_sante = _branche_liee_sante(branche) or bool(_branche_reference(metier))
    if sc in STATUTS_ETUDIANT_PBS and branche_sante:
        return PROFIL_ETUDIANT, f"règle : statut {statut} avec branche de santé -> étudiant en santé"
    if _RE_METIER_FORMATION.match(_cle_n(metier)) and branche_sante:
        return PROFIL_ETUDIANT, f"règle : métier {metier} = personne en formation, branche de santé"
    if branche_sante and sc in STATUTS_ACTIFS_PBS:
        return PROFIL_SANTE, f"règle : branche de santé et statut {statut} -> professionnel de santé"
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
- Un métier qui désigne une personne en formation (ETUDIANT, ELEVE, INTERNE, EXTERNE, APPRENTI, STAGIAIRE,
  DOCTORANT...) avec une branche de santé : ETUDIANT EN SANTE, même si le statut est SALARIE, LIBERAL ou RETRAITE.
  En cas de contradiction, le métier de formation prime sur le statut actif.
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
            continue
        p = noms_profils.get(_cle_n(parts[4]))
        if not p:
            continue
        vus.add(i)
        res[attendu] = (p, parts[5])
    return res


def appliquer_profil_apres_branche(df, col_m="Métier", col_b="Branche professionnelle", col_profil=COL_PROFIL,
                                   col_statut=COL_STATUT, chunk=10, workers=4, max_nouvelles=None):
    """Profil de chaque ligne d'après (métier, branche, statut), à appeler APRÈS le calcul de la branche.
    - règles du code (profil_par_regle) : décidé sans appel, et prioritaire sur la mémoire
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
        if r:
            return r[0]
        if sep(k) in mem:
            return noms_profils[_cle_n(mem[sep(k)]["profil"])]
        return old

    resultat = pd.Series([profil_final(k, old) for k, old in zip(cles, df[col_profil])], index=df.index)
    print(resultat.value_counts(dropna=False).to_string())
    return resultat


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
    parser = argparse.ArgumentParser(description="Script 3/3 : étape 7 (profil d'après métier x branche x statut) + fichier final")
    parser.add_argument("fichier_excel", help="Fichier produit par le script 2 (<...>_etape2.xlsx)")
    parser.add_argument("--sortie", default=None, help="Fichier XLSX final (défaut : <base>_transforme.xlsx)")
    parser.add_argument("--max-nouvelles-pbs", type=int, default=None,
                        help="Nombre maximum de nouvelles combinaisons métier x branche x statut à juger "
                             "(0 = aucune ; les autres gardent leur profil actuel).")
    args = parser.parse_args()

    base_nom = os.path.splitext(args.fichier_excel)[0]
    if base_nom.endswith("_etape2"):
        base_nom = base_nom[:-len("_etape2")]
    sortie = args.sortie or base_nom + "_transforme.xlsx"
    sys.stdout = Tee(base_nom + "_log_etape3.txt")
    print(f"=== Script 3 - run du {time.strftime('%Y-%m-%d %H:%M:%S')} : {args.fichier_excel} ===")

    df = pd.read_excel(args.fichier_excel)
    df["Date"] = pd.to_datetime(df["Date"], errors="coerce")
    print(f"{len(df)} lignes lues")

    # Etape 7 : profil d'après (métier, branche, statut) ; décisions dans corresp_profil_metierxbranchexstatut.json
    df[COL_PROFIL] = appliquer_profil_apres_branche(df, max_nouvelles=args.max_nouvelles_pbs)
    dec_profil = pd.DataFrame(journal_pbs, columns=["metier", "branche", "statut", "profil", "source", "raison"])

    # Finalisation
    df = df.sort_values(by=["Date", "Heure"], ascending=[False, False])
    df.columns = ["PROFIL APPELANT" if name_col == "Profil de l'appelant"
                  else ("BRANCHE PRO" if name_col == "Branche professionnelle" else name_col)
                  for name_col in df.columns]
    # df = df.drop(columns=["Statut de l'appelant"])

    df = df.drop(columns=["Statut de l'appelant"])
    chemin_final = ecrire_excel({"donnees": df}, sortie)
    chemin_suivi = ecrire_excel({"decisions_profil": dec_profil}, base_nom + "_suivi_profil.xlsx")

    print("\n=== Enregistré ===")
    print(f"  données finales                             : {chemin_final} ({len(df)} lignes)")
    print(f"  suivi du run                                : {chemin_suivi}")
    print(f"  mémoire profil (métier x branche x statut)  : {FICHIER_PBS}")
    print(f"  log de la console                           : {base_nom}_log_etape3.txt")
    print(df.head(20))