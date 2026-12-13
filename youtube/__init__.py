"""Publier les clips sur YouTube (en Shorts), par l'API Data v3.

Le compte Google est le même que pour Drive et Gmail — même projet, même
client OAuth — mais l'autorisation d'« téléverser sur YouTube » est un scope à
part, donc un jeton à part : connecter YouTube ne touche pas Drive, et le
révoquer ne prive pas le site de ses imports.

Une vidéo verticale et courte devient automatiquement un Short côté YouTube ;
on n'a rien de spécial à faire, sinon envoyer le fichier avec un titre et une
description. Un envoi coûte 1 600 unités de quota sur les 10 000 journalières :
six par jour, bien plus que le rythme de Bernard.

Le jeton de rafraîchissement expire au bout de sept jours tant que l'écran de
consentement du projet Google reste en mode « test » ; il faut publier
l'application pour qu'il tienne (comme pour Gmail).
"""

import logging
import os
from datetime import datetime, timedelta

import requests

from settings.models import get_config, set_config, delete_config

log = logging.getLogger(__name__)

AUTH_URL = 'https://accounts.google.com/o/oauth2/v2/auth'
TOKEN_URL = 'https://oauth2.googleapis.com/token'
UPLOAD_URL = 'https://www.googleapis.com/upload/youtube/v3/videos'
THUMBNAIL_URL = 'https://www.googleapis.com/upload/youtube/v3/thumbnails/set'
CHANNELS_URL = 'https://www.googleapis.com/youtube/v3/channels'

# Téléverser une vidéo, lire les statistiques publiques (vues, likes,
# commentaires), et gérer les commentaires. force-ssl est le scope que Google
# exige pour RÉPONDRE à un commentaire — il n'en existe pas de plus fin : il
# autorise aussi modérer et supprimer. On s'en sert uniquement pour lire et
# répondre ; le reste, on n'y touche pas.
SCOPE = ('https://www.googleapis.com/auth/youtube.upload '
         'https://www.googleapis.com/auth/youtube.readonly '
         'https://www.googleapis.com/auth/youtube.force-ssl')
# Catégorie « News & Politics » — la plus juste pour des chroniques d'actualité.
CATEGORY_NEWS = '25'

KEY_REFRESH = 'youtube_refresh_token'
KEY_CHANNEL = 'youtube_channel_title'
KEY_PRIVACY = 'youtube_privacy'          # public / unlisted / private
KEY_AUTH_ERROR = 'youtube_auth_error'

_TIMEOUT = 30


class YouTubeError(RuntimeError):
    pass


class YouTubeAuthError(YouTubeError):
    pass


def _client():
    """Le client OAuth est partagé avec Drive — même projet Google."""
    import gdrive
    return gdrive._client_id(), gdrive._client_secret()


def has_client_credentials():
    cid, secret = _client()
    return bool(cid and secret)


def refresh_token():
    return (get_config(KEY_REFRESH) or '').strip()


def is_connected():
    return bool(refresh_token())


def channel_title():
    return (get_config(KEY_CHANNEL) or '').strip()


def privacy():
    return (get_config(KEY_PRIVACY) or 'public').strip()


def set_privacy(value):
    set_config(KEY_PRIVACY, value if value in ('public', 'unlisted', 'private') else 'public')


def auth_error():
    return (get_config(KEY_AUTH_ERROR) or '').strip()


def _note_auth_error(message):
    try:
        if (get_config(KEY_AUTH_ERROR) or '') != message:
            set_config(KEY_AUTH_ERROR, message)
        import alerts
        from flask import url_for
        try:
            lien = url_for('admin_settings.index', _external=True) + '#youtube'
        except Exception:
            lien = None
        alerts.notify_once('youtube',
                           "YouTube déconnecté — reconnexion nécessaire",
                           "La connexion YouTube a expiré ou été révoquée : "
                           f"{message}\n\nLes vidéos ne partiront plus sur YouTube "
                           "tant que la chaîne n'est pas reconnectée.",
                           action_url=lien, action_label="Reconnecter YouTube")
    except Exception:
        log.exception("YouTube : impossible de noter la panne d'autorisation")


def _clear_auth_error():
    try:
        if get_config(KEY_AUTH_ERROR):
            delete_config(KEY_AUTH_ERROR)
        import alerts
        alerts.clear('youtube')
    except Exception:
        log.exception("YouTube : impossible d'effacer la panne d'autorisation")


