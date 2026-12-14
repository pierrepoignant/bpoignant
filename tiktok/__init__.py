"""Admin section for TikTok clips.

Available everywhere, unlike the video editing tool: the clips and their text
are ordinary content Bernard manages from production, even though the editing
that produces them only runs on the development machine.
"""

from datetime import datetime, timedelta

import os

from flask import (
    Blueprint, abort, flash, jsonify, redirect, render_template, request, url_for,
)

from sqlalchemy.exc import IntegrityError

from init_db import db
from flask_login import current_user

from auth import admin_required
from tiktok.models import TikTokPost, VideoView, TikTokComment

import logging

log = logging.getLogger(__name__)

# Public : la seule route TikTok ouverte, pour compter les lectures.
public_tiktok_bp = Blueprint('tiktok_public', __name__, url_prefix='/tiktok')

admin_tiktok_bp = Blueprint('admin_tiktok', __name__, url_prefix='/admin/tiktok',
                            template_folder='templates')


@admin_tiktok_bp.route('/')
@admin_required
def list_posts():
    # Plain .desc(): MySQL already sorts NULLs last on a descending order, and
    # .nullslast() emits PostgreSQL-only syntax that MySQL rejects outright.
    posts = TikTokPost.query.order_by(
        TikTokPost.posted_at.desc(), TikTokPost.created_at.desc()).all()
    import storage, video, apify

    # Renders available to attach — only meaningful on the dev machine. Each
    # carries its date, duration and title so the picker can show something
    # more identifiable than a hex filename.
    local_videos = video.local_renders()

    from newsletter.models import MinuteSend
    from newsletter import _mailable_query
    envois = {m.post_id for m in MinuteSend.query.all()}
    # Lectures sur le site, comptées d'une requête groupée plutôt qu'une par
    # ligne — la liste tient des dizaines de clips.
    vues_site = dict(
        db.session.query(VideoView.post_id, db.func.count(VideoView.id))
        .group_by(VideoView.post_id).all()
    )
    import linkedin
    from sqlalchemy import func
    totaux = db.session.query(
        func.count(TikTokPost.id),
        func.coalesce(func.sum(TikTokPost.views), 0),
        func.coalesce(func.sum(TikTokPost.likes), 0),
        func.max(TikTokPost.scraped_at),
    ).filter(TikTokPost.boosted.is_(False)).first()
    from tiktok import comments as commentaires
    return render_template('tiktok_admin_list.html', posts=posts,
                           compte=apify.profile(),
                           commentaires=commentaires.compter([p.id for p in posts]),
                           commentaires_etat=commentaires.etat_global(),
                           commentaires_estimation=sum(min(p.comments_count or 0, commentaires.COMMENTS_PAR_POST)
                                                       for p in posts if p.posted_url),
                           nb_posts=totaux[0], total_vues=int(totaux[1] or 0),
                           total_likes=int(totaux[2] or 0), dernier_relevé=totaux[3],
                           minute_sent=envois, site_views=vues_site,
                           linkedin_ok=linkedin.is_configured(),
                           minute_count=_mailable_query('minute').count(),
                           mon_email=getattr(current_user, 'email', '') or '',
                           storage_ok=storage.is_configured(),
                           apify_ok=apify.is_configured(),
                           video_enabled=video.is_enabled(),
                           local_videos=local_videos)


@admin_tiktok_bp.route('/sync', methods=['POST'])
@admin_required
def sync():
    """Pull the account's posts from TikTok via Apify.

    TikTok is the source of truth: Bernard posts from the phone, and this
    reflects what is actually online rather than what we intended to publish.
    Re-running updates the figures on existing rows instead of duplicating.
    """
    import apify

    if not apify.is_configured():
        flash("Apify n'est pas configuré — renseignez le jeton dans Réglages.", 'danger')
        return redirect(url_for('admin_tiktok.list_posts'))

    try:
        result = sync_posts(full=False)
    except apify.ApifyError as exc:
        flash(f"Récupération impossible : {exc}", 'danger')
        return redirect(url_for('admin_tiktok.list_posts'))

    message = f"{result['created']} nouveau(x) post(s), {result['updated']} mis à jour."
    if result['skipped']:
        message += (f" {result['skipped']} post(s) de plus de {RECENT_DAYS} jours"
                    " laissés de côté — ils seront actualisés cette nuit.")
    flash(message, 'success')
    # Revenir d'où l'on vient : le bouton existe sur deux pages.
    retour = request.referrer or ''
    if '/stats' in retour:
        return redirect(url_for('admin_tiktok.stats'))
    return redirect(url_for('admin_tiktok.list_posts'))


# Au-delà de ce délai, les chiffres d'un post ne bougent plus guère : c'est la
# nuit qu'on les rafraîchit, pas à chaque clic sur « Récupérer les posts ».
RECENT_DAYS = 7


def sync_posts(full=False):
    """Pull the profile from Apify and upsert the posts.

    A manual refresh is nearly always about a clip just published, so it
    creates every new post it finds but only re-reads the figures of those
    published in the last RECENT_DAYS. The rest keep the numbers they already
    have until the nightly run, which passes full=True and refreshes
    everything — an old post's counters barely move, and re-writing them on
    every click buys nothing.

    Returns a dict of created / updated / skipped counts.
    """
    import apify

    items = apify.scrape_profile()
    try:
        return _upsert(items, full=full)
    except IntegrityError:
        # Two syncs can overlap — the actor run takes minutes, and a second
        # click (or the nightly job crossing a manual refresh) starts a fresh
        # one. Both then see the same clip as new and both insert it. Retry
        # once against the rows the other run committed; the items are already
        # in hand, so this costs no second Apify run.
        log.warning('tiktok sync: insertion concurrente, nouvelle tentative')
        db.session.rollback()
        return _upsert(items, full=full)


