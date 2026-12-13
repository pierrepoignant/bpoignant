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
    created_at = db.Column(db.DateTime, default=datetime.utcnow, nullable=False)

    @property
    def annee(self):
        return self.work_date.year if self.work_date else None
