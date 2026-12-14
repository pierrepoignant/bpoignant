"""Section « Graphisme & politique » — les affiches et projets d'Alain Le
Quernec avec Bernard Poignant (à la manière du livre éponyme).

Deux faces :
  - public   : /graphisme  — la galerie.
  - Alain     : /admin/alain — dépôt des œuvres (titre, description facultative,
                date), réservé aux comptes « graphiste » et aux admins.

Les images partent sur S3 (original redimensionné + vignette) via storage.py.
"""
import logging
from datetime import datetime
from urllib.parse import urlparse

from flask import (Blueprint, abort, flash, redirect, render_template,
                   request, url_for)

from auth import graphisme_required
from init_db import db
from graphisme.models import GraphismeWork, GraphismeImage

log = logging.getLogger(__name__)

graphisme_bp = Blueprint('graphisme', __name__, url_prefix='/graphisme',
                         template_folder='templates')
admin_graphisme_bp = Blueprint('admin_graphisme', __name__, url_prefix='/admin/alain',
                               template_folder='templates')

KEY_INTRO = 'graphisme_intro'
INTRO_DEFAUT = (
    "Pendant près de quarante ans, l'affichiste quimpérois Alain Le Quernec a mis "
    "son art au service des engagements de Bernard Poignant. De cette relation à la "
    "fois professionnelle et extraordinairement libre sont nées des affiches, des "
    "slogans et des visuels — pour l'emploi dans les conserveries, pour l'IVG, contre "
    "la marée noire, contre le racisme, pour l'Europe. Le créateur y revendique ses "
    "choix graphiques face aux messages à faire passer ; l'élu y raconte, souvent par "
    "l'anecdote, le contexte de chaque campagne. C'est une réflexion sur les rapports "
    "de la démocratie représentative avec l'image — et un livre d'histoire "
    "contemporaine offert au regard de tous, sur les murs de la ville."
)


def intro_texte():
    from settings.models import get_config
    return (get_config(KEY_INTRO) or '').strip() or INTRO_DEFAUT


def _oeuvres():
    # Ordre manuel (glisser-déposer) ; à défaut, le plus récent d'abord.
    return GraphismeWork.query.order_by(GraphismeWork.position.asc(),
                                        GraphismeWork.work_date.desc(),
                                        GraphismeWork.created_at.desc()).all()


def _parse_date(valeur):
    valeur = (valeur or '').strip()
    if not valeur:
        return None
    for fmt in ('%Y-%m-%d', '%d/%m/%Y', '%Y'):
        try:
            return datetime.strptime(valeur, fmt).date()
        except ValueError:
            continue
    return None


# ─── Public ──────────────────────────────────────────────────────────────

@graphisme_bp.route('/')
def index():
    return render_template('graphisme_public.html', oeuvres=_oeuvres(), intro=intro_texte())


# ─── Espace d'Alain ────────────────────────────────────────────────────────

@admin_graphisme_bp.route('/')
@graphisme_required
def index():
    return render_template('graphisme_admin.html', oeuvres=_oeuvres(), intro=intro_texte())


@admin_graphisme_bp.route('/intro', methods=['POST'])
@graphisme_required
def modifier_intro():
    from settings.models import set_config
    set_config(KEY_INTRO, (request.form.get('intro') or '').strip())
    if request.headers.get('X-Requested-With') == 'fetch':
        from flask import jsonify
        return jsonify(ok=True, at=datetime.now().strftime('%H:%M:%S'))
    flash("Introduction mise à jour.", 'success')
    return redirect(url_for('admin_graphisme.index') + '#intro')


@admin_graphisme_bp.route('/ordre', methods=['POST'])
@graphisme_required
def reordonner():
    """Enregistrer le nouvel ordre (glisser-déposer). Reçoit la liste des ids."""
    from flask import jsonify
    ids = (request.get_json(silent=True) or {}).get('ordre') or []
    for rang, oid in enumerate(ids):
        GraphismeWork.query.filter_by(id=int(oid)).update({'position': rang})
    db.session.commit()
    return jsonify(ok=True, n=len(ids))


@admin_graphisme_bp.route('/nouveau', methods=['POST'])
@graphisme_required
def creer():
    import storage
    titre = (request.form.get('title') or '').strip()
    if not titre:
        flash("Le titre est obligatoire.", 'danger')
        return redirect(url_for('admin_graphisme.index'))
    fichier = request.files.get('image')
    if not fichier or not fichier.filename:
        flash("Choisissez une image à déposer.", 'danger')
        return redirect(url_for('admin_graphisme.index'))
    try:
        url, thumb, w, h = storage.upload_image_and_thumb(fichier, prefix='graphisme')
    except storage.StorageError as exc:
        flash(f"Image refusée : {exc}", 'danger')
        return redirect(url_for('admin_graphisme.index'))
    from sqlalchemy import func
    mini = db.session.query(func.min(GraphismeWork.position)).scalar()
    oeuvre = GraphismeWork(
        title=titre,
        description=(request.form.get('description') or '').strip() or None,
        work_date=_parse_date(request.form.get('work_date')),
        image_url=url, thumb_url=thumb, width=w, height=h,
        position=(mini - 1) if mini is not None else 0)  # un nouveau dépôt arrive en tête
    db.session.add(oeuvre)
    db.session.commit()
    flash(f"« {titre} » ajouté.", 'success')
    return redirect(url_for('admin_graphisme.index'))