def _upsert(items, full=False):
    """Write one batch of scraped items to the database.

    Existing rows are read up front rather than queried inside the loop. A
    query per item autoflushes the half-built row added by the previous
    iteration, which is how a feed listing the same clip twice used to end in
    a duplicate-key error rather than an update.
    """
    import apify

    # Abonnés TikTok : captés au passage depuis l'auteur d'un post scrapé
    # (authorMeta.fans), stockés en config pour le rapport hebdomadaire.
    try:
        fans = next((((it.get('authorMeta') or {}).get('fans'))
                     for it in items
                     if (it.get('authorMeta') or {}).get('fans') is not None), None)
        if fans is not None:
            from settings.models import set_config
            set_config('tiktok_followers', str(int(fans)))
    except Exception:  # noqa: BLE001
        log.debug('tiktok: abonnés non captés depuis le scrape', exc_info=True)

    by_tiktok_id, by_url = {}, {}
    for post in TikTokPost.query.all():
        if post.tiktok_id:
            by_tiktok_id[post.tiktok_id] = post
        if post.posted_url:
            by_url[post.posted_url] = post

    created = updated = skipped = 0
    now = datetime.utcnow()
    cutoff = now - timedelta(days=RECENT_DAYS)
    # Clips edited in HyperFrame arrive here before TikTok has them (TikTok is posted by hand, after): their row
    # waits with the video and no tiktok_id. The scraped clip is matched to it instead of becoming a second row.
    waiting = [post for post in TikTokPost.query.filter(TikTokPost.tiktok_id.is_(None),
                                                         TikTokPost.video_url.isnot(None),
                                                         TikTokPost.created_at >= now - timedelta(days=14))]

    for raw in items:
        item = apify.normalise(raw)
        tiktok_id = str(item['id']) if item.get('id') else None
        url = item.get('url')
        if not tiktok_id and not url:
            continue

        post = by_tiktok_id.get(tiktok_id) if tiktok_id else None
        if post is None and url:
            post = by_url.get(url)

        if post is None:
            post = _waiting_match(waiting, item)
            if post is not None:
                waiting.remove(post)
                updated += 1
        if post is None:
            post = TikTokPost(title=_title_from_caption(item.get('text')) or 'Clip TikTok',
                              tiktok_id=tiktok_id)
            db.session.add(post)
            created += 1
        else:
            # Trust the date already on the row; fall back to the scraped one
            # for posts recorded before posted_at was populated.
            published = post.posted_at or _parse_time(item.get('created_at'))
            if not full and published is not None and published < cutoff:
                skipped += 1
                continue
            updated += 1

        # Index the row straight away, under both keys: a feed that lists the
        # same clip twice then updates it the second time instead of adding a
        # second row with the same id.
        if tiktok_id:
            post.tiktok_id = tiktok_id
            by_tiktok_id[tiktok_id] = post
        if url:
            post.posted_url = url
            by_url[url] = post

        # The caption on TikTok is what viewers actually saw; keep it in sync.
        if item.get('text'):
            post.caption = item['text']
            if not post.title or post.title == 'Clip TikTok':
                post.title = _title_from_caption(item['text'])
        post.views = item.get('views')
        post.likes = item.get('likes')
        post.comments_count = item.get('comments')
        post.shares = item.get('shares')
        post.scraped_at = now
        if not post.posted_at:
            post.posted_at = _parse_time(item.get('created_at')) or now

    db.session.commit()
    return {'created': created, 'updated': updated, 'skipped': skipped,
            'seen': len(items)}


def _norm(text):
    import unicodedata
    text = unicodedata.normalize('NFKD', (text or '').lower())
    return ' '.join(''.join(c if c.isalnum() else ' ' for c in text if not unicodedata.combining(c)).split())


def _waiting_match(waiting, item):
    """The HyperFrame row a freshly scraped TikTok clip is, if any.

    Same first line as the post text (Bernard pastes the text HyperFrame gives him), or else the same title; and
    when neither matches but a single clip waits and TikTok dates this one after it, that one."""
    if not waiting:
        return None
    first = _norm(_title_from_caption(item.get('text')))
    if first:
        for post in waiting:
            if first in (_norm(_title_from_caption(post.caption)), _norm(post.title)):
                return post
    when = _parse_time(item.get('created_at'))
    if len(waiting) == 1 and when and timedelta(0) <= when - waiting[0].created_at <= timedelta(days=3):
        return waiting[0]
    return None


def _title_from_caption(text, limit=200):
    """The caption's first line, which is how Bernard writes them: a headline,
    a blank line, then the argument.

    Slicing the first 200 characters instead ran the headline into the body —
    "Retraites : deux visions, un compromis possible ?Lors de leur débat…" —
    which is what a video rich result would have shown as its title.
    """
    for line in (text or '').splitlines():
        line = line.strip()
        if line:
            return line[:limit]
    return (text or '')[:limit]


def _parse_time(value):
    """Actors return either an ISO string or a unix timestamp."""
    if not value:
        return None
    try:
        return datetime.utcfromtimestamp(int(value))
    except (TypeError, ValueError):
        pass
    try:
        return datetime.fromisoformat(str(value).replace('Z', '+00:00')).replace(tzinfo=None)
    except ValueError:
        return None


def _auto_themes(post):
    """Classify a clip against the article themes, from its transcript.

    Uses the same closed vocabulary and the same prompt as the articles, so a
    clip and an article on the same subject land on the same theme page. An
    untagged clip is fine; a wrongly tagged one is not, so any failure returns
    nothing rather than a guess.
    """
    from articles import _theme_by_name
    from articles.ai_summary import generate_themes

    text = '\n\n'.join(p for p in (post.caption, post.transcript) if p)
    if not text.strip():
        return []
    try:
        names = generate_themes(post.title or 'Vidéo', text) or []
        return [_theme_by_name(n) for n in names]
    except Exception:
        log.exception('AI themes failed for tiktok post %s', post.id)
        return []


@admin_tiktok_bp.route('/<int:post_id>/themes', methods=['POST'])
@admin_required
def update_themes(post_id):
    """Set a clip's themes by hand, or ask the AI for them."""
    from articles.models import Theme

    post = db.session.get(TikTokPost, post_id) or abort(404)
    if request.form.get('auto'):
        themes = _auto_themes(post)
        if not themes:
            flash("Le classement automatique n'a rien renvoyé.", 'danger')
        post.themes = themes or post.themes
    else:
        ids = request.form.getlist('themes', type=int)
        post.themes = Theme.query.filter(Theme.id.in_(ids)).all() if ids else []
    db.session.commit()
    flash("Thèmes enregistrés.", 'success')
    return redirect(url_for('admin_tiktok.edit', post_id=post.id))