def disconnect():
    for cle in (KEY_REFRESH, KEY_CHANNEL):
        delete_config(cle)
    _clear_auth_error()


# ─── OAuth ──────────────────────────────────────────────────

def authorization_url(redirect_uri, state):
    from urllib.parse import urlencode
    cid, _ = _client()
    if not cid:
        raise YouTubeError("Renseignez d'abord l'identifiant et le secret OAuth Google (voir Réglages).")
    params = {
        'client_id': cid,
        'redirect_uri': redirect_uri,
        'response_type': 'code',
        'scope': SCOPE,
        'access_type': 'offline',
        'prompt': 'consent',
        'state': state,
        'include_granted_scopes': 'true',
    }
    return f'{AUTH_URL}?{urlencode(params)}'


def exchange_code(code, redirect_uri):
    cid, secret = _client()
    if not code:
        raise YouTubeError("Google n'a renvoyé aucun code d'autorisation.")
    resp = requests.post(TOKEN_URL, data={
        'client_id': cid, 'client_secret': secret, 'code': code,
        'grant_type': 'authorization_code', 'redirect_uri': redirect_uri,
    }, timeout=_TIMEOUT)
    if resp.status_code != 200:
        raise YouTubeError(f"Google a refusé l'autorisation : {resp.text[:200]}")
    jeton = (resp.json() or {}).get('refresh_token')
    if not jeton:
        raise YouTubeError("Google n'a pas renvoyé de refresh token. Réessayez la connexion.")
    set_config(KEY_REFRESH, jeton.strip())
    _clear_auth_error()
    try:
        set_config(KEY_CHANNEL, _channel_title(_access_token()))
    except YouTubeError:
        pass


def _access_token():
    cid, secret = _client()
    jeton = refresh_token()
    if not (cid and secret and jeton):
        raise YouTubeAuthError("YouTube n'est pas connecté.")
    resp = requests.post(TOKEN_URL, data={
        'client_id': cid, 'client_secret': secret,
        'refresh_token': jeton, 'grant_type': 'refresh_token',
    }, timeout=_TIMEOUT)
    if resp.status_code != 200:
        brut = resp.text[:200]
        message = ("L'autorisation YouTube a expiré ou a été révoquée par Google."
                   if 'invalid_grant' in brut else
                   f"Autorisation YouTube refusée : {brut[:160]}")
        _note_auth_error(message)
        raise YouTubeAuthError(message + " Reconnectez la chaîne.")
    tok = (resp.json() or {}).get('access_token')
    if not tok:
        raise YouTubeError("Réponse Google sans jeton d'accès.")
    _clear_auth_error()
    return tok


def _channel_title(token):
    r = requests.get(CHANNELS_URL, params={'part': 'snippet', 'mine': 'true'},
                     headers={'Authorization': f'Bearer {token}'}, timeout=_TIMEOUT)
    if r.status_code != 200:
        raise YouTubeError(f"Chaîne YouTube illisible : {r.text[:160]}")
    items = (r.json() or {}).get('items') or []
    if not items:
        raise YouTubeError("Ce compte Google n'a pas de chaîne YouTube.")
    return ((items[0].get('snippet') or {}).get('title') or '')[:200]


def verify_credentials():
    """Non-destructive check for the settings page."""
    try:
        titre = _channel_title(_access_token())
        return True, f"Connecté à la chaîne « {titre or 'sans nom'} »."
    except YouTubeError as exc:
        return False, str(exc)


def subscriber_count():
    """Nombre d'abonnés de la chaîne, ou None si indisponible."""
    r = requests.get(CHANNELS_URL, params={'part': 'statistics', 'mine': 'true'},
                     headers={'Authorization': f'Bearer {_access_token()}'}, timeout=_TIMEOUT)
    if r.status_code != 200:
        raise YouTubeError(f"Statistiques de chaîne illisibles : {r.text[:160]}")
    items = (r.json() or {}).get('items') or []
    if not items:
        return None
    v = (items[0].get('statistics') or {}).get('subscriberCount')
    return int(v) if v is not None else None


