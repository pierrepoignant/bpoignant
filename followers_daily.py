"""Relevé quotidien des abonnés par réseau (TikTok, Instagram, YouTube, X) —
enregistré dans la table quotidienne pour alimenter la valeur et la courbe du
rapport hebdomadaire. Facebook vient de l'import CSV (profil non exposé par l'API).

Branché sur le CronJob k8s `bpoignant-followers` (tous les jours).

Usage : python followers_daily.py
"""
import argparse

from __init__ import create_app


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--db', default='ovh', choices=['ovh', 'local'])
    args = ap.parse_args()
    app = create_app(args.db)
    with app.app_context():
        with app.test_request_context('/', base_url='https://bernardpoignant.fr'):
            import weekly
            weekly.enregistrer_followers_jour(log_fn=print)


if __name__ == '__main__':
    main()