@admin_tiktok_bp.route('/videos/refresh-facebook', methods=['POST'])
@admin_required
def refresh_facebook_videos():
    """Relever le profil Facebook et rattacher ses chiffres aux vidéos
    (par URL posée à la main, puis par le texte de la légende à 90 %)."""
    from articles import refresh_facebook_profile
    try:
        n = refresh_facebook_profile()
        flash(f"Profil Facebook relevé : {n} publication(s) mise(s) à jour.", 'success')
    except Exception as exc:  # noqa: BLE001
        flash(f"Relevé Facebook impossible : {exc}", 'danger')
    return redirect(url_for('admin_tiktok.videos'))


@admin_tiktok_bp.route('/videos')
@admin_required
def videos():
    """Les vidéos de La Minute et ce qui en a été fait.

    Distincte de la liste des posts TikTok : celle-ci recense ce qui a été
    scrapé, y compris des posts sans fichier. Ici on ne montre que les vidéos
    montées, et pour chacune où elle est passée — TikTok, X, LinkedIn, et
    l'envoi de La Minute.
    """
    import linkedin
    import video as video_mod
    from newsletter import _mailable_query
    from newsletter.models import MinuteSend

    montrer_masquees = request.args.get('masquees') == '1'
    q = TikTokPost.query.filter(TikTokPost.video_url.isnot(None))
    if not montrer_masquees:
        q = q.filter(TikTokPost.hidden.is_(False))
    clips = q.order_by(TikTokPost.posted_at.desc()).all()
    n_masquees = TikTokPost.query.filter(TikTokPost.video_url.isnot(None),
                                         TikTokPost.hidden.is_(True)).count()
    envois = {}
    for m in MinuteSend.query.order_by(MinuteSend.sent_at.desc()).all():
        envois.setdefault(m.post_id, m)
    vues = dict(
        db.session.query(VideoView.post_id, db.func.count(VideoView.id))
        .group_by(VideoView.post_id).all()
    )
    # Combien de posts scrapés attendent encore leur fichier : c'est ce qui
    # justifie d'aller voir la liste des posts.
    a_rattacher = TikTokPost.query.filter(TikTokPost.video_url.is_(None)).count()
    return render_template(
        'tiktok_admin_videos.html', clips=clips, minute_sends=envois,
        a_rattacher=a_rattacher,
        montrer_masquees=montrer_masquees, n_masquees=n_masquees,
        commentaires=__import__('tiktok.comments', fromlist=['compter']).compter([c.id for c in clips]),
        site_views=vues, minute_count=_mailable_query('minute').count(),
        linkedin_ok=linkedin.is_configured(),
        youtube_ok=__import__('youtube').is_connected(),
        meta_ok=__import__('meta').is_connected(),
        ig_ok=__import__('meta').instagram_ready(),
        video_enabled=video_mod.is_enabled(),
        mon_email=getattr(current_user, 'email', '') or '',
    )


@admin_tiktok_bp.route('/<int:post_id>/stats')
@admin_required
def post_stats(post_id):
    """Tout ce qu'on sait d'un clip, plateforme par plateforme.

    Les chiffres viennent de quatre sources qui ne se comparent pas : TikTok
    par le scrapeur, X par son API, le site par nos propres lectures, la
    lettre par les envois. Ils sont donc présentés côte à côte et datés, plutôt
    que additionnés en un total qui ne voudrait rien dire.
    """
    from datetime import timedelta
    from newsletter.models import MinuteSend, MinuteDelivery

    post = db.session.get(TikTokPost, post_id) or abort(404)

    jours = request.args.get('days', 30, type=int) or 30
    jours = max(7, min(jours, 365))
    depuis = datetime.utcnow() - timedelta(days=jours)

    # Lectures sur le site, jour par jour : la seule série dont nous ayons
    # l'historique — les autres plateformes ne donnent qu'un total actuel.
    par_jour = dict(
        db.session.query(db.func.date(VideoView.created_at), db.func.count(VideoView.id))
        .filter(VideoView.post_id == post.id, VideoView.created_at >= depuis)
        .group_by(db.func.date(VideoView.created_at)).all()
    )
    serie, curseur = [], depuis.date()
    fin = datetime.utcnow().date()
    while curseur <= fin:
        serie.append({'jour': curseur.strftime('%d/%m'),
                      'complet': curseur.strftime('%d/%m/%Y'),
                      'lectures': par_jour.get(curseur, 0)})
        curseur += timedelta(days=1)

    envois = (MinuteSend.query.filter_by(post_id=post.id)
              .order_by(MinuteSend.sent_at.desc()).all())
    return render_template(
        'tiktok_admin_post_stats.html', p=post, jours=jours, serie=serie,
        vues_site=VideoView.query.filter_by(post_id=post.id).count(),
        vues_site_fenetre=sum(x['lectures'] for x in serie),
        envois=envois,
        destinataires=MinuteDelivery.query.filter_by(post_id=post.id).count(),
    )


@admin_tiktok_bp.route('/stats')
@admin_required
def stats():
    """TikTok's own figures. Shares the aggregation and the presentation with
    the X page — same buckets, same caveats, different platform."""
    from tweets import platform_stats, _stats_args, RANGES, GROUPS

    days, group = _stats_args()
    data = platform_stats(days, group)
    return render_template('tiktok_admin_stats.html',
                           points=data['tiktok'], totals=data['tiktok_totals'],
                           days=data['days'], group=data['group'],
                           excluded=data['excluded'],
                           ranges=RANGES, groups=GROUPS)