def check_auth(force=False):
    """Why the stored authorisation is refused, or '' — cached, like Gmail's."""
    import time
    if not is_connected():
        return ''
    deja = auth_error()
    if deja:
        return deja
    if not force and time.time() - _CHECK[0] < 600:
        return ''
    try:
        _access_token()
    except YouTubeAuthError as exc:
        return auth_error() or str(exc)
    except Exception:
        return ''
    _CHECK[0] = time.time()
    return ''


_CHECK = [0.0]


# ─── Publication ────────────────────────────────────────────

def _description(titre, caption):
    """Le texte sous la vidéo. On ajoute #Shorts, qui aide YouTube à la ranger
    comme un Short, et une signature courte."""
    corps = (caption or '').strip()
    pieds = "\n\nUne chronique de Bernard Poignant · bernardpoignant.fr\n#Shorts"
    # YouTube coupe à 5 000 caractères ; on garde de la marge pour le pied.
    return (corps[:4800] + pieds).strip()


def _premiere_image(path):
    """La toute première image d'une vidéo, en JPEG (ffmpeg). None si l'outil
    manque ou échoue — on ne bloque jamais une publication pour une vignette."""
    import subprocess
    import tempfile
    out = None
    try:
        fd, out = tempfile.mkstemp(suffix='.jpg')
        os.close(fd)
        subprocess.run(['ffmpeg', '-y', '-loglevel', 'error', '-i', path,
                        '-frames:v', '1', '-q:v', '2', out],
                       check=True, capture_output=True, timeout=120)
        with open(out, 'rb') as fh:
            data = fh.read()
        return data or None
    except Exception as exc:  # noqa: BLE001
        log.warning("Première image indisponible (%s) : %s", os.path.basename(path or ''), exc)
        return None
    finally:
        if out and os.path.exists(out):
            try:
                os.remove(out)
            except OSError:
                pass


def _vignette(path, titre):
    """Première image de la vidéo, avec le titre incrusté en bas sur un bandeau
    sombre (police EB Garamond, filet rouge). Renvoie le JPEG. En cas d'échec,
    renvoie la première image brute, et None si même ça échoue."""
    frame = _premiere_image(path)
    if not frame:
        return None
    titre = (titre or '').strip()
    if not titre:
        return frame
    try:
        import io as _io
        from PIL import Image, ImageDraw, ImageFont

        img = Image.open(_io.BytesIO(frame)).convert('RGB')
        W, H = img.size
        draw = ImageDraw.Draw(img, 'RGBA')
        fontpath = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                                'livre', 'fonts', 'ebg-700-normal.ttf')
        marge = int(W * 0.07)
        maxw = W - 2 * marge

        def _lignes(font):
            lignes, cur = [], ''
            for mot in titre.split():
                essai = (cur + ' ' + mot).strip()
                if draw.textlength(essai, font=font) <= maxw:
                    cur = essai
                else:
                    if cur:
                        lignes.append(cur)
                    cur = mot
            if cur:
                lignes.append(cur)
            return lignes

        size = max(20, int(W / 13))
        font = ImageFont.truetype(fontpath, size)
        lignes = _lignes(font)
        while len(lignes) > 3 and size > 20:
            size = int(size * 0.88)
            font = ImageFont.truetype(fontpath, size)
            lignes = _lignes(font)

        asc, desc = font.getmetrics()
        lh = asc + desc + int(size * 0.18)
        band_h = lh * len(lignes) + int(size * 1.0)
        band_top = H - band_h

        # Bandeau dégradé (transparent en haut, sombre en bas) pour la lisibilité.
        overlay = Image.new('RGBA', (W, band_h), (0, 0, 0, 0))
        od = ImageDraw.Draw(overlay)
        for i in range(band_h):
            od.line([(0, i), (W, i)], fill=(10, 15, 30, int(210 * (i / band_h))))
        img.paste(overlay, (0, band_top), overlay)
        # Filet rouge (marque).
        draw.rectangle([0, band_top, W, band_top + max(4, int(H * 0.006))], fill=(225, 0, 15, 255))

        y = band_top + int(size * 0.6)
        for ln in lignes:
            tw = draw.textlength(ln, font=font)
            draw.text(((W - tw) / 2, y), ln, font=font, fill=(255, 255, 255, 255))
            y += lh

        out = _io.BytesIO()
        img.save(out, 'JPEG', quality=90)
        return out.getvalue()
    except Exception as exc:  # noqa: BLE001
        log.warning("Vignette titrée indisponible : %s", exc)
        return frame


