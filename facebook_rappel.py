"""Rappel hebdomadaire (dimanche) : inviter les admins à mettre à jour le
nombre d'abonnés du profil Facebook — seul chiffre non automatique du rapport.

Branché sur le CronJob k8s `bpoignant-rappel-fb` (dimanche 18 h Europe/Paris),
la veille du bilan du lundi.

Usage : python facebook_rappel.py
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
            weekly.rappel_abonnes_facebook(log_fn=print)


if __name__ == '__main__':
    main()