@admin_tiktok_bp.route('/<int:post_id>/visibilite', methods=['POST'])
@admin_required
def toggle_visibilite(post_id):
    """Masquer / réafficher une vidéo du site public (La Minute)."""
    post = db.session.get(TikTokPost, post_id) or abort(404)
    post.hidden = not post.hidden
    db.session.commit()
    flash("Vidéo masquée du site." if post.hidden else "Vidéo réaffichée sur le site.", 'success')
    return redirect(request.referrer or url_for('admin_tiktok.videos'))


@admin_tiktok_bp.route('/<int:post_id>/boosted', methods=['POST'])
@admin_required
def toggle_boosted(post_id):
    """Mark a post as promoted, or unmark it. Promoted posts are left out of
    the statistics — their reach was bought, and averaging it with the organic
    posts describes neither."""
    post = db.session.get(TikTokPost, post_id)
    if post is None:
        abort(404)
    post.boosted = not post.boosted
    db.session.commit()
    flash("Post marqué comme sponsorisé — il sort des statistiques."
          if post.boosted else
          "Post repassé en organique — il revient dans les statistiques.", 'success')
    return redirect(url_for('admin_tiktok.list_posts'))


def attach_render(post, path):
    """Attach a local render to a scraped post: upload it, take its poster,
    and carry over what the montage knows.

    Factored out of the route so the automatic flow can do exactly the same
    thing as a click, rather than a near-copy that drifts from it.
    Returns None on success, an error message otherwise.
    """
    import storage
    import video

    try:
        with open(path, 'rb') as fh:
            post.video_url = storage.upload_video(fh, os.path.basename(path), 'video/mp4')
    except storage.StorageError as exc:
        return f"Envoi impossible : {exc}"

    post.duration_seconds = video.probe_duration(path)

    # La transcription et le bandeau vivent dans le job de montage, sur cette
    # machine uniquement : sans recopie ici, ils n'existent nulle part côté
    # production.
    job = video.job_for_render(path) or {}
    if job.get('transcript') and not post.transcript:
        post.transcript = job['transcript']
    if job.get('title') and not post.banner_title:
        post.banner_title = job['title']

    # Image d'attente : sans elle la vidéo est un rectangle noir sur la page
    # publique, et c'est aussi la vignette attendue pour un résultat vidéo.
    try:
        poster = video.thumbnail(os.path.basename(path))
        if poster:
            with open(poster, 'rb') as fh:
                post.poster_url = storage.upload_poster(
                    fh, f'{os.path.splitext(os.path.basename(path))[0]}.jpg')
    except Exception:
        log.exception('poster upload failed for post %s', post.id)

    if post.transcript and not post.themes:
        post.themes = _auto_themes(post)

    db.session.commit()
    return None


@admin_tiktok_bp.route('/<int:post_id>/attach', methods=['POST'])
@admin_required
def attach_video(post_id):
    """Attach one of the renders sitting on the dev machine to a scraped post.

    Only possible where the files are — the production server never sees them,
    which is why this route exists solely when the video tool is enabled.
    """
    import video
    if not video.is_enabled():
        abort(404)

    post = db.session.get(TikTokPost, post_id) or abort(404)
    name = (request.form.get('filename') or '').strip()
    path = os.path.join(video.WORKDIR, os.path.basename(name))
    if not name or not os.path.isfile(path):
        flash("Fichier introuvable sur le serveur.", 'danger')
        return redirect(url_for('admin_tiktok.list_posts'))

    erreur = attach_render(post, path)
    if erreur:
        flash(erreur, 'danger')
    else:
        flash("Vidéo attachée au post."
              + (" Transcription enregistrée." if post.transcript else ""), 'success')
    return redirect(url_for('admin_tiktok.edit', post_id=post.id))


def tweet_text_for(post, limit=280):
    """The text that would go to X: the one already sent if there is one,
    otherwise the caption condensed to fit.

    Restored after a block edit removed it while leaving its callers behind —
    publishing a clip to X raised NameError instead of posting.
    """
    return post.x_text or _tweet_text(post, limit=limit)


def _tweet_text(post, limit=280):
    """The caption, made to fit X without being hacked off mid-sentence.

    TikTok allows 2200 characters and Bernard uses them — the first clip's
    caption was 465. Slicing at 280 cut it mid-word, so an over-long caption is
    rewritten in his voice instead, falling back to a word-boundary trim with
    an ellipsis when the AI is unavailable.
    """
    import x as xapi
    from articles.ai_summary import condense_for_tweet

    text = (post.caption or post.title or '').strip()
    if not text or len(text) <= limit:
        return text
    try:
        shorter = condense_for_tweet(text, limit=limit - 5)
    except Exception:
        shorter = None
    return shorter or xapi._truncate(text, limit)


def post_to_x_backend(post, texte=None):
    """Publish a clip on X. Returns (ok, tweet_id_or_error).

    Shared by the button and the automatic flow, so the two cannot drift: the
    video always comes from the bucket, which is what lets this run from
    production as well as from the machine that produced it.
    """
    import tempfile
    import requests as http
    import x as xapi
    from init_db import db

    if post.x_post_id:
        return False, "déjà publié"
    if not post.video_url:
        return False, "aucune vidéo"
    if not xapi.is_configured():
        return False, "X n'est pas configuré"

    texte = (texte or '').strip() or tweet_text_for(post)
    if not texte:
        return False, "aucun texte à publier"

    tmp = None
    try:
        with http.get(post.video_url, stream=True, timeout=180) as resp:
            if resp.status_code != 200:
                return False, f"vidéo illisible dans le stockage ({resp.status_code})"
            fd, tmp = tempfile.mkstemp(suffix='.mp4')
            with os.fdopen(fd, 'wb') as fh:
                for chunk in resp.iter_content(1024 * 256):
                    fh.write(chunk)
        media_id, err = xapi.upload_video(tmp)
        if err:
            return False, f"envoi de la vidéo refusé : {err}"
        ok, detail = xapi.post_tweet(texte, media_ids=[media_id])
    finally:
        if tmp:
            try:
                os.remove(tmp)
            except OSError:
                pass

    if not ok:
        return False, str(detail)
    post.x_post_id = str(detail) if detail else None
    post.x_posted_at = datetime.utcnow()
    post.x_text = texte
    db.session.commit()
    return True, post.x_post_id


