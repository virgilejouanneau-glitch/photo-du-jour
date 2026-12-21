"""
Photo du jour : publie tous les 3 jours sur Instagram une photo tirée au hasard
d'un album partagé iCloud, sans jamais publier deux fois la même.

Variables d'environnement (renseignées par GitHub, voir le guide) :
  ALBUM_URL  lien public de l'album partagé (https://www.icloud.com/sharedalbum/#...)
  IG_TOKEN   jeton d'accès Instagram
  DRY_RUN    "true" pour tester sans rien publier (analyse 5 photos au hasard)
"""

import io
import json
import os
import random
import sys
import time
import unicodedata
from math import cos, radians, hypot
from datetime import date, datetime
from zoneinfo import ZoneInfo
from pathlib import Path

import requests
from PIL import Image, ImageDraw, ImageFilter, ImageFont, ImageOps
from pillow_heif import register_heif_opener

register_heif_opener()  # permet d'ouvrir les photos HEIC de l'iPhone

GRAPH = "https://graph.facebook.com/v24.0"
IG_ID = os.environ.get("IG_USER_ID") or "17841426597302008"  # compte @doublechienparis
FICHIER_SUIVI = Path("deja_publiees.json")
INTERVALLE = int(os.environ.get("INTERVALLE_JOURS") or 3)  # jours entre deux publications
ICLOUD_HEADERS = {"Origin": "https://www.icloud.com", "Content-Type": "text/plain"}


# ---------------------------------------------------------------- iCloud

def jeton_album(url):
    if "#" not in url:
        sys.exit("ALBUM_URL invalide : le lien doit contenir un # (ex. https://www.icloud.com/sharedalbum/#B0aB...)")
    return url.split("#", 1)[1].split(";")[0].strip()


def url_base(jeton):
    # Serveur de départ : iCloud répond par une redirection (code 330)
    # vers le serveur qui héberge réellement l'album.
    return f"https://p23-sharedstreams.icloud.com/{jeton}/sharedstreams/"


def appel_icloud(base, chemin, contenu):
    return requests.post(base + chemin, headers=ICLOUD_HEADERS, data=json.dumps(contenu),
                         timeout=300, allow_redirects=False)


def lister_photos(jeton):
    base = url_base(jeton)
    r = appel_icloud(base, "webstream", {"streamCtag": None})
    if r.status_code == 330:  # iCloud indique le bon serveur
        base = f"https://{r.json()['X-Apple-MMe-Host']}/{jeton}/sharedstreams/"
        r = appel_icloud(base, "webstream", {"streamCtag": None})
    r.raise_for_status()
    photos = [p for p in r.json().get("photos", []) if p.get("mediaAssetType") != "video"]
    return base, photos


def url_photo(base, photo):
    versions = photo["derivatives"].values()
    meilleure = max(versions, key=lambda d: int(d.get("fileSize", 0)))
    r = appel_icloud(base, "webasseturls", {"photoGuids": [photo["photoGuid"]]})
    r.raise_for_status()
    item = r.json()["items"][meilleure["checksum"]]
    return f"https://{item['url_location']}{item['url_path']}"


# ---------------------------------------------------------------- Image

def preparer_image(contenu):
    """Remet l'image à l'endroit, recadre au centre si le format est refusé
    par Instagram (entre 4:5 et 1,91:1), réduit à 1440 px et convertit en JPEG."""
    img = ImageOps.exif_transpose(Image.open(io.BytesIO(contenu))).convert("RGB")
    largeur, hauteur = img.size
    ratio = largeur / hauteur
    if ratio < 0.8:  # trop verticale (cas des photos iPhone en portrait, 3:4)
        nh = int(largeur / 0.8)
        haut = (hauteur - nh) // 2
        img = img.crop((0, haut, largeur, haut + nh))
    elif ratio > 1.91:  # panoramique
        nl = int(hauteur * 1.91)
        gauche = (largeur - nl) // 2
        img = img.crop((gauche, 0, gauche + nl, hauteur))
    if img.width > 1440:
        img = img.resize((1440, round(img.height * 1440 / img.width)), Image.LANCZOS)
    tampon = io.BytesIO()
    img.save(tampon, "JPEG", quality=90)
    return tampon.getvalue()


