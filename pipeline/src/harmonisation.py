"""
SCRIPT 1/3 : étapes 5, 4 et 3 (dans l'ordre du script d'origine)

  Étape 5 : réécriture du profil « AP-HP » d'après le statut
  Étape 4 : orientation « Psychologue en face à face Réseau SPS » + Statut Code
  Étape 3 : harmonisation des colonnes Motif, Sexe, Orientation conseillée, Métier, Branche professionnelle
            (via Albert + correspondance_colonnes.xlsx), puis Métier « NON RENSEIGNE » -> « NC »

ENTRÉE  : fichier Excel brut (colonne Date au format jj/mm/aaaa)
SORTIES (nécessaires pour la suite) :
  - <entrée>_etape1.xlsx          -> ENTRÉE du script 2 (feuille « donnees », colonnes d'origine conservées)
  - correspondance_colonnes.xlsx  -> mémoire de l'harmonisation (relue/complétée à chaque run)
  - cache_albert.json             -> cache des réponses Albert (partagé avec les scripts 2 et 3 : à garder dans le même dossier)
  - <entrée>_log_etape1.txt       -> log de la console
Prérequis : fichier .env avec ALBERT_KEY_KARIM=...
"""

import os, re, json, time, hashlib, threading, sys, argparse
import requests
import pandas as pd
from dotenv import load_dotenv

load_dotenv()

# La clé ne doit JAMAIS être écrite en dur dans le code : elle se lit dans le fichier .env
API_KEY = os.environ.get("ALBERT_KEY_KARIM", "")

URL = "https://albert.api.etalab.gouv.fr/v1/chat/completions"
MODELE = "openai/gpt-oss-120b"
HEADERS = {"accept": "application/json", "Authorization": f"Bearer {API_KEY}"}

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


cache = json.load(open(CACHE, encoding="utf-8")) if os.path.exists(CACHE) else {}


class Indisponible(Exception):
    pass


### Appel Albert (avec cache)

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


### Harmonisation des colonnes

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
                e["mtime"] = mtime()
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
            except ValueError:
                pass
        for k in COLS:
            if k not in d:
                d[k] = ""
        d["label"] = d["label"].astype(str).str.strip()
        d["nouvelle_valeur"] = d["nouvelle_valeur"].astype(str).str.strip()
        d = d[(d["label"] != "") & (d["nouvelle_valeur"] != "")].reset_index(drop=True)

        en_attente = etat[col]["nouveaux"] if col in etat else []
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
            resultat = chaine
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

        if resultat not in e["valeurs"]:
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
    - les lignes à ajouter sont écrites une seule fois à la fin
    - une valeur non traitée (Albert indisponible) reste inchangée"""
    uniques = serie.dropna().astype(str).str.strip().unique()
    resultat = {}
    debut = time.time()
    ancien_seuil = getattr(associer, "flush_tous", 1)
    associer.flush_tous = 10 ** 9
    try:
        for n, s in enumerate(uniques, 1):
            resultat[s] = associer(col, s)
            if n % 25 == 0 or n == len(uniques):
                print(f"  {col} : {n}/{len(uniques)} ({time.time() - debut:.0f}s)")
    finally:
        associer.flush_tous = ancien_seuil
        if hasattr(associer, "sauver"):
            associer.sauver()
    return serie.map(lambda x: (resultat.get(str(x).strip()) or x) if pd.notna(x) else x)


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
    
    parser = argparse.ArgumentParser(description="Script 1/3 : étapes 5, 4, 3 (profil AP-HP, orientation SPS, harmonisation)")
    parser.add_argument("fichier_excel", help="Chemin du fichier XLSX brut à traiter")
    parser.add_argument("--sortie", default=None, help="Fichier XLSX de sortie (défaut : <entrée>_etape1.xlsx)")
    args = parser.parse_args()

    base_nom = os.path.splitext(args.fichier_excel)[0]
    sortie = args.sortie or base_nom + "_etape1.xlsx"
    sys.stdout = Tee(base_nom + "_log_etape1.txt")
    print(f"=== Script 1 - run du {time.strftime('%Y-%m-%d %H:%M:%S')} : {args.fichier_excel} ===")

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
           "Nom du spécialiste conseillé"] = "Psychologue SPS"
    df.loc[df["Orientation conseillée"] == "Psychologue en face à face Réseau SPS",
           "Orientation conseillée"] = "Psychologue en face à face"
    df.loc[df["Statut de l'appelant"] == "NON PRIS EN CHARGE", "Statut Code"] = "NC"

    # Etape 3 : harmonisation des colonnes (la branche est recalculée par le script 2)
    for col in ["Motif", "Sexe", "Orientation conseillée", "Métier", "Branche professionnelle"]:
        df[col] = associer_colonne(df[col], col)
    df["Métier"] = df["Métier"].apply(lambda x: "NC" if (x == "NON RENSEIGNE") else x)

    chemin_final = ecrire_excel({"donnees": df}, sortie)
    print("\n=== Enregistré ===")
    print(f"  données (entrée du script 2) : {chemin_final} ({len(df)} lignes)")
    print("  correspondance colonnes      : correspondance_colonnes.xlsx")
    print(f"  cache Albert                 : {CACHE}")
    print(f"  log de la console            : {base_nom}_log_etape1.txt")