def set_thumbnail(video_id, image_bytes, token=None):
    """Définir la miniature d'une vidéo YouTube. Renvoie (ok, détail).

    Nécessite le scope force-ssl (déjà demandé) et une chaîne vérifiée par
    Google ; sinon l'API renvoie 403. Best-effort : l'appelant ne doit pas
    faire échouer la publication si la vignette est refusée."""
    if not image_bytes:
        return False, "image vide"
    try:
        token = token or _access_token()
    except YouTubeError as exc:
        return False, str(exc)
    try:
        r = requests.post(
            THUMBNAIL_URL,
            params={'videoId': video_id, 'uploadType': 'media'},
            headers={'Authorization': f'Bearer {token}', 'Content-Type': 'image/jpeg'},
            data=image_bytes, timeout=120)
    except requests.RequestException as exc:
        return False, f"connexion interrompue : {exc}"
    if r.status_code not in (200, 201):
        return False, _explain(r, "miniature refusée")
    return True, 'ok'


def upload(path, title, caption=None, privacy_status=None, made_for_kids=False,
           thumbnail_first_frame=True, thumbnail_title=None):
    """Envoyer un fichier sur YouTube. Renvoie (ok, video_id_ou_erreur).

    Téléversement « resumable » : un POST ouvre la session et renvoie l'adresse
    d'envoi dans l'en-tête Location, puis un PUT pousse les octets. En un seul
    morceau — nos clips font quelques dizaines de mégaoctets, bien en deçà de
    ce qu'une requête encaisse — ce qui évite de gérer la reprise par plages.
    """
    if not path or not os.path.exists(path):
        return False, "Le fichier du montage est introuvable."
    taille = os.path.getsize(path)
    if not taille:
        return False, "Le fichier du montage est vide."
    try:
        token = _access_token()
    except YouTubeError as exc:
        return False, str(exc)

    corps = {
        'snippet': {
            'title': (title or 'Chronique')[:100],
            'description': _description(title, caption),
            'categoryId': CATEGORY_NEWS,
        },
        'status': {
            'privacyStatus': privacy_status or privacy(),
            'selfDeclaredMadeForKids': bool(made_for_kids),
        },
    }
    try:
        ouverture = requests.post(
            UPLOAD_URL,
            params={'uploadType': 'resumable', 'part': 'snippet,status'},
            headers={'Authorization': f'Bearer {token}',
                     'Content-Type': 'application/json; charset=UTF-8',
                     'X-Upload-Content-Type': 'video/mp4',
                     'X-Upload-Content-Length': str(taille)},
            json=corps, timeout=_TIMEOUT)
    except requests.RequestException as exc:
        return False, f"Connexion à YouTube interrompue : {exc}"
    if ouverture.status_code not in (200, 201):
        return False, _explain(ouverture, "ouverture de l'envoi refusée")
    lien = ouverture.headers.get('Location')
    if not lien:
        return False, "YouTube n'a pas renvoyé d'adresse d'envoi."

    try:
        with open(path, 'rb') as fh:
            envoi = requests.put(
                lien, data=fh, timeout=600,
                headers={'Content-Type': 'video/mp4', 'Content-Length': str(taille)})
    except requests.RequestException as exc:
        return False, f"Envoi à YouTube interrompu : {exc}"
    if envoi.status_code not in (200, 201):
        return False, _explain(envoi, "envoi refusé")
    vid = (envoi.json() or {}).get('id')
    if not vid:
        return False, "YouTube n'a pas renvoyé d'identifiant de vidéo."

    # Miniature = première image de la vidéo. Best-effort : on n'échoue pas la
    # publication si l'extraction (ffmpeg) ou l'envoi de la vignette rate.
    if thumbnail_first_frame:
        img = _vignette(path, thumbnail_title if thumbnail_title is not None else title)
        if img:
            ok_vignette, detail_vignette = set_thumbnail(vid, img, token=token)
            if not ok_vignette:
                log.warning("Miniature non définie pour %s : %s", vid, detail_vignette)
    return True, vid


