"""Rapport hebdomadaire de La Minute — envoyé chaque lundi 7 h à Bernard.

Trois volets, comme demandé :
  1. Portée vidéo de la semaine (vues prises par vidéo + total), relevées en
     direct — les plateformes ne donnent que du cumulé « à vie », donc on
     photographie chaque lundi et on fait la différence avec le lundi d'avant.
     Plus les visiteurs du site, avec un historique sur 12 semaines (données
     réelles, horodatées dès maintenant).
  2. Des conseils tirés des chiffres de la semaine.
  3. Le nombre d'abonnés par réseau, avec l'historique sur 12 semaines (qui se
     constitue au fil des lundis).

Le relevé « à vie » n'a pas de passé : la toute première semaine pose la
référence, les gains hebdomadaires apparaissent dès le lundi suivant.
"""
import logging
from datetime import datetime, timedelta

from flask import (Blueprint, current_app, flash, redirect,
                   render_template, request, url_for)
from sqlalchemy import func

from auth import admin_required
from weekly.models import StatSnapshot

log = logging.getLogger(__name__)

admin_weekly_bp = Blueprint('admin_weekly', __name__,
                            url_prefix='/admin/weekly',
                            template_folder='templates')

LIBELLES = {'tiktok': 'TikTok', 'youtube': 'YouTube', 'instagram': 'Instagram',
            'facebook': 'Facebook', 'x': 'X', 'site': 'Site'}
ORDRE_PLATEFORMES = ['facebook', 'tiktok', 'instagram', 'youtube', 'x', 'site']
ORDRE_ABONNES = ['tiktok', 'instagram', 'facebook', 'youtube', 'x']


def _n(v):
    return int(v or 0)


# --- État courant (cumulé « à vie ») -------------------------------------

def _etat_courant():
    """(liste de vidéos avec leur portée cumulée, totaux par plateforme)."""
    from tiktok.models import TikTokPost, VideoView
    from init_db import db
    sv = dict(db.session.query(VideoView.post_id, func.count(VideoView.id))
              .group_by(VideoView.post_id).all())
    posts = TikTokPost.query.filter(TikTokPost.video_url.isnot(None),
                                    TikTokPost.hidden.is_(False)).all()
    videos, tot = [], {k: 0 for k in ('site', 'tiktok', 'x', 'youtube', 'facebook', 'instagram')}
    for p in posts:
        s = _n(sv.get(p.id)); tk = _n(p.views); xx = _n(p.x_view_count)
        yt = _n(p.youtube_views); fb = _n(p.fb_views) + _n(p.fb_profile_views)
        ig = _n(p.instagram_views)
        videos.append({'id': p.id, 'titre': p.title or f'Vidéo {p.id}',
                       'reach': s + tk + xx + yt + fb + ig, 'posted_at': p.posted_at})
        tot['site'] += s; tot['tiktok'] += tk; tot['x'] += xx
        tot['youtube'] += yt; tot['facebook'] += fb; tot['instagram'] += ig
    return videos, tot