DEPOT_RAW = "https://raw.githubusercontent.com/virgilejouanneau-glitch/photo-du-jour/main"


def heberger_github(jpeg):
    """Dépose l'image dans le dossier images/ du dépôt (public) et renvoie son
    lien direct. Les images de plus de 7 jours sont retirées au passage."""
    import subprocess
    from datetime import timedelta
    dossier = Path("images")
    dossier.mkdir(exist_ok=True)
    limite = (datetime.now(ZoneInfo("Europe/Paris")) - timedelta(days=7)).strftime("%Y%m%d")
    for ancien in dossier.glob("*.jpg"):
        if ancien.name[:8] < limite:
            ancien.unlink()
    nom = datetime.now(ZoneInfo("Europe/Paris")).strftime("%Y%m%d-%H%M%S-") + \
        f"{random.randrange(16**6):06x}.jpg"
    (dossier / nom).write_bytes(jpeg)
    git = ["git", "-c", "user.name=photo-du-jour", "-c", "user.email=actions@users.noreply.github.com"]
    subprocess.run(git + ["add", "-A", "images"], check=True, timeout=60)
    subprocess.run(git + ["commit", "-q", "-m", f"Image {nom}"], check=True, timeout=60)
    subprocess.run(git + ["pull", "-q", "--rebase", "--autostash"], check=True, timeout=120)
    subprocess.run(git + ["push", "-q"], check=True, timeout=120)
    lien = f"{DEPOT_RAW}/images/{nom}"
    for _ in range(12):  # le lien met parfois quelques secondes à répondre
        r = requests.get(lien, timeout=(10, 30))
        if r.status_code == 200:
            return lien
        time.sleep(5)
    raise RuntimeError(f"le lien GitHub ne répond pas ({r.status_code})")


def heberger_temporairement(jpeg):
    """Instagram exige une adresse web publique pour l'image. On la dépose
    d'abord sur GitHub ; en cas d'échec, sur un hébergeur gratuit, avec une
    limite de temps stricte pour ne jamais rester bloqué."""
    from concurrent.futures import ThreadPoolExecutor, TimeoutError as Delai
    ua = {"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) photo-du-jour/1.0"}

    def freeimage(_=None):
        import base64
        r = requests.post("https://freeimage.host/api/1/upload", headers=ua, timeout=(10, 30), data={
            "key": "6d207e02198a847aa98d0a2a901485a5", "action": "upload", "format": "json",
            "source": base64.b64encode(jpeg).decode()})
        r.raise_for_status()
        lien = r.json()["image"]["url"]
        test = requests.get(lien, headers=ua, timeout=(10, 30))
        if test.status_code == 200 and test.headers.get("Content-Type", "").startswith("image/"):
            return lien
        raise RuntimeError(f"le lien renvoie {test.status_code}")

    erreurs = []
    executeur = ThreadPoolExecutor(max_workers=2)
    for service, delai in ((heberger_github, 300), (freeimage, 60)):
        try:
            lien = executeur.submit(service, jpeg).result(timeout=delai)
            print(f"Image hébergée via {service.__name__} : {lien}")
            executeur.shutdown(wait=False)
            return lien
        except Delai:
            erreurs.append(f"{service.__name__} : pas de réponse en {delai} s")
        except Exception as ex:
            erreurs.append(f"{service.__name__} : {ex}")
        print(f"Hébergeur {service.__name__} en échec : {erreurs[-1]}")
    executeur.shutdown(wait=False)
    raise RuntimeError("Aucun hébergeur disponible : " + " | ".join(erreurs))


# ---------------------------------------------------------------- Légende

