from datetime import datetime

from init_db import db


class StatSnapshot(db.Model):
    """Un instantané hebdomadaire d'un chiffre cumulé.

    Les plateformes (TikTok, YouTube, Instagram, Facebook…) ne donnent que des
    vues cumulées « à vie », jamais par semaine. Pour savoir ce qu'une vidéo a
    pris la semaine passée, on photographie chaque lundi la valeur cumulée et
    on fait la différence avec le lundi précédent.

    Un lot = toutes les lignes partageant le même `taken_at` (passé explicitement
    au moment du relevé, donc identique à la microseconde près sur tout le lot).

    scope :
      - 'video'    : portée cumulée d'une vidéo (ref = id du post)
      - 'platform' : total des vues d'un réseau (ref = 'tiktok', 'youtube'…)
      - 'follower' : abonnés d'un réseau (ref = 'tiktok', 'youtube'…)
    """

    __tablename__ = 'stat_snapshots'

    id = db.Column(db.Integer, primary_key=True)
    taken_at = db.Column(db.DateTime, nullable=False, index=True)
    scope = db.Column(db.String(20), nullable=False, index=True)
    ref = db.Column(db.String(64), nullable=False, index=True)
    label = db.Column(db.String(300), nullable=True)
    value = db.Column(db.BigInteger, nullable=False, default=0)


class FollowerDay(db.Model):
    """Abonnés d'un réseau, jour par jour.

    X / TikTok / YouTube / Instagram sont relevés automatiquement chaque jour ;
    Facebook (profil, non exposé par l'API) vient d'un export CSV importé.
    Alimente la valeur courante et la courbe du rapport hebdomadaire."""

    __tablename__ = 'follower_days'

    day = db.Column(db.Date, primary_key=True)
    network = db.Column(db.String(20), primary_key=True)
    total = db.Column(db.Integer, nullable=False)
