from datetime import datetime

from flask_login import UserMixin
from werkzeug.security import generate_password_hash, check_password_hash

from init_db import db


class User(UserMixin, db.Model):
    __tablename__ = 'users'

    id = db.Column(db.Integer, primary_key=True)
    username = db.Column(db.String(80), unique=True, nullable=False)
    password_hash = db.Column(db.String(255), nullable=False)
    # Optional e-mail — used for comment-moderation alerts. Empty by
    # default so existing admins keep working until they set it.
    email = db.Column(db.String(255), nullable=True)
    is_admin = db.Column(db.Boolean, default=False, nullable=False)
    # Rôle limité pour un compte non-admin. None = admin ordinaire (selon
    # is_admin). 'graphiste' = accès uniquement à l'espace Graphisme (Alain).
    role = db.Column(db.String(20), nullable=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    last_login = db.Column(db.DateTime, nullable=True)

    @property
    def is_graphiste(self):
        return self.role == 'graphiste'

    @property
    def peut_graphisme(self):
        """Accès à l'espace Graphisme : les admins et les graphistes."""
        return bool(self.is_admin or self.is_graphiste)

    def set_password(self, password):
        self.password_hash = generate_password_hash(password)

    def check_password(self, password):
        return check_password_hash(self.password_hash, password)

    def update_last_login(self):
        self.last_login = datetime.utcnow()
        db.session.commit()