# Phrases bilingues, choisies selon le nombre de chiens détectés sur la photo.
PHRASES_DUO = [
    "Huit pattes, deux queues, un seul cadre.\nEight paws, two tails, one frame.",
    "Deux chiens, aucun rendez-vous. Le hasard a fait le casting.\nTwo dogs, no appointment. Luck did the casting.",
    "Le chasseur de duos a encore frappé.\nThe duo hunter strikes again.",
    "Duo validé par le comité.\nDuo approved by the committee.",
    "On ne compte plus les chiens. Enfin si, on en a compté deux.\nWe stopped counting dogs. Okay, we counted two.",
]
PHRASES_GROUPE = [
    "On avait dit deux. Ils sont venus en bande.\nWe said two. They showed up as a gang.",
    "Bonus du jour : plus de chiens que prévu.\nToday's bonus: more dogs than planned.",
    "Double chien ? On a vu plus grand.\nDouble dog? We went bigger.",
    "Le compteur de chiens a débordé.\nThe dog counter overflowed.",
]
PHRASES_NEUTRES = [
    "Croisés sur le trottoir, gardés dans l'album.\nMet on the sidewalk, kept in the album.",
    "Aucun chien n'a été payé pour cette photo.\nNo dog was paid for this picture.",
    "Pris en flagrant délit de mignonnerie.\nCaught red-pawed being cute.",
    "Si vous les reconnaissez, dites-leur qu'ils sont célèbres.\nIf you know them, tell them they're famous now.",
    "Ils ne se connaissent peut-être pas. Ils posent quand même.\nThey might be strangers. They still nailed the pose.",
    "La rue a bien fait les choses aujourd'hui.\nThe street delivered today.",
    "Pause trottoir obligatoire.\nMandatory sidewalk break.",
]
NOMBRES = {3: ("trois", "three"), 4: ("quatre", "four"), 5: ("cinq", "five"),
           6: ("six", "six"), 7: ("sept", "seven"), 8: ("huit", "eight")}

TAGS_DUO = ["#doublechien", "#dogduo", "#twodogs", "#doubletrouble", "#duodechiens"]
TAGS_GROUPE = ["#dogsquad", "#dogpack", "#dogfriends", "#bandedechiens"]
TAGS_NEUTRES = ["#doublechien", "#dogfriends", "#chiens"]
TAGS_REPERAGE = ["#dogspotting", "#streetphotography"]
TAGS_PARIS = ["#parisdogs", "#chiensdeparis"]
TAGS_LARGES = ["#dogsofinstagram", "#doglover"]


_MODELE = None


def compter_chiens(jpeg):
    """Compte les chiens sur la photo avec le plus grand modèle de détection
    YOLOv8 (« x ») et l'augmentation au test, plus fiable quand les chiens se
    chevauchent ou sont petits dans le cadre. Renvoie None en cas d'échec."""
    global _MODELE
    try:
        from ultralytics import YOLO
        if _MODELE is None:
            _MODELE = YOLO("yolov8x.pt")
        resultat = _MODELE.predict(Image.open(io.BytesIO(jpeg)), classes=[16], conf=0.4,
                                   iou=0.5, augment=True, imgsz=1280, verbose=False)
        return len(resultat[0].boxes)
    except Exception as ex:
        print(f"::warning::Comptage des chiens impossible : {ex}")
        return None


def position_gps(contenu):
    """Lit la position GPS de la photo d'origine, si l'album l'a conservée."""
    try:
        gps = Image.open(io.BytesIO(contenu)).getexif().get_ifd(0x8825)
        if 2 not in gps or 4 not in gps:
            return None
        def degres(valeur, ref):
            d = float(valeur[0]) + float(valeur[1]) / 60 + float(valeur[2]) / 3600
            return -d if ref in ("S", "W") else d
        return degres(gps[2], gps.get(1, "N")), degres(gps[4], gps.get(3, "E"))
    except Exception:
        return None


def tag_lieu(position):
    """#parisdogs / #chiensdeparis à Paris, #<ville> ailleurs, None sans GPS."""
    if not position:
        return None
    lat, lon = position
    # Paris : moins de 9 km de Notre-Dame
    if hypot((lat - 48.853) * 111, (lon - 2.349) * 111 * cos(radians(48.853))) < 9:
        return random.choice(TAGS_PARIS)
    try:
        import reverse_geocoder
        ville = reverse_geocoder.search([position], mode=1)[0]["name"]
        ville = unicodedata.normalize("NFKD", ville).encode("ascii", "ignore").decode()
        ville = "".join(c for c in ville.lower() if c.isalnum())
        return f"#{ville}" if ville else None
    except Exception as ex:
        print(f"::warning::Ville introuvable : {ex}")
        return None