def post_to_linkedin_backend(post, texte=None):
    """Publish a clip on LinkedIn. Returns (ok, post_urn_or_error)."""
    import tempfile
    import requests as http
    import linkedin
    from init_db import db

    if post.linkedin_post_id:
        return False, "déjà publié"
    if not post.video_url:
        return False, "aucune vidéo"
    if not linkedin.is_configured():
        return False, "LinkedIn n'est pas connecté"

    texte = (texte or '').strip() or (post.caption or post.title or '')
    tmp = None
    try:
        with http.get(post.video_url, stream=True, timeout=180) as resp:
            if resp.status_code != 200:
                return False, f"vidéo illisible dans le stockage ({resp.status_code})"
            fd, tmp = tempfile.mkstemp(suffix='.mp4')
            with os.fdopen(fd, 'wb') as fh:
                for chunk in resp.iter_content(1024 * 256):
                    fh.write(chunk)
        ok, detail = linkedin.post_video(tmp, texte, titre=post.title)
    finally:
        if tmp:
            try:
                os.remove(tmp)
            except OSError:
                pass

    if not ok:
        return False, str(detail)
    post.linkedin_post_id = str(detail) if detail else None
    post.linkedin_posted_at = datetime.utcnow()
    db.session.commit()
    return True, post.linkedin_post_id


def refresh_youtube_stats(log_fn=print):
    """Relever les chiffres YouTube de toutes les vidéos publiées. Un seul appel
    par tranche de cinquante, donc quasi rien en quota."""
    import youtube
    from init_db import db
    if not youtube.is_connected():
        log_fn("YouTube n'est pas connecté — rien à faire.")
        return 0
    posts = TikTokPost.query.filter(TikTokPost.youtube_video_id.isnot(None)).all()
    if not posts:
        return 0
    par_id = {p.youtube_video_id: p for p in posts}
    try:
        stats = youtube.fetch_stats(list(par_id))
    except youtube.YouTubeError as exc:
        log_fn(f"statistiques YouTube indisponibles : {exc}")
        return 0
    maintenant = datetime.utcnow()
    n = 0
    for vid, chiffres in stats.items():
        post = par_id.get(vid)
        if post is None:
            continue
        post.youtube_views = max(post.youtube_views or 0, chiffres['views'])  # jamais à la baisse
        post.youtube_likes = chiffres['likes']
        post.youtube_comments = chiffres['comments']
        post.youtube_metrics_at = maintenant
        n += 1
    db.session.commit()
    log_fn(f"chiffres YouTube relevés pour {n} vidéo(s).")
    return n


def backfill_youtube(limit=6, log_fn=print):
    """Publier sur YouTube les clips qui n'y sont pas encore, du plus ancien au
    plus récent, jusqu'à `limit` ou l'épuisement du quota.

    Le quota YouTube n'autorise que six envois par jour : on avance par petites
    fournées quotidiennes plutôt qu'en un bloc. Un échec « quota épuisé »
    arrête la fournée proprement, pour reprendre le lendemain là où on en était.
    """
    import youtube
    from init_db import db
    if not youtube.is_connected():
        log_fn("YouTube n'est pas connecté — rien à faire.")
        return 0, 0
    clips = (TikTokPost.query
             .filter(TikTokPost.video_url.isnot(None),
                     TikTokPost.youtube_video_id.is_(None))
             .order_by(TikTokPost.posted_at.asc(), TikTokPost.id.asc())
             .limit(limit).all())
    faits = 0
    for post in clips:
        ok, detail = post_to_youtube_backend(post)
        if ok:
            faits += 1
            log_fn(f"publié : {post.title[:50]} → {youtube.video_url(detail)}")
        else:
            log_fn(f"échec : {post.title[:50]} — {detail}")
            # Quota épuisé : inutile d'insister, on reprendra demain.
            if 'quota' in str(detail).lower():
                log_fn("Quota du jour épuisé — arrêt, reprise demain.")
                break
    reste = (TikTokPost.query
             .filter(TikTokPost.video_url.isnot(None),
                     TikTokPost.youtube_video_id.is_(None)).count())
    log_fn(f"{faits} publiée(s) ; {reste} encore à faire.")
    return faits, reste


def backfill_meta(limit=1, log_fn=print):
    """Publier sur Facebook et Instagram les clips qui n'y sont pas encore, du
    plus ancien au plus récent, jusqu'à `limit` clips.

    Un clip est « à faire » s'il manque sur l'un ou l'autre réseau ; chaque run
    en traite un seul, poussé sur les deux réseaux là où il manque. Appelé
    plusieurs fois par jour par le CronJob, l'arriéré s'écoule au compte-gouttes.
    Sert aussi de filet : un clip que l'enchaînement après montage aurait manqué
    est rattrapé ici.
    """
    import meta
    if not meta.is_connected():
        log_fn("Facebook n'est pas connecté — rien à faire.")
        return 0, 0
    from sqlalchemy import or_
    clips = (TikTokPost.query
             .filter(TikTokPost.video_url.isnot(None),
                     or_(TikTokPost.fb_post_id.is_(None),
                         TikTokPost.instagram_media_id.is_(None)))
             .order_by(TikTokPost.posted_at.asc(), TikTokPost.id.asc())
             .limit(limit).all())
    faits = 0
    for post in clips:
        bouts = []
        if not post.fb_post_id and meta.facebook_ready():
            ok, detail = post_to_facebook_backend(post)
            bouts.append('Facebook' if ok else f'Facebook échoué ({detail})')
        if not post.instagram_media_id and meta.instagram_ready():
            ok, detail = post_to_instagram_backend(post)
            bouts.append('Instagram' if ok else f'Instagram échoué ({detail})')
        if bouts:
            faits += 1
            log_fn(f"{post.posted_at:%Y-%m-%d} · {post.title[:45]} → " + ', '.join(bouts))
    from sqlalchemy import or_ as _or
    reste = (TikTokPost.query
             .filter(TikTokPost.video_url.isnot(None),
                     _or(TikTokPost.fb_post_id.is_(None),
                         TikTokPost.instagram_media_id.is_(None))).count())
    log_fn(f"{faits} clip(s) traité(s) ; {reste} encore à faire.")
    return faits, reste