@admin_graphisme_bp.route('/<int:oeuvre_id>/auto', methods=['POST'])
@graphisme_required
def modifier_auto(oeuvre_id):
    """Enregistrement automatique d'un champ (titre, date ou description), à la
    volée — comme la préface du livre et le formulaire d'article."""
    from flask import jsonify
    o = GraphismeWork.query.get_or_404(oeuvre_id)
    field = (request.form.get('field') or '').strip()
    value = request.form.get('value')
    if field == 'title':
        v = (value or '').strip()
        if v:
            o.title = v[:300]
    elif field == 'description':
        o.description = (value or '').strip() or None
    elif field == 'work_date':
        o.work_date = _parse_date(value)
    else:
        return jsonify(ok=False), 400
    db.session.commit()
    return jsonify(ok=True, at=datetime.now().strftime('%H:%M:%S'))


@admin_graphisme_bp.route('/<int:oeuvre_id>/modifier', methods=['POST'])
@graphisme_required
def modifier(oeuvre_id):
    import storage
    oeuvre = GraphismeWork.query.get_or_404(oeuvre_id)
    titre = (request.form.get('title') or '').strip()
    if titre:
        oeuvre.title = titre
    oeuvre.description = (request.form.get('description') or '').strip() or None
    oeuvre.work_date = _parse_date(request.form.get('work_date'))
    fichier = request.files.get('image')
    if fichier and fichier.filename:
        try:
            url, thumb, w, h = storage.upload_image_and_thumb(fichier, prefix='graphisme')
        except storage.StorageError as exc:
            flash(f"Nouvelle image refusée : {exc}", 'danger')
            return redirect(url_for('admin_graphisme.index'))
        for ancienne in (oeuvre.image_url, oeuvre.thumb_url):
            _supprimer_s3(ancienne)
        oeuvre.image_url, oeuvre.thumb_url, oeuvre.width, oeuvre.height = url, thumb, w, h
    db.session.commit()
    flash("Œuvre mise à jour.", 'success')
    return redirect(url_for('admin_graphisme.index'))


@admin_graphisme_bp.route('/<int:oeuvre_id>/supprimer', methods=['POST'])
@graphisme_required
def supprimer(oeuvre_id):
    oeuvre = GraphismeWork.query.get_or_404(oeuvre_id)
    urls = [oeuvre.image_url, oeuvre.thumb_url]
    for im in oeuvre.extra_images:
        urls += [im.image_url, im.thumb_url]
    for url in urls:
        _supprimer_s3(url)
    db.session.delete(oeuvre)
    db.session.commit()
    flash("Œuvre supprimée.", 'info')
    return redirect(url_for('admin_graphisme.index'))


@admin_graphisme_bp.route('/<int:oeuvre_id>/image', methods=['POST'])
@graphisme_required
def ajouter_image(oeuvre_id):
    """Ajouter une image supplémentaire (variante) à un projet existant."""
    import storage
    from sqlalchemy import func
    oeuvre = GraphismeWork.query.get_or_404(oeuvre_id)
    fichier = request.files.get('image')
    if not fichier or not fichier.filename:
        flash("Choisissez une image à ajouter.", 'danger')
        return redirect(url_for('admin_graphisme.index'))
    try:
        url, thumb, w, h = storage.upload_image_and_thumb(fichier, prefix='graphisme')
    except storage.StorageError as exc:
        flash(f"Image refusée : {exc}", 'danger')
        return redirect(url_for('admin_graphisme.index'))
    rang = (db.session.query(func.max(GraphismeImage.position))
            .filter_by(work_id=oeuvre.id).scalar() or 0) + 1
    db.session.add(GraphismeImage(work_id=oeuvre.id, image_url=url, thumb_url=thumb,
                                  width=w, height=h, position=rang))
    db.session.commit()
    flash("Image ajoutée au projet.", 'success')
    return redirect(url_for('admin_graphisme.index'))


@admin_graphisme_bp.route('/image/<int:image_id>/supprimer', methods=['POST'])
@graphisme_required
def supprimer_image(image_id):
    im = GraphismeImage.query.get_or_404(image_id)
    for url in (im.image_url, im.thumb_url):
        _supprimer_s3(url)
    db.session.delete(im)
    db.session.commit()
    flash("Image supprimée.", 'info')
    return redirect(url_for('admin_graphisme.index'))


def _supprimer_s3(url):
    if not url:
        return
    try:
        import storage
        key = urlparse(url).path.lstrip('/')
        if key:
            storage.delete_file(key)
    except Exception:  # noqa: BLE001
        log.warning("Suppression S3 impossible pour %s", url, exc_info=True)
