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
from graphisme.models import GraphismeWork

log = logging.getLogger(__name__)

graphisme_bp = Blueprint('graphisme', __name__, url_prefix='/graphisme',
                         template_folder='templates')
admin_graphisme_bp = Blueprint('admin_graphisme', __name__, url_prefix='/admin/alain',
                               template_folder='templates')


def _oeuvres():
    # work_date DESC laisse les NULL en dernier sous MySQL ; puis plus récent déposé.
    return GraphismeWork.query.order_by(GraphismeWork.work_date.desc(),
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
    return render_template('graphisme_public.html', oeuvres=_oeuvres())


# ─── Espace d'Alain ────────────────────────────────────────────────────────

@admin_graphisme_bp.route('/')
@graphisme_required
def index():
    return render_template('graphisme_admin.html', oeuvres=_oeuvres(), edit=None)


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
    oeuvre = GraphismeWork(
        title=titre,
        description=(request.form.get('description') or '').strip() or None,
        work_date=_parse_date(request.form.get('work_date')),
        image_url=url, thumb_url=thumb, width=w, height=h)
    db.session.add(oeuvre)
    db.session.commit()
    flash(f"« {titre} » ajouté.", 'success')
    return redirect(url_for('admin_graphisme.index'))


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
    for url in (oeuvre.image_url, oeuvre.thumb_url):
        _supprimer_s3(url)
    db.session.delete(oeuvre)
    db.session.commit()
    flash("Œuvre supprimée.", 'info')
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