def post_to_facebook_backend(post, texte=None):
    """Publier un clip sur la Page Facebook. Renvoie (ok, id_ou_erreur)."""
    import meta
    from init_db import db
    if post.fb_post_id:
        return False, "déjà publié"
    if not post.video_url:
        return False, "aucune vidéo"
    if not meta.facebook_ready():
        return False, "Facebook n'est pas connecté"
    legende = (texte or '').strip() or (post.caption or post.title or '')
    ok, detail = meta.post_to_page(post.video_url, legende)
    if not ok:
        return False, str(detail)
    post.fb_post_id = str(detail)
    post.fb_posted_at = datetime.utcnow()
    db.session.commit()
    return True, post.fb_post_id


def post_to_instagram_backend(post, texte=None):
    """Publier un clip en Reel Instagram. Renvoie (ok, media_id_ou_erreur)."""
    import meta
    from init_db import db
    if post.instagram_media_id:
        return False, "déjà publié"
    if not post.video_url:
        return False, "aucune vidéo"
    if not meta.instagram_ready():
        return False, "Instagram n'est pas rattaché"
    legende = (texte or '').strip() or (post.caption or post.title or '')
    ok, detail = meta.post_reel(post.video_url, legende)
    if not ok:
        return False, str(detail)
    post.instagram_media_id = str(detail)
    post.instagram_posted_at = datetime.utcnow()
    db.session.commit()
    return True, post.instagram_media_id


@admin_tiktok_bp.route('/<int:post_id>/post-facebook', methods=['POST'])
@admin_required
def post_to_facebook(post_id):
    post = db.session.get(TikTokPost, post_id) or abort(404)
    ok, detail = post_to_facebook_backend(post)
    flash("Vidéo publiée sur Facebook." if ok else f"Échec Facebook : {detail}",
          'success' if ok else 'danger')
    return redirect(request.referrer or url_for('admin_tiktok.edit', post_id=post_id))


@admin_tiktok_bp.route('/<int:post_id>/post-instagram', methods=['POST'])
@admin_required
def post_to_instagram(post_id):
    post = db.session.get(TikTokPost, post_id) or abort(404)
    ok, detail = post_to_instagram_backend(post)
    flash("Reel publié sur Instagram." if ok else f"Échec Instagram : {detail}",
          'success' if ok else 'danger')
    return redirect(request.referrer or url_for('admin_tiktok.edit', post_id=post_id))


def refresh_meta_stats(log_fn=print):
    """Relever les chiffres Facebook et Instagram de toutes les vidéos publiées."""
    import meta
    from init_db import db
    n = 0
    maintenant = datetime.utcnow()
    # Les vues sont cumulées : elles ne peuvent que monter. Si l'API renvoie
    # moins (le champ `views` de Meta s'est mis à répondre 0), on garde l'ancien
    # chiffre plutôt que d'effacer une audience réelle. Cf. l'incident du
    # 14/12 où un relevé avait fait tomber la Page de 350k à ~0.
    for post in TikTokPost.query.filter(TikTokPost.fb_post_id.isnot(None)).all():
        st = meta.facebook_stats(post.fb_post_id)
        if st:
            post.fb_views = max(post.fb_views or 0, st['views']); post.meta_metrics_at = maintenant; n += 1
    for post in TikTokPost.query.filter(TikTokPost.instagram_media_id.isnot(None)).all():
        st = meta.instagram_stats(post.instagram_media_id)
        if st:
            post.instagram_views = max(post.instagram_views or 0, st['views'])
            post.instagram_likes = st['likes']
            post.instagram_comments = st['comments']; post.meta_metrics_at = maintenant; n += 1
    db.session.commit()
    log_fn(f"chiffres Meta relevés pour {n} publication(s).")
    return n


def post_to_youtube_backend(post, texte=None):
    """Publier un clip sur YouTube (en Short). Renvoie (ok, video_id_ou_erreur)."""
    import tempfile
    import requests as http
    import youtube
    from init_db import db

    if post.youtube_video_id:
        return False, "déjà publié"
    if not post.video_url:
        return False, "aucune vidéo"
    if not youtube.is_connected():
        return False, "YouTube n'est pas connecté"

    legende = (texte or '').strip() or (post.caption or post.title or '')
    tmp = None
    try:
        with http.get(post.video_url, stream=True, timeout=180) as resp:
            if resp.status_code != 200:
                return False, f"vidéo illisible dans le stockage ({resp.status_code})"
            fd, tmp = tempfile.mkstemp(suffix='.mp4')
            with os.fdopen(fd, 'wb') as fh:
                for chunk in resp.iter_content(1024 * 256):
                    fh.write(chunk)
        ok, detail = youtube.upload(tmp, post.title, caption=legende,
                                    thumbnail_title=(post.banner_title or post.title))
    finally:
        if tmp:
            try:
                os.remove(tmp)
            except OSError:
                pass

    if not ok:
        return False, str(detail)
    post.youtube_video_id = str(detail)
    post.youtube_posted_at = datetime.utcnow()
    db.session.commit()
    return True, post.youtube_video_id


@admin_tiktok_bp.route('/<int:post_id>/post-youtube', methods=['POST'])
@admin_required
def post_to_youtube(post_id):
    post = db.session.get(TikTokPost, post_id) or abort(404)
    ok, detail = post_to_youtube_backend(post)
    if ok:
        flash("Vidéo publiée sur YouTube.", 'success')
    else:
        flash(f"Échec de la publication sur YouTube : {detail}", 'danger')
    return redirect(request.referrer or url_for('admin_tiktok.edit', post_id=post_id))


@admin_tiktok_bp.route('/<int:post_id>/post-x', methods=['POST'])
@admin_required
def post_to_x(post_id):
    """Publish this clip on X, with the text as reviewed on screen."""
    post = db.session.get(TikTokPost, post_id) or abort(404)
    ok, detail = post_to_x_backend(post, request.form.get('x_text'))
    if ok:
        flash("Clip publié sur X.", 'success')
    else:
        flash(f"Publication sur X impossible : {detail}", 'danger')
    return redirect(url_for('admin_tiktok.edit', post_id=post.id))