def collecter_abonnes(log_fn=lambda m: None):
    """Abonnés par réseau, au mieux. Chaque source est tolérante aux pannes."""
    out = {}
    try:
        import youtube
        if youtube.is_connected():
            v = youtube.subscriber_count()
            if v is not None:
                out['youtube'] = v
    except Exception as e:  # noqa: BLE001
        log_fn(f'abonnés YouTube indisponibles : {e}')
    try:
        import meta
        if meta.instagram_ready():
            v = meta.instagram_followers()
            if v is not None:
                out['instagram'] = v
    except Exception as e:  # noqa: BLE001
        log_fn(f'abonnés Instagram indisponibles : {e}')
    # Facebook = les abonnés du PROFIL personnel de Bernard (c'est lui qui porte
    # La Minute), pas la Page. Ni l'API Graph ni le scraping ne donnent les
    # abonnés d'un profil perso : on les saisit à la main dans les réglages du
    # rapport (config `facebook_abonnes_profil`). À défaut, on retombe sur la
    # Page pour ne pas laisser vide.
    try:
        from settings.models import get_config
        profil = int(get_config('facebook_abonnes_profil') or 0)
        if profil:
            out['facebook'] = profil
        else:
            import meta
            if meta.is_connected():
                v = meta.page_followers()
                if v is not None:
                    out['facebook'] = v
    except Exception as e:  # noqa: BLE001
        log_fn(f'abonnés Facebook indisponibles : {e}')
    try:
        import x as xapi
        if xapi.is_configured():
            out['x'] = int(xapi.fetch_account().get('followers') or 0)
    except Exception as e:  # noqa: BLE001
        log_fn(f'abonnés X indisponibles : {e}')
    try:
        from settings.models import get_config
        v = get_config('tiktok_followers')
        if v:
            out['tiktok'] = int(v)
    except Exception:  # noqa: BLE001
        pass
    return out


# --- Instantané ----------------------------------------------------------

def prendre_instantane(videos, totaux, abonnes, quand=None):
    from init_db import db
    quand = quand or datetime.utcnow()
    rows = [StatSnapshot(taken_at=quand, scope='video', ref=str(v['id']),
                         label=(v['titre'] or '')[:300], value=v['reach']) for v in videos]
    rows += [StatSnapshot(taken_at=quand, scope='platform', ref=k,
                          label=LIBELLES.get(k, k), value=val) for k, val in totaux.items()]
    rows += [StatSnapshot(taken_at=quand, scope='follower', ref=k,
                          label=LIBELLES.get(k, k), value=val) for k, val in abonnes.items()]
    db.session.add_all(rows)
    db.session.commit()
    return quand


def _lots(scope, avant=None):
    """taken_at distincts pour un scope, du plus récent au plus ancien."""
    from init_db import db
    q = db.session.query(StatSnapshot.taken_at).filter(StatSnapshot.scope == scope)
    if avant:
        q = q.filter(StatSnapshot.taken_at < avant)
    return [r[0] for r in q.distinct().order_by(StatSnapshot.taken_at.desc()).all()]


def _valeurs(scope, taken_at):
    return {r.ref: (r.value, r.label)
            for r in StatSnapshot.query.filter_by(scope=scope, taken_at=taken_at).all()}


# --- Visiteurs du site (données réelles, horodatées) ---------------------

def visites_hebdo(semaines=12, ref=None):
    """Visiteurs par semaine complète (lundi→dimanche), ancienne→récente."""
    from analytics.models import PageView
    from init_db import db
    ref = ref or datetime.utcnow()
    today = ref.date()
    this_monday = today - timedelta(days=today.weekday())
    out = []
    for i in range(semaines, 0, -1):
        start = this_monday - timedelta(weeks=i)
        end = start + timedelta(days=7)
        sd, ed = datetime(start.year, start.month, start.day), datetime(end.year, end.month, end.day)
        pages = PageView.query.filter(PageView.created_at >= sd, PageView.created_at < ed).count()
        uniques = db.session.query(func.count(func.distinct(PageView.visitor_hash))) \
            .filter(PageView.created_at >= sd, PageView.created_at < ed).scalar() or 0
        out.append({'start': start, 'end': end - timedelta(days=1), 'pages': pages, 'uniques': uniques})
    return out


# --- Assemblage du rapport ----------------------------------------------

def _refresh_tout(log_fn=print):
    """Relever tous les réseaux avant l'instantané (comme le bouton de la
    page portée). Chaque étape est isolée : une panne n'arrête pas le reste."""
    import tiktok
    from articles import refresh_facebook_profile, refresh_article_social_stats
    etapes = [
        ('YouTube', lambda: tiktok.refresh_youtube_stats(log_fn)),
        ('Meta (Instagram + Page)', lambda: tiktok.refresh_meta_stats(log_fn)),
        ('Articles (Page + Threads)', lambda: refresh_article_social_stats(log_fn)),
        ('TikTok (scraping)', lambda: tiktok.sync_posts(full=True)),
        ('Profil Facebook (scraping)', lambda: refresh_facebook_profile(log_fn)),
    ]
    for nom, fn in etapes:
        try:
            log_fn(f'  relevé {nom} : {fn()}')
        except Exception:  # noqa: BLE001
            log.exception('rapport hebdo — relevé %s', nom)
            log_fn(f'  relevé {nom} : échec (ignoré)')


