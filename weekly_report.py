"""Rapport hebdomadaire de La Minute : relève tous les réseaux, prend un
instantané des chiffres cumulés, calcule les gains de la semaine (vs le lundi
précédent) et envoie à Bernard un bilan motivant — portée des vidéos, visiteurs
du site (12 semaines), abonnés par réseau (12 semaines), et des conseils.

Branché sur le CronJob k8s `bpoignant-hebdo` (lundi 7 h Europe/Paris).

Usage :
    python weekly_report.py                 # OVH (prod) : relève + instantané + e-mail
    python weekly_report.py --no-email       # relève + instantané, sans e-mail
    python weekly_report.py --no-refresh     # instantané des chiffres déjà en base, sans relevé
"""

import argparse

from __init__ import create_app


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--db', default='ovh', choices=['ovh', 'local'])
    ap.add_argument('--no-email', action='store_true')
    ap.add_argument('--no-refresh', action='store_true')
    args = ap.parse_args()

    app = create_app(args.db)
    with app.app_context():
        with app.test_request_context('/', base_url='https://bernardpoignant.fr'):
            import weekly
            weekly.run_weekly(send=not args.no_email,
                              refresh=not args.no_refresh, log_fn=print)


if __name__ == '__main__':
    main()