def generer_legende(nb_chiens, position, recentes):
    """Phrase bilingue adaptée au nombre de chiens (sans répéter les phrases
    récentes) suivie de 5 hashtags maximum."""
    if nb_chiens == 2:
        phrases, tags = PHRASES_DUO + PHRASES_NEUTRES, TAGS_DUO
    elif nb_chiens and nb_chiens >= 3:
        phrases, tags = PHRASES_GROUPE + PHRASES_NEUTRES, TAGS_GROUPE
    else:
        phrases, tags = PHRASES_NEUTRES, TAGS_NEUTRES
    disponibles = [p for p in phrases if p not in recentes] or phrases
    phrase = random.choice(disponibles)
    if "{fr}" in phrase.lower():
        fr, en = NOMBRES.get(nb_chiens, (str(nb_chiens), str(nb_chiens)))
        phrase_finale = phrase.format(fr=fr, en=en, Fr=fr.capitalize(), En=en.capitalize())
    else:
        phrase_finale = phrase

    hashtags = ["#doublechienparis"] + random.sample(tags, 2) + [random.choice(TAGS_REPERAGE)]
    hashtags.append(tag_lieu(position) or random.choice(TAGS_LARGES))
    return phrase, f"{phrase_finale}\n\n{' '.join(hashtags)}"


# ---------------------------------------------------------------- Story

CTA = "Fresh double dogs every three days"


def police(taille, *chemins):
    for chemin in chemins:
        try:
            return ImageFont.truetype(chemin, taille)
        except OSError:
            continue
    return ImageFont.load_default(taille)


def emoji(texte, hauteur):
    """Rend des emojis en couleur (Noto Color Emoji n'existe qu'en taille 109)."""
    p = ImageFont.truetype("/usr/share/fonts/truetype/noto/NotoColorEmoji.ttf", 109)
    boite = p.getbbox(texte)
    img = Image.new("RGBA", (boite[2] + 10, boite[3] + 10), (0, 0, 0, 0))
    ImageDraw.Draw(img).text((5, 5), texte, font=p, embedded_color=True)
    img = img.crop(img.getbbox())
    return img.resize((round(img.width * hauteur / img.height), hauteur), Image.LANCZOS)