def _pct(valeur, maxi):
    return round(100 * valeur / maxi) if maxi else 0


def _delta_pct(cur, prev):
    if not prev:
        return None
    return round(100 * (cur - prev) / prev)


# Signaux de titre pour l'analyse (tirés de l'étude des 64 vidéos) :
# un nom / un enjeu incarné porte ; la procédure institutionnelle porte peu.
NOMS_CLES = ['mélenchon', 'melenchon', 'le pen', 'hollande', 'macron', 'insoumis',
             'lfi', 'zemmour', 'bardella', 'glucksmann', 'retraite', 'extrême droite',
             'extreme droit', 'riner', 'rn', 'faurie', 'philippe']
PROCEDURE = ['budget', 'censure', 'motion', 'souveraineté', 'souverainete', 'coalition',
             'débat', 'debat', 'procédure', 'procedure', 'institution', 'réforme institutionnelle']


def _signal_titre(titre):
    t = (titre or '').lower()
    if any(k in t for k in NOMS_CLES):
        return 'fort'
    if any(k in t for k in PROCEDURE):
        return 'procedure'
    return 'neutre'


def construire_contexte(ref=None):
    """Tout ce dont l'e-mail a besoin. Les « vues de la semaine » = la portée
    (vues cumulées) des vidéos PUBLIÉES pendant la semaine — simple et parlant.
    Les abonnés et leur historique s'appuient sur les instantanés hebdomadaires."""
    ref = ref or datetime.utcnow()
    videos, totaux = _etat_courant()
    reachs = sorted((v['reach'] for v in videos), reverse=True)
    mediane = reachs[len(reachs) // 2] if reachs else 0

    # Fenêtre = dernière semaine complète (lundi→dimanche)
    hist = visites_hebdo(12, ref=ref)
    maxu = max([h['uniques'] for h in hist] or [0])
    for h in hist:
        h['pct'] = _pct(h['uniques'], maxu)
        h['label'] = h['start'].strftime('%d/%m')
    visites_semaine = hist[-1]['uniques'] if hist else 0
    visites_prec = hist[-2]['uniques'] if len(hist) > 1 else 0
    if hist:
        ws = datetime.combine(hist[-1]['start'], datetime.min.time())
        we = ws + timedelta(days=7)
    else:
        we = ref
        ws = we - timedelta(days=7)

    # Vidéos publiées pendant la semaine, avec leur portée cumulée
    videos_semaine = sorted(
        [{'titre': v['titre'], 'reach': v['reach'], 'posted_at': v['posted_at'],
          'signal': _signal_titre(v['titre'])}
         for v in videos if v['posted_at'] and ws <= v['posted_at'] < we],
        key=lambda d: d['reach'], reverse=True)
    vues_semaine = sum(v['reach'] for v in videos_semaine)
    analyse = _analyse_semaine(videos_semaine, mediane)

    # Abonnés : valeur courante + delta + historique 12 semaines (instantanés)
    lots_f = _lots('follower')
    cur_f = _valeurs('follower', lots_f[0]) if lots_f else {}
    prev_f = _valeurs('follower', lots_f[1]) if len(lots_f) > 1 else {}
    premiere_abonnes = len(lots_f) < 2
    series = {}
    for t in lots_f[:12][::-1]:
        for refk, (val, lab) in _valeurs('follower', t).items():
            series.setdefault(refk, []).append(val)
    abonnes = []
    total_ab = total_ab_delta = 0
    for k in ORDRE_ABONNES:
        if k not in cur_f:
            continue
        val = cur_f[k][0]
        prev = prev_f.get(k, (None, None))[0]
        delta = (val - prev) if (prev is not None) else None
        abonnes.append({'cle': k, 'label': LIBELLES.get(k, k), 'valeur': val,
                        'delta': delta, 'spark': _sparkline(series.get(k, []))})
        total_ab += val
        if delta:
            total_ab_delta += delta

    ctx = {
        'premiere_abonnes': premiere_abonnes,
        'periode': {'start': hist[-1]['start'] if hist else ref.date(),
                    'end': hist[-1]['end'] if hist else ref.date()},
        'resume': {
            'vues_semaine': vues_semaine,
            'videos_postees': len(videos_semaine),
            'visites_semaine': visites_semaine, 'visites_prec': visites_prec,
            'visites_delta_pct': _delta_pct(visites_semaine, visites_prec),
            'abonnes_total': total_ab, 'abonnes_delta': total_ab_delta,
        },
        'videos': videos_semaine,
        'analyse': analyse,
        'visites': hist,
        'abonnes': abonnes,
    }
    ctx['conseils'] = construire_conseils(ctx)
    return ctx


def _analyse_semaine(videos_semaine, mediane):
    """Ce qui a marché / moins marché parmi les vidéos de la semaine."""
    marche, moins = [], []
    if not videos_semaine:
        return {'marche': [], 'moins': []}
    best = videos_semaine[0]
    if best['signal'] == 'fort':
        marche.append(f"« {best['titre']} » ({_fr(best['reach'])} vues) a le mieux marché : "
                      "un nom et un enjeu clairs dès le titre — exactement ce qui fait partager.")
    else:
        marche.append(f"« {best['titre']} » ({_fr(best['reach'])} vues) a le mieux marché cette semaine.")
    for v in videos_semaine:
        if v is best:
            continue
        if v['signal'] == 'fort' and v['reach'] >= mediane:
            marche.append(f"« {v['titre']} » ({_fr(v['reach'])} vues) a bien porté : un sujet incarné.")
    for v in videos_semaine:
        if v['reach'] < mediane and (len(videos_semaine) == 1 or v is not best):
            if v['signal'] == 'procedure':
                moins.append(f"« {v['titre']} » ({_fr(v['reach'])} vues) a moins porté : sujet "
                             "institutionnel/procédural — à réincarner (un nom, un enjeu de vie) la prochaine fois.")
            else:
                moins.append(f"« {v['titre']} » ({_fr(v['reach'])} vues) est resté sous ta moyenne "
                             f"({_fr(mediane)}) : une accroche plus directe (apostrophe, « je », scène) aiderait.")
    return {'marche': marche[:3], 'moins': moins[:3]}


def _sparkline(points):
    """Mini-courbe en blocs ▁▂▃▄▅▆▇ pour l'historique d'abonnés."""
    if not points or len(points) < 2:
        return ''
    blocs = '▁▂▃▄▅▆▇█'
    lo, hi = min(points), max(points)
    if hi == lo:
        return blocs[0] * len(points)
    return ''.join(blocs[min(len(blocs) - 1, int((p - lo) / (hi - lo) * (len(blocs) - 1)))] for p in points)


def construire_conseils(ctx):
    """Conseils encourageants et concrets, tirés des chiffres de la semaine."""
    c = []
    r = ctx['resume']
    n = r['videos_postees']

    # vidéo de la semaine
    if ctx['videos']:
        best = ctx['videos'][0]
        c.append(f"🏆 <b>Ta meilleure vidéo de la semaine :</b> « {best['titre']} » "
                 f"(<b>{_fr(best['reach'])} vues</b>). Le format et le sujet à refaire.")
    # cadence
    if n == 0:
        c.append("📅 <b>Aucune vidéo publiée cette semaine.</b> La régularité est le premier "
                 "moteur de l'audience : vise au moins une à deux Minutes par semaine.")
    elif n >= 3:
        c.append(f"📅 <b>{n} vidéos cette semaine</b> — excellent rythme, continue, c'est "
                 "exactement ce qui fait grossir une audience.")
    else:
        c.append(f"📅 <b>{n} vidéo(s) cette semaine</b> ({_fr(r['vues_semaine'])} vues au total). "
                 "Une de plus la semaine prochaine et la portée suit presque toujours.")
    # abonnés
    if r['abonnes_delta'] and r['abonnes_delta'] > 0:
        c.append(f"👥 <b>+{_fr(r['abonnes_delta'])} abonnés</b> cette semaine, tous réseaux "
                 "confondus. Les abonnés voient tes vidéos en premier : c'est le socle qui dure.")
    # visiteurs du site
    if r['visites_delta_pct'] is not None:
        if r['visites_delta_pct'] >= 0:
            c.append(f"🌐 <b>{_fr(r['visites_semaine'])} visiteurs</b> sur le site cette semaine "
                     f"(+{r['visites_delta_pct']} % vs la semaine d'avant).")
        else:
            c.append(f"🌐 <b>{_fr(r['visites_semaine'])} visiteurs</b> sur le site "
                     f"({r['visites_delta_pct']} % vs la semaine d'avant) — un article ou une "
                     "vidéo relayée sur les réseaux ramène vite du monde.")
    # rappel de fond (tiré de l'analyse des 64 vidéos)
    c.append("💡 <b>Le réflexe qui marche :</b> un nom (un adversaire, une figure) et un enjeu "
             "concret dès la première phrase. Les vidéos « procédure » (budget, institutions) "
             "portent dix fois moins.")
    return c


def _fr(n):
    """Nombre à la française : 12 345."""
    try:
        return '{:,}'.format(int(n)).replace(',', ' ')
    except (TypeError, ValueError):
        return str(n)


# --- Orchestration -------------------------------------------------------

def run_weekly(send=True, refresh=True, log_fn=print):
    """Le cycle complet du lundi : relever, photographier, calculer, envoyer."""
    if refresh:
        log_fn('Relevé de tous les réseaux…')
        _refresh_tout(log_fn)
    videos, totaux = _etat_courant()
    abonnes = collecter_abonnes(log_fn)
    log_fn(f'Abonnés relevés : {", ".join(f"{LIBELLES.get(k,k)}={v}" for k, v in abonnes.items()) or "aucun"}')
    prendre_instantane(videos, totaux, abonnes, quand=datetime.utcnow())
    ctx = construire_contexte()
    if send:
        n = envoyer(ctx, log_fn)
        log_fn(f'Rapport envoyé à {n} administrateur(s).')
    return ctx


def rappel_abonnes_facebook(log_fn=print):
    """Rappel du dimanche : le nombre d'abonnés du profil Facebook est le seul
    chiffre non automatique du rapport. On invite les admins à l'actualiser
    avant le bilan du lundi."""
    from settings.models import get_config
    from mail import is_configured as mail_ok, send_email
    from auth.models import User
    if not mail_ok():
        log_fn('SendGrid non configuré — pas de rappel.')
        return 0
    admins = User.query.filter(User.is_admin.is_(True), User.email.isnot(None)).all()
    if not admins:
        return 0
    valeur = get_config('facebook_abonnes_profil') or '—'
    at = get_config('facebook_abonnes_profil_at')
    depuis = None
    if at:
        try:
            depuis = (datetime.utcnow() - datetime.fromisoformat(at)).days
        except ValueError:
            depuis = None
    with current_app.test_request_context('/', base_url='https://bernardpoignant.fr'):
        lien = url_for('admin_weekly.index', _external=True)
        html = render_template('rappel_fb.html',
                               valeur=_fr(valeur) if str(valeur).isdigit() else valeur,
                               depuis=depuis, lien=lien,
                               site_name=current_app.config.get('SITE_NAME', ''),
                               site_tagline=current_app.config.get('SITE_TAGLINE', ''))
    sujet = "Rappel : mettre à jour les abonnés Facebook"
    n = 0
    for a in admins:
        try:
            if send_email(to_email=a.email, to_name=getattr(a, 'username', None),
                          subject=sujet, html=html, categories=['rappel']):
                n += 1
        except Exception:  # noqa: BLE001
            log.exception('rappel Facebook à %s', a.email)
    log_fn(f'Rappel Facebook envoyé à {n} administrateur(s).')
    return n


def envoyer(ctx, log_fn=print):
    from mail import is_configured as mail_ok, send_email
    from auth.models import User
    if not mail_ok():
        log_fn('SendGrid non configuré — pas d’e-mail.')
        return 0
    admins = User.query.filter(User.is_admin.is_(True), User.email.isnot(None)).all()
    if not admins:
        log_fn('Aucun administrateur à qui écrire.')
        return 0
    p = ctx['periode']
    sujet = f"La semaine de La Minute — {p['start'].strftime('%d/%m')} au {p['end'].strftime('%d/%m')}"
    with current_app.test_request_context('/', base_url='https://bernardpoignant.fr'):
        ctx['lien'] = url_for('admin_weekly.index', _external=True)
        html = render_template('weekly_email.html', **ctx, fr=_fr)
    envoyes = 0
    for a in admins:
        try:
            if send_email(to_email=a.email, to_name=getattr(a, 'username', None),
                          subject=sujet, html=html, categories=['hebdo']):
                envoyes += 1
        except Exception:  # noqa: BLE001
            log.exception('rapport hebdo à %s', a.email)
    return envoyes


# --- Routes --------------------------------------------------------------

@admin_weekly_bp.route('/')
@admin_required
def index():
    """Aperçu du rapport (sans relevé ni envoi), à partir du dernier instantané."""
    from settings.models import get_config
    ctx = construire_contexte()
    ctx['lien'] = url_for('admin_weekly.index', _external=True)
    apercu = render_template('weekly_email.html', **ctx, fr=_fr)
    return render_template('weekly_admin.html', ctx=ctx, apercu=apercu, fr=_fr,
                           fb_abonnes=get_config('facebook_abonnes_profil') or '')


@admin_weekly_bp.route('/reglage', methods=['POST'])
@admin_required
def reglage():
    """Enregistrer les abonnés du PROFIL Facebook de Bernard (non accessibles
    par l'API) : c'est le chiffre Facebook du rapport."""
    from settings.models import set_config
    v = (request.form.get('facebook_abonnes_profil') or '').strip().replace(' ', '').replace(' ', '')
    set_config('facebook_abonnes_profil', str(int(v)) if v.isdigit() else '0')
    set_config('facebook_abonnes_profil_at', datetime.utcnow().isoformat(timespec='seconds'))
    flash("Abonnés Facebook (profil) enregistrés — pris en compte dès le prochain rapport.", 'success')
    return redirect(url_for('admin_weekly.index'))


@admin_weekly_bp.route('/envoyer', methods=['POST'])
@admin_required
def envoyer_maintenant():
    """Relève, photographie et envoie, en arrière-plan (comme le bouton portée)."""
    import threading
    app = current_app._get_current_object()

    def travail():
        with app.app_context():
            with app.test_request_context('/', base_url='https://bernardpoignant.fr'):
                try:
                    run_weekly(send=True, refresh=True, log_fn=lambda m: app.logger.info('hebdo: %s', m))
                except Exception:  # noqa: BLE001
                    app.logger.exception('rapport hebdo (envoi manuel)')

    threading.Thread(target=travail, name='weekly-report', daemon=True).start()
    flash("Rapport hebdomadaire en préparation (relevé de tous les réseaux + envoi) — "
          "il part par e-mail dans une à deux minutes.", 'success')
    return redirect(request.form.get('next') or url_for('admin_weekly.index'))