@admin_tiktok_bp.route('/<int:post_id>/edit')
@admin_required
def edit(post_id):
    """Everything editable about one clip, on its own page.

    The list carried five textareas per row, which made a page of a dozen
    clips unreadable and unscrollable. The list is now a row per clip; the
    writing happens here.
    """
    import storage, video
    from articles.models import Theme
    from newsletter import _mailable_query
    from newsletter.models import MinuteSend, MinuteDelivery

    from tiktok import comments as commentaires
    post = db.session.get(TikTokPost, post_id) or abort(404)
    return render_template(
        'tiktok_admin_edit.html', p=post,
        commentaires_a_traiter=post.tiktok_comments.filter_by(hidden=False).count(),
        all_themes=Theme.query.order_by(Theme.name).all(),
        video_enabled=video.is_enabled(), local_videos=video.local_renders(),
        storage_ok=storage.is_configured(),
        minute_sends=(MinuteSend.query.filter_by(post_id=post.id)
                      .order_by(MinuteSend.sent_at.desc()).all()),
        minute_delivered=MinuteDelivery.query.filter_by(post_id=post.id).count(),
        minute_count=_mailable_query('minute').count(),
        site_views=VideoView.query.filter_by(post_id=post.id).count(),
        mon_email=getattr(current_user, 'email', '') or '',
    )


# ─── Commentaires ───────────────────────────────────────────

@admin_tiktok_bp.route('/commentaires/tout', methods=['POST'])
@admin_required
def comments_refresh_all():
    """Read and draft for every clip that has a TikTok address, in the background."""
    from flask import current_app
    from tiktok import comments as commentaires
    ids = [p.id for p in TikTokPost.query.filter(TikTokPost.posted_url.isnot(None)).all()]
    if not commentaires.refresh_all(current_app._get_current_object(), ids):
        flash("Une lecture de tous les commentaires est déjà en cours.", 'danger')
    return redirect(url_for('admin_tiktok.list_posts'))


@admin_tiktok_bp.route('/commentaires/etat')
@admin_required
def comments_state():
    from tiktok import comments as commentaires
    return jsonify(commentaires.etat_global())


@admin_tiktok_bp.route('/<int:post_id>/commentaires')
@admin_required
def comments_page(post_id):
    """The clip's comments on a page of their own, newest first.

    Made for a phone: this is read on the sofa with TikTok open in the other
    hand, the reply copied from here and pasted there.
    """
    from tiktok import comments as commentaires
    post = db.session.get(TikTokPost, post_id) or abort(404)
    return render_template(
        'tiktok_admin_comments.html', p=post,
        commentaires=commentaires.visibles(post),
        masques=post.tiktok_comments.filter_by(hidden=True).count(),
        lus_le=(db.session.query(db.func.max(TikTokComment.scraped_at))
                .filter(TikTokComment.post_id == post.id).scalar()),
    )


@admin_tiktok_bp.route('/<int:post_id>/commentaires/lire', methods=['POST'])
@admin_required
def comments_refresh(post_id):
    """Read the clip's comments on TikTok and have the engine propose replies."""
    from tiktok import comments as commentaires
    post = db.session.get(TikTokPost, post_id) or abort(404)
    try:
        flash(commentaires.refresh(post), 'success')
    except commentaires.CommentsError as exc:
        db.session.rollback()
        flash(str(exc), 'danger')
    except Exception as exc:
        db.session.rollback()
        log.exception('commentaires : lecture impossible (%s)', post_id)
        flash(f"Lecture des commentaires impossible : {exc}", 'danger')
    return redirect(url_for('admin_tiktok.comments_page', post_id=post_id))


@admin_tiktok_bp.route('/<int:post_id>/commentaires/<int:comment_id>/masquer', methods=['POST'])
@admin_required
def comment_hide(post_id, comment_id):
    """Tick: done with this one. Answers JSON so the line fades without a reload.

    Nothing is deleted — the comment keeps its text and its proposal, it just
    stops being shown. `visible=1` brings it back.
    """
    ligne = db.session.get(TikTokComment, comment_id)
    if ligne is None or ligne.post_id != post_id:
        abort(404)
    masquer = request.form.get('visible') != '1'
    ligne.hidden = masquer
    ligne.hidden_at = datetime.utcnow() if masquer else None
    db.session.commit()
    if request.headers.get('X-Requested-With') == 'fetch':
        return jsonify({'ok': True, 'hidden': ligne.hidden})
    return redirect(url_for('admin_tiktok.comments_page', post_id=post_id))


@admin_tiktok_bp.route('/<int:post_id>/commentaires/<int:comment_id>/proposer', methods=['POST'])
@admin_required
def comment_suggest(post_id, comment_id):
    """Ask the engine again for this one comment — after a first pass judged
    it needed no answer, or to get another wording."""
    from tiktok import comments as commentaires
    post = db.session.get(TikTokPost, post_id) or abort(404)
    ligne = db.session.get(TikTokComment, comment_id)
    if ligne is None or ligne.post_id != post_id:
        abort(404)
    try:
        commentaires.suggest_replies(post, [ligne],
                                     consigne=(request.form.get('consigne') or '').strip() or None)
    except commentaires.CommentsError as exc:
        db.session.rollback()
        if request.headers.get('X-Requested-With') == 'fetch':
            return jsonify({'ok': False, 'erreur': str(exc)}), 400
        flash(str(exc), 'danger')
        return redirect(url_for('admin_tiktok.comments_page', post_id=post_id))
    if request.headers.get('X-Requested-With') == 'fetch':
        return jsonify({'ok': True, 'reponse': ligne.suggested_reply, 'note': ligne.suggestion_note})
    return redirect(url_for('admin_tiktok.comments_page', post_id=post_id))