def composer_story(jpeg):
    """Story 1080x1920 : fond flou tiré de la photo, 🐶🐶, photo centrée,
    phrase d'accroche et badge « Follow me », dans la zone sûre d'Instagram."""
    L, H = 1080, 1920
    photo = Image.open(io.BytesIO(jpeg)).convert("RGB")

    fond = ImageOps.fit(photo, (L, H), Image.LANCZOS).filter(ImageFilter.GaussianBlur(45))
    fond = Image.blend(fond, Image.new("RGB", (L, H), (0, 0, 0)), 0.35)

    chiens = emoji("🐶🐶", 105)
    fond.paste(chiens, ((L - chiens.width) // 2, 265), chiens)

    largeur = 820
    hauteur = min(round(photo.height * largeur / photo.width), 1040)
    vignette = ImageOps.fit(photo, (largeur, hauteur), Image.LANCZOS)
    x, y = (L - largeur) // 2, 400
    masque = Image.new("L", (largeur, hauteur), 0)
    ImageDraw.Draw(masque).rounded_rectangle((0, 0, largeur, hauteur), 40, fill=255)
    ombre = Image.new("RGBA", (L, H), (0, 0, 0, 0))
    ImageDraw.Draw(ombre).rounded_rectangle((x, y + 18, x + largeur, y + hauteur + 18), 40, fill=(0, 0, 0, 140))
    fond = Image.alpha_composite(fond.convert("RGBA"), ombre.filter(ImageFilter.GaussianBlur(25)))
    fond.paste(vignette, (x, y), masque)

    d = ImageDraw.Draw(fond)
    bas = y + hauteur

    p_cta = police(46, "/usr/share/fonts/opentype/inter/Inter-SemiBold.otf",
                   "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf")
    d.text(((L - d.textlength(CTA, font=p_cta)) / 2, bas + 45), CTA, font=p_cta, fill="white")

    p_badge = police(50, "/usr/share/fonts/opentype/inter/Inter-Bold.otf",
                     "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf")
    texte = "Follow me"
    lt = d.textlength(texte, font=p_badge)
    os_ = emoji("🦴", 44)
    lb, hb = round(lt + os_.width + 20 + 92), 96
    bx, by = (L - lb) // 2, bas + 130
    d.rounded_rectangle((bx, by, bx + lb, by + hb), hb // 2, fill="white")
    d.text((bx + 46, by + hb / 2), texte, font=p_badge, fill=(20, 20, 20), anchor="lm")
    fond.paste(os_, (round(bx + 46 + lt + 20), by + (hb - os_.height) // 2), os_)

    sortie = io.BytesIO()
    fond.convert("RGB").save(sortie, "JPEG", quality=92)
    return sortie.getvalue()


# ---------------------------------------------------------------- Instagram

def verifier(r):
    if r.status_code >= 400:
        raise RuntimeError(f"Erreur Instagram {r.status_code} : {r.text}")
    return r.json()


def publier_instagram(jeton, image_url, legende="", story=False):
    donnees = {"image_url": image_url, "access_token": jeton}
    if story:
        donnees["media_type"] = "STORIES"
    else:
        donnees["caption"] = legende
    conteneur = verifier(requests.post(f"{GRAPH}/{IG_ID}/media", timeout=60, data=donnees))["id"]
    for _ in range(24):  # attend qu'Instagram ait traité l'image (2 min max)
        statut = verifier(requests.get(f"{GRAPH}/{conteneur}", timeout=30, params={
            "fields": "status_code", "access_token": jeton})).get("status_code")
        if statut == "FINISHED":
            break
        if statut in ("ERROR", "EXPIRED"):
            raise RuntimeError(f"Instagram n'a pas pu traiter l'image (statut {statut})")
        time.sleep(5)
    return verifier(requests.post(f"{GRAPH}/{IG_ID}/media_publish", timeout=60, data={
        "creation_id": conteneur, "access_token": jeton}))["id"]


def renouveler_jeton(jeton, destination):
    nouveau = verifier(requests.get("https://graph.instagram.com/refresh_access_token", timeout=30,
                                    params={"grant_type": "ig_refresh_token", "access_token": jeton}))
    Path(destination).write_text(nouveau["access_token"])
    print(f"Jeton renouvelé, valable {nouveau['expires_in'] // 86400} jours.")


def legendes_retro(deja, jeton):
    """Génère une légende pour chaque post déjà publié qui n'en a pas.
    Instagram ne permet pas de modifier une légende par l'API : les légendes
    sont affichées dans le journal pour être collées à la main sur le site."""
    base, photos = lister_photos(jeton_album(os.environ["ALBUM_URL"]))
    par_id = {p["photoGuid"]: p for p in photos}
    utilisees = [v["phrase"] for v in deja.values() if v.get("phrase")]
    for guid, v in sorted(deja.items(), key=lambda kv: kv[1].get("publiee_le", "")):
        if v.get("phrase"):
            continue
        info = verifier(requests.get(f"{GRAPH}/{v['instagram_id']}", timeout=30, params={
            "fields": "permalink,caption", "access_token": jeton}))
        if info.get("caption"):
            print(f"{info.get('permalink')} : légende déjà présente, ignoré.")
            continue
        photo = par_id.get(guid)
        if not photo:
            print(f"{info.get('permalink')} : photo absente de l'album, ignoré.")
            continue
        brut = requests.get(url_photo(base, photo), timeout=60).content
        position = position_gps(brut)
        nb = compter_chiens(preparer_image(brut))
        phrase, legende = generer_legende(nb, position, utilisees)
        utilisees.append(phrase)
        v["chiens"], v["phrase"] = nb, phrase
        print("RETRO_JSON " + json.dumps({"date": v.get("publiee_le"), "lien": info.get("permalink"),
                                          "chiens": nb, "legende": legende}, ensure_ascii=False))
    FICHIER_SUIVI.write_text(json.dumps(deja, indent=2, ensure_ascii=False))


# ---------------------------------------------------------------- Programme

def main():
    jeton_ig = os.environ.get("IG_TOKEN", "")

    if len(sys.argv) == 3 and sys.argv[1] == "--renouveler":
        renouveler_jeton(jeton_ig, sys.argv[2])
        return

    test = os.environ.get("DRY_RUN", "false").lower() == "true"
    deja = json.loads(FICHIER_SUIVI.read_text()) if FICHIER_SUIVI.exists() else {}
    aujourdhui = datetime.now(ZoneInfo("Europe/Paris")).date().isoformat()

    if os.environ.get("RETRO", "false").lower() == "true":
        legendes_retro(deja, jeton_ig)
        return

    # Rythme : une publication tous les INTERVALLE jours. Le script est lancé
    # chaque matin (plusieurs créneaux, GitHub en saute parfois un) et ne publie
    # que si la dernière publication date d'au moins INTERVALLE jours.
    dates = [v["publiee_le"] for v in deja.values() if v.get("publiee_le")]
    if not test and dates:
        ecart = (date.fromisoformat(aujourdhui) - date.fromisoformat(max(dates))).days
        if ecart < INTERVALLE:
            print(f"Dernière publication le {max(dates)} (il y a {ecart} j) : "
                  f"prochaine dans {INTERVALLE - ecart} j.")
            return

    base, photos = lister_photos(jeton_album(os.environ["ALBUM_URL"]))
    restantes = [p for p in photos if p["photoGuid"] not in deja]
    print(f"{len(photos)} photos dans l'album, {len(restantes)} jamais publiées.")
    if not restantes:
        print("Plus aucune photo inédite : rien à publier aujourd'hui.")
        return

    # Phrases utilisées sur les 6 derniers posts, pour éviter les répétitions
    historique = sorted(deja.values(), key=lambda v: v.get("publiee_le", ""))
    recentes = [v["phrase"] for v in historique[-6:] if v.get("phrase")]

    def preparer(photo):
        brut = requests.get(url_photo(base, photo), timeout=60).content
        position = position_gps(brut)
        jpeg = preparer_image(brut)
        nb = compter_chiens(jpeg)
        phrase, legende = generer_legende(nb, position, recentes)
        print(f"\nPhoto {photo['photoGuid']} : {nb} chien(s) détecté(s), GPS : {'oui' if position else 'absent'}")
        print("Légende :\n" + legende)
        return jpeg, nb, phrase, legende

    if test:
        choix = [g.strip() for g in os.environ.get("PHOTOS_TEST", "").split(",") if g.strip()]
        echantillon = [p for p in photos if p["photoGuid"] in choix] or \
            random.sample(restantes, min(5, len(restantes)))
        for photo in echantillon:
            jpeg, *_ = preparer(photo)
            story_test = composer_story(jpeg)
        heberger_temporairement(story_test)  # vérifie qu'un hébergeur répond
        print("\nMODE TEST : analyse terminée, rien n'a été publié.")
        return
    if not jeton_ig:
        sys.exit("IG_TOKEN manquant : ajoutez le secret dans GitHub.")

    photo = random.choice(restantes)
    jpeg, nb, phrase, legende = preparer(photo)
    story_jpeg = composer_story(jpeg)

    media_id = publier_instagram(jeton_ig, heberger_temporairement(jpeg), legende)
    deja[photo["photoGuid"]] = {"publiee_le": aujourdhui, "instagram_id": media_id,
                               "chiens": nb, "phrase": phrase}
    FICHIER_SUIVI.write_text(json.dumps(deja, indent=2, ensure_ascii=False))
    print(f"Publiée sur Instagram (id {media_id}).")

    # Relais en story, juste après le post (un échec ici n'annule pas le post)
    try:
        story_id = publier_instagram(jeton_ig, heberger_temporairement(story_jpeg), story=True)
        print(f"Story publiée (id {story_id}).")
    except Exception as ex:
        print(f"::warning::Story non publiée : {ex}")


if __name__ == "__main__":
    # os._exit : ne jamais attendre un hébergeur resté bloqué en arrière-plan
    try:
        main()
    except Exception:
        import traceback
        traceback.print_exc()
        sys.stdout.flush()
        os._exit(1)
    sys.stdout.flush()
    os._exit(0)