def _explain(resp, defaut):
    try:
        err = (resp.json() or {}).get('error') or {}
    except ValueError:
        return f"{defaut} ({resp.status_code})"
    message = (err.get('message') or '').strip()
    # Le quota journalier épuisé : un cas fréquent et réparable (il revient le
    # lendemain), qui mérite d'être nommé plutôt que noyé.
    if resp.status_code == 403 and 'quota' in message.lower():
        return "Quota YouTube du jour épuisé — réessayez demain, ou demandez un quota plus large à Google."
    return f"{defaut} : {message or resp.status_code}"


def fetch_stats(video_ids):
    """{video_id: {'views','likes','comments'}} pour une liste d'identifiants.

    `videos.list` lit les statistiques publiques, cinquante identifiants par
    appel, un seul point de quota par appel : lire toute la chaîne coûte presque
    rien. Demande le scope youtube.readonly, ajouté à l'autorisation.
    """
    ids = [v for v in (video_ids or []) if v]
    if not ids:
        return {}
    token = _access_token()
    out = {}
    for debut in range(0, len(ids), 50):
        lot = ids[debut:debut + 50]
        r = requests.get('https://www.googleapis.com/youtube/v3/videos',
                         params={'part': 'statistics', 'id': ','.join(lot)},
                         headers={'Authorization': f'Bearer {token}'}, timeout=_TIMEOUT)
        if r.status_code != 200:
            raise YouTubeError(_explain(r, "statistiques illisibles"))
        for item in (r.json() or {}).get('items') or []:
            st = item.get('statistics') or {}
            out[item['id']] = {
                'views': int(st.get('viewCount') or 0),
                'likes': int(st.get('likeCount') or 0),
                'comments': int(st.get('commentCount') or 0),
            }
    return out


def video_url(video_id):
    return f'https://www.youtube.com/watch?v={video_id}' if video_id else None


# ─── Commentaires ───────────────────────────────────────────

def fetch_comments(video_id, limit=100):
    """Les commentaires de premier niveau d'une vidéo. Liste de dicts normalisés.

    Lecture seule (youtube.readonly suffit). On ne descend pas dans les
    réponses : Bernard répond aux commentaires du public, pas aux fils entre
    spectateurs.
    """
    if not video_id:
        return []
    token = _access_token()
    out = []
    page = None
    lus = 0
    while lus < limit:
        params = {'part': 'snippet', 'videoId': video_id,
                  'maxResults': min(100, limit - lus), 'order': 'time',
                  'textFormat': 'plainText'}
        if page:
            params['pageToken'] = page
        r = requests.get('https://www.googleapis.com/youtube/v3/commentThreads',
                         params=params, headers={'Authorization': f'Bearer {token}'},
                         timeout=_TIMEOUT)
        if r.status_code == 403 and 'disabled comments' in r.text.lower():
            break
        if r.status_code != 200:
            raise YouTubeError(_explain(r, "commentaires illisibles"))
        data = r.json() or {}
        for item in data.get('items') or []:
            top = ((item.get('snippet') or {}).get('topLevelComment') or {})
            sn = top.get('snippet') or {}
            out.append({
                'external_id': top.get('id'),
                'author': sn.get('authorDisplayName'),
                'text': sn.get('textOriginal') or sn.get('textDisplay') or '',
                'likes': sn.get('likeCount'),
                'posted_at': sn.get('publishedAt'),
            })
            lus += 1
        page = data.get('nextPageToken')
        if not page:
            break
    return out


def reply_to_comment(parent_id, text):
    """Répondre à un commentaire. Renvoie (ok, id_ou_erreur). Exige force-ssl."""
    if not (parent_id and (text or '').strip()):
        return False, "réponse vide"
    try:
        token = _access_token()
    except YouTubeError as exc:
        return False, str(exc)
    try:
        r = requests.post('https://www.googleapis.com/youtube/v3/comments',
                          params={'part': 'snippet'},
                          headers={'Authorization': f'Bearer {token}',
                                   'Content-Type': 'application/json'},
                          json={'snippet': {'parentId': parent_id,
                                            'textOriginal': text.strip()[:9000]}},
                          timeout=_TIMEOUT)
    except requests.RequestException as exc:
        return False, f"Connexion à YouTube interrompue : {exc}"
    if r.status_code not in (200, 201):
        return False, _explain(r, "réponse refusée")
    return True, (r.json() or {}).get('id') or 'ok'