@admin_tiktok_bp.route('/<int:post_id>/update', methods=['POST'])
@admin_required
def update(post_id):
    """Edit the five texts of a clip, or record the URL once it is posted.

    They are genuinely different things — an editorial title, the band burnt
    into the picture, what was said, what was published on TikTok, and what
    was published on X — and editing one must not overwrite another.
    """
    post = db.session.get(TikTokPost, post_id) or abort(404)

    for champ in ('title', 'banner_title', 'caption', 'transcript', 'x_text'):
        if champ in request.form:
            valeur = (request.form.get(champ) or '').strip()
            setattr(post, champ, valeur or None)

    if 'posted_url' in request.form:
        post.posted_url = (request.form.get('posted_url') or '').strip() or None

    if 'fb_profile_post_url' in request.form:
        post.fb_profile_post_url = (request.form.get('fb_profile_post_url') or '').strip() or None

    if not post.title:
        post.title = _title_from_caption(post.caption) or 'Clip TikTok'

    db.session.commit()
    flash("Post enregistré.", 'success')
    return redirect(url_for('admin_tiktok.edit', post_id=post.id))


@public_tiktok_bp.route('/videos/<int:post_id>/vue', methods=['POST'])
def record_view(post_id):
    """Record that a visitor started playing this clip on the site.

    Answers 204 whatever happens: this is fired from a page as a side effect,
    and a counter that fails must never surface an error to a reader.
    """
    from analytics.tracking import _visitor_hash, _client_ip, _BOT_RE

    try:
        if db.session.get(TikTokPost, post_id) is None:
            return ('', 204)
        # Ne pas compter les lectures de l'administrateur, comme pour les pages.
        if getattr(current_user, 'is_authenticated', False) and getattr(current_user, 'is_admin', False):
            return ('', 204)

        # Même filtre que les pages vues : un robot qui exécute le script ne
        # regarde pas la vidéo, et gonflerait un compteur destiné à mesurer
        # une audience réelle.
        ua = request.headers.get('User-Agent', '')
        if not ua or _BOT_RE.search(ua):
            return ('', 204)

        visiteur = _visitor_hash(_client_ip(), ua)
        source = (request.form.get('source') or request.referrer or '')[:120] or None
        # Une lecture par visiteur, par vidéo et par jour : le hachage tourne
        # chaque jour, donc relancer la même vidéo dix fois ne compte qu'une.
        deja = VideoView.query.filter_by(post_id=post_id, visitor_hash=visiteur).first()
        if deja is None:
            db.session.add(VideoView(post_id=post_id, visitor_hash=visiteur,
                                     source=source))
            db.session.commit()
    except Exception:
        db.session.rollback()
        log.exception('video view not recorded (post %s)', post_id)
    return ('', 204)


@admin_tiktok_bp.route('/<int:post_id>/minute/test', methods=['POST'])
@admin_required
def send_minute_test(post_id):
    """Send this clip to one address only."""
    from newsletter import send_minute_test as envoyer_test, _EMAIL_RE
    from mail import is_configured as mail_is_configured

    post = db.session.get(TikTokPost, post_id) or abort(404)
    to = (request.form.get('email') or getattr(current_user, 'email', '') or '').strip()
    if not _EMAIL_RE.match(to):
        flash("Adresse de test invalide.", 'danger')
        return redirect(url_for('admin_tiktok.list_posts'))
    if not mail_is_configured():
        flash("SendGrid n'est pas configuré — envoi impossible.", 'danger')
        return redirect(url_for('admin_tiktok.list_posts'))

    ok = envoyer_test(post, to, intro=(request.form.get('intro') or '').strip() or None)
    flash(f"E-mail de test envoyé à {to}." if ok
          else "L'envoi du test a échoué — voir les journaux.",
          'success' if ok else 'danger')
    return redirect(url_for('admin_tiktok.list_posts'))


@admin_tiktok_bp.route('/<int:post_id>/linkedin', methods=['POST'])
@admin_required
def post_to_linkedin(post_id):
    """Publish this clip on LinkedIn."""
    post = db.session.get(TikTokPost, post_id) or abort(404)
    ok, detail = post_to_linkedin_backend(post, request.form.get('text'))
    if ok:
        flash("Clip publié sur LinkedIn.", 'success')
    else:
        flash(f"Publication sur LinkedIn impossible : {detail}", 'danger')
    return redirect(url_for('admin_tiktok.edit', post_id=post.id))


@admin_tiktok_bp.route('/<int:post_id>/minute', methods=['POST'])
@admin_required
def send_minute(post_id):
    """Send this clip to the Minute subscribers."""
    from newsletter import enqueue_minute_send, minute_recipients
    from mail import is_configured as mail_is_configured

    post = db.session.get(TikTokPost, post_id) or abort(404)
    if not post.video_url:
        flash("Ce post n'a pas de vidéo à envoyer.", 'danger')
        return redirect(url_for('admin_tiktok.list_posts'))
    if not mail_is_configured():
        flash("SendGrid n'est pas configuré — envoi impossible.", 'danger')
        return redirect(url_for('admin_tiktok.list_posts'))

    recipients, skipped = minute_recipients(post)
    if not recipients:
        flash("Tous les abonnés de La Minute ont déjà reçu ce clip." if skipped
              else "Aucun abonné à La Minute.", 'info')
        return redirect(url_for('admin_tiktok.list_posts'))

    send = enqueue_minute_send(post, sent_by=current_user,
                               intro=(request.form.get('intro') or '').strip() or None)
    flash(f"Envoi en cours à {send.recipient_count} abonné(s) de La Minute."
          + (f" {skipped} l'avaient déjà reçu." if skipped else ""), 'success')
    return redirect(url_for('admin_tiktok.list_posts'))


@admin_tiktok_bp.route('/<int:post_id>/delete', methods=['POST'])
@admin_required
def delete(post_id):
    """Remove the row. The object stays in the bucket on purpose — deleting a
    row by accident should not destroy the only copy of a clip."""
    post = db.session.get(TikTokPost, post_id) or abort(404)
    db.session.delete(post)
    db.session.commit()
    flash("Post supprimé (la vidéo reste dans le stockage).", 'success')
    return redirect(url_for('admin_tiktok.list_posts'))
