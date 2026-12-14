from datetime import datetime

from init_db import db


class GraphismeWork(db.Model):
    """Une œuvre de la section « Graphisme & politique » : une affiche / un
    projet d'Alain Le Quernec (avec Bernard Poignant), déposée depuis l'espace
    /admin/alain. L'image et sa vignette vivent sur S3."""

    __tablename__ = 'graphisme_works'

    id = db.Column(db.Integer, primary_key=True)
    title = db.Column(db.String(300), nullable=False)
    description = db.Column(db.Text, nullable=True)        # facultative
    work_date = db.Column(db.Date, nullable=True)          # date du projet
    image_url = db.Column(db.String(600), nullable=False)
    thumb_url = db.Column(db.String(600), nullable=True)
    width = db.Column(db.Integer, nullable=True)
    height = db.Column(db.Integer, nullable=True)
    # Ordre d'affichage (glisser-déposer dans l'admin). Plus petit = plus haut.
    # À la création on le cale sur l'ordre antéchronologique (plus récent d'abord).
    position = db.Column(db.Integer, nullable=False, default=0, index=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow, nullable=False)

    extra_images = db.relationship(
        'GraphismeImage', backref='work', cascade='all, delete-orphan',
        order_by='GraphismeImage.position', lazy='selectin')

    @property
    def annee(self):
        return self.work_date.year if self.work_date else None

    @property
    def images(self):
        """Toutes les images du projet : l'image de couverture, puis les autres."""
        out = [{'image_url': self.image_url, 'thumb_url': self.thumb_url, 'cover': True, 'id': None}]
        for im in self.extra_images:
            out.append({'image_url': im.image_url, 'thumb_url': im.thumb_url, 'cover': False, 'id': im.id})
        return out


class GraphismeImage(db.Model):
    """Une image supplémentaire d'un projet (variantes A/B/C d'une même affiche).
    L'image principale reste portée par GraphismeWork ; celles-ci s'y ajoutent."""

    __tablename__ = 'graphisme_images'

    id = db.Column(db.Integer, primary_key=True)
    work_id = db.Column(db.Integer, db.ForeignKey('graphisme_works.id'), nullable=False, index=True)
    image_url = db.Column(db.String(600), nullable=False)
    thumb_url = db.Column(db.String(600), nullable=True)
    width = db.Column(db.Integer, nullable=True)
    height = db.Column(db.Integer, nullable=True)
    position = db.Column(db.Integer, nullable=False, default=0)
    created_at = db.Column(db.DateTime, default=datetime.utcnow, nullable=False)
