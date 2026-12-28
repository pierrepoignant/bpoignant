import os
import socket
import ssl
from datetime import datetime

# ── Resolve IPv4 first: this cluster advertises IPv6 but cannot route it ─────
# A connect to a AAAA address fails instantly here with
# [Errno 101] Network is unreachable (verified from a pod: IPv4 connects, the
# same host over IPv6 does not). Google and Meta are dual-stack, the resolver
# returns A and AAAA in a varying order, and neither requests/urllib3 nor
# httplib2 falls back to the next address — they try the first and give up.
#
# That is why the YouTube backfill failed on 5, 6 and 9 November and succeeded
# on 4, 7 and 8 with nothing in the app changing: a coin toss in the resolver.
# It is also the shape of the api.twitter.com failures in October.
#
# Patched at getaddrinfo rather than in urllib3, because both stacks are in
# use here (requests for most calls, httplib2 under googleapiclient) and only
# this covers both. IPv6 is still reachable for a host that has no A record at
# all, so this prefers IPv4 rather than forbidding IPv6.
_real_getaddrinfo = socket.getaddrinfo


def _ipv4_first(host, port, family=0, *args, **kwargs):
    if family == 0:
        try:
            v4 = _real_getaddrinfo(host, port, socket.AF_INET, *args, **kwargs)
            if v4:
                return v4
        except socket.gaierror:
            pass            # no A record — let the real lookup answer
    return _real_getaddrinfo(host, port, family, *args, **kwargs)


socket.getaddrinfo = _ipv4_first

from flask import Flask, render_template, redirect, url_for, jsonify
from flask_login import LoginManager, current_user
from werkzeug.middleware.proxy_fix import ProxyFix

from init_db import db
from init_cache import cache
from config import initialize_config


def _build_database_uri(app, db_name):
    """Build a MySQL connection URI from the `database-<db_name>` config
    section. Falls back to a local SQLite file under instance/ only if no
    DB credentials are configured at all.

    `DATABASE_URL` env var takes precedence over everything — explicit
    escape hatch for local tests that must not touch the OVH MySQL.
    """
    explicit = os.environ.get('DATABASE_URL')
    if explicit:
        return explicit, {}

    section = f'database-{db_name}'
    db_config = app.config.get(section) or {}
    host = db_config.get('host')
    if not host:
        instance_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'instance')
        os.makedirs(instance_dir, exist_ok=True)
        return f"sqlite:///{os.path.join(instance_dir, 'bpoignant.db')}", {}

    uri = (
        f"mysql+pymysql://{db_config.get('user', '')}:{db_config.get('password', '')}"
        f"@{db_config.get('host', '')}:{db_config.get('port', '3306')}/{db_config.get('name', '')}"
    )
    engine_options = {
        'pool_size': 5,
        'max_overflow': 10,
        'pool_recycle': 3600,
        'pool_pre_ping': True,
        'pool_timeout': 30,
    }
    if db_name != 'local':
        ssl_ctx = ssl.create_default_context()
        ssl_ctx.check_hostname = False
        ssl_ctx.verify_mode = ssl.CERT_NONE
        engine_options['connect_args'] = {'ssl': ssl_ctx}
    return uri, engine_options


def create_app(db_name='ovh'):
    from dotenv import load_dotenv
    load_dotenv()

    app = Flask(__name__, instance_relative_config=True)
    app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1, x_prefix=1)
    app.config.from_mapping(
        SECRET_KEY=os.environ.get('SECRET_KEY', 'dev-change-me-in-production'),
        PREFERRED_URL_SCHEME='https',
        SITE_NAME=os.environ.get('SITE_NAME', 'Bernard Poignant'),
        SITE_TAGLINE=os.environ.get('SITE_TAGLINE', 'Articles & réflexions'),
        # Google Search Console verification token — set via env to enable
        # the <meta name="google-site-verification"> tag in base.html.
        GOOGLE_SITE_VERIFICATION=os.environ.get('GOOGLE_SITE_VERIFICATION', ''),
    )

    app.config['CACHE_TYPE'] = os.environ.get('CACHE_TYPE', 'SimpleCache')
    cache.init_app(app)

    initialize_config(app)

    uri, engine_options = _build_database_uri(app, db_name)
    app.config['SQLALCHEMY_DATABASE_URI'] = uri
    app.config['SQLALCHEMY_TRACK_MODIFICATIONS'] = False
    if engine_options:
        app.config['SQLALCHEMY_ENGINE_OPTIONS'] = engine_options

    try:
        os.makedirs(app.instance_path)
    except OSError:
        pass

    db.init_app(app)

    login_manager = LoginManager()
    login_manager.init_app(app)
    login_manager.login_view = 'auth.login'

    from auth.models import User  # noqa: F401
    from auth import auth_bp
    app.register_blueprint(auth_bp)

    from articles.models import Article, Author  # noqa: F401
    from articles import (
        articles_bp, admin_articles_bp, admin_authors_bp, admin_themes_bp,
    )
    app.register_blueprint(articles_bp)
    app.register_blueprint(admin_articles_bp)
    app.register_blueprint(admin_themes_bp)
    app.register_blueprint(admin_authors_bp)

    from newsletter.models import Subscriber  # noqa: F401
    from newsletter import (newsletter_bp, lettre_bp, minute_bp, admin_subscribers_bp,
                            admin_sends_bp)
    app.register_blueprint(newsletter_bp)
    app.register_blueprint(lettre_bp)
    app.register_blueprint(minute_bp)
    app.register_blueprint(admin_subscribers_bp)
    app.register_blueprint(admin_sends_bp)

    from engagement.models import Comment, Reaction  # noqa: F401
    from engagement import engagement_bp, admin_comments_bp
    app.register_blueprint(engagement_bp)
    app.register_blueprint(admin_comments_bp)

    from pages.models import Page  # noqa: F401
    from pages import pages_bp, admin_pages_bp
    app.register_blueprint(pages_bp)
    app.register_blueprint(admin_pages_bp)

    from analytics.models import PageView, SearchQuery  # noqa: F401
    from analytics import analytics_bp, register_tracking
    app.register_blueprint(analytics_bp)
    register_tracking(app)

    from seo.models import SearchRun, GoogleUrl  # noqa: F401
    from seo import seo_bp
    app.register_blueprint(seo_bp)

    from settings.models import Config  # noqa: F401
    from settings import admin_settings_bp
    app.register_blueprint(admin_settings_bp)

    from tweets.models import TweetReply  # noqa: F401
    from tweets import admin_tweets_bp
    app.register_blueprint(admin_tweets_bp)

    from tiktok.models import TikTokPost  # noqa: F401
    from tiktok import admin_tiktok_bp, public_tiktok_bp
    app.register_blueprint(admin_tiktok_bp)
    app.register_blueprint(public_tiktok_bp)
    from linkedin import admin_linkedin_bp
    app.register_blueprint(admin_linkedin_bp)

    from livre import admin_livre_bp
    app.register_blueprint(admin_livre_bp)

    from social.models import SocialComment  # noqa: F401
    from social import admin_social_bp
    app.register_blueprint(admin_social_bp)

    from podcast import admin_podcast_bp, public_podcast_bp
    app.register_blueprint(admin_podcast_bp)
    app.register_blueprint(public_podcast_bp)

    from news import admin_news_bp
    app.register_blueprint(admin_news_bp)

    from weekly.models import StatSnapshot, FollowerDay  # noqa: F401
    from weekly import admin_weekly_bp
    app.register_blueprint(admin_weekly_bp)

    from graphisme.models import GraphismeWork, GraphismeImage  # noqa: F401
    from graphisme import graphisme_bp, admin_graphisme_bp
    app.register_blueprint(graphisme_bp)
    app.register_blueprint(admin_graphisme_bp)

    # Veilleur d'enchaînement après montage : uniquement là où les fichiers
    # sont, c'est-à-dire sur la machine de développement.
    try:
        from tiktok.auto import demarrer as _demarrer_auto
        _demarrer_auto(app)
    except Exception:
        app.logger.exception("veilleur de publication automatique non démarré")

    # HyperFrame pushes the clips it edits here, to be published on the networks (see hyperframe/).
    from hyperframe import admin_hyperframe_bp, api_hyperframe_bp
    app.register_blueprint(api_hyperframe_bp)
    app.register_blueprint(admin_hyperframe_bp)

    # Video tooling: development machine only. Its dependencies weigh close to
    # a gigabyte, so the blueprint is not registered unless VIDEO_TOOLS is set
    # — production never sets it, and the import itself is skipped there.
    import video
    if video.is_enabled():
        from video.routes import admin_video_bp
        app.register_blueprint(admin_video_bp)
        app.config['VIDEO_TOOLS'] = True

    with app.app_context():
        db.create_all()
        _migrate_schema()
        _seed_admin_user()
        _seed_default_author()
        _seed_default_pages()

    @app.context_processor
    def inject_globals():
        return {
            'site_name': app.config['SITE_NAME'],
            'site_tagline': app.config['SITE_TAGLINE'],
            'google_site_verification': app.config.get('GOOGLE_SITE_VERIFICATION') or '',
            'now': datetime.utcnow(),
            # Surfaced in the admin banner. One cheap config lookup, and only
            # for signed-in admins — visitors never trigger it.
            'gdrive_error': _gdrive_error_for_banner(),
            'youtube_error': _youtube_error_for_banner(),
            'video_tools': app.config.get('VIDEO_TOOLS', False),
        }

    @app.route('/')
    def index():
        return redirect(url_for('articles.public_list'))

    @app.route('/robots.txt')
    def robots_txt():
        from flask import Response
        body = (
            "User-agent: *\n"
            "Allow: /\n"
            "Disallow: /admin/\n"
            "Disallow: /newsletter/\n"
            f"Sitemap: {url_for('sitemap_xml', _external=True)}\n"
        )
        return Response(body, mimetype='text/plain')

    @app.route('/feed.xml')
    def feed_xml():
        """RSS 2.0 feed of published articles.

        base.html has always advertised a feed via <link rel="alternate">, but
        pointed it at /articles/ — an HTML page, which no reader can parse.
        This is the document that link should have resolved to.
        """
        from flask import Response
        from email.utils import format_datetime
        from xml.sax.saxutils import escape
        from articles.models import Article

        articles = (
            Article.query.filter_by(published=True)
            .order_by(Article.created_at.desc())
            .limit(30)
            .all()
        )
        site = url_for('articles.public_list', _external=True)
        built = format_datetime(datetime.utcnow())

        lines = [
            '<?xml version="1.0" encoding="UTF-8"?>',
            '<rss version="2.0" xmlns:atom="http://www.w3.org/2005/Atom">',
            '  <channel>',
            f'    <title>{escape(app.config["SITE_NAME"])}</title>',
            f'    <link>{site}</link>',
            f'    <description>{escape(app.config["SITE_TAGLINE"])}</description>',
            '    <language>fr</language>',
            f'    <lastBuildDate>{built}</lastBuildDate>',
            f'    <atom:link href="{url_for("feed_xml", _external=True)}" rel="self" type="application/rss+xml"/>',
        ]
        for a in articles:
            link = url_for('articles.public_show', slug=a.slug, _external=True)
            lines += [
                '    <item>',
                f'      <title>{escape(a.title)}</title>',
                f'      <link>{link}</link>',
                # Permalink doubles as the id: stable, and unique per article.
                f'      <guid isPermaLink="true">{link}</guid>',
                f'      <pubDate>{format_datetime(a.created_at)}</pubDate>',
                f'      <description>{escape(a.summary or "")}</description>',
            ]
            for theme in a.themes:
                lines.append(f'      <category>{escape(theme.name)}</category>')
            lines.append('    </item>')
        lines += ['  </channel>', '</rss>']
        return Response('\n'.join(lines), mimetype='application/rss+xml')

    @app.route('/sitemap.xml')
    def sitemap_xml():
        from flask import Response
        from articles.models import Article
        from pages.models import Page
        articles = (
            Article.query.filter_by(published=True)
            .order_by(Article.created_at.desc())
            .all()
        )
        urls = [{
            'loc': url_for('articles.public_list', _external=True),
            'lastmod': max((a.updated_at for a in articles), default=datetime.utcnow()).date().isoformat(),
            'changefreq': 'weekly',
            'priority': '1.0',
        }]
        for a in articles:
            urls.append({
                'loc': url_for('articles.public_show', slug=a.slug, _external=True),
                'lastmod': a.updated_at.date().isoformat(),
                'changefreq': 'monthly',
                'priority': '0.8',
            })
        urls.append({
            'loc': url_for('lettre.landing', _external=True),
            'lastmod': datetime.utcnow().date().isoformat(),
            'changefreq': 'monthly',
            'priority': '0.7',
        })
        for p in Page.query.filter_by(published=True).all():
            urls.append({
                'loc': url_for('pages.show', slug=p.slug, _external=True),
                'lastmod': p.updated_at.date().isoformat(),
                'changefreq': 'yearly',
                'priority': '0.4',
            })

        xml_lines = ['<?xml version="1.0" encoding="UTF-8"?>',
                     '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">']
        for u in urls:
            xml_lines.append('  <url>')
            xml_lines.append(f'    <loc>{u["loc"]}</loc>')
            xml_lines.append(f'    <lastmod>{u["lastmod"]}</lastmod>')
            xml_lines.append(f'    <changefreq>{u["changefreq"]}</changefreq>')
            xml_lines.append(f'    <priority>{u["priority"]}</priority>')
            xml_lines.append('  </url>')
        xml_lines.append('</urlset>')
        return Response('\n'.join(xml_lines), mimetype='application/xml')

    @app.route('/healthz')
    def health_check():
        try:
            from sqlalchemy import text
            db.session.execute(text('SELECT 1'))
            return jsonify({'status': 'healthy', 'timestamp': datetime.utcnow().isoformat()}), 200
        except Exception as e:
            return jsonify({'status': 'unhealthy', 'error': str(e)}), 503

    @login_manager.user_loader
    def load_user(user_id):
        from auth.models import User
        return db.session.get(User, int(user_id))

    @app.teardown_appcontext
    def shutdown_session(exception=None):
        try:
            db.session.remove()
        except Exception:
            pass

    @app.errorhandler(404)
    def not_found(e):
        return render_template('404.html'), 404

    return app


def _gdrive_error_for_banner():
    """Stored Drive connection error, or None. Swallows failures: a broken
    banner must never take a page down with it."""
    try:
        if not getattr(current_user, 'is_authenticated', False):
            return None
        if not getattr(current_user, 'is_admin', False):
            return None
        import gdrive
        return gdrive.connection_error()
    except Exception:
        return None


def _youtube_error_for_banner():
    """Stored YouTube auth error, or None — for the admin banner. Admins only,
    and swallows failures so the banner can never take a page down."""
    try:
        if not getattr(current_user, 'is_authenticated', False):
            return None
        if not getattr(current_user, 'is_admin', False):
            return None
        import youtube
        return youtube.auth_error() or None
    except Exception:
        return None


def _migrate_schema():
    """Lightweight forward-only migrations. SQLAlchemy's create_all only
    creates missing tables — it never ALTERs existing ones, so we run
    a few targeted ALTERs here for columns added after launch."""
    from sqlalchemy import inspect, text
    from sqlalchemy.exc import OperationalError

    inspector = inspect(db.engine)
    if 'users' in inspector.get_table_names():
        cols = {c['name'] for c in inspector.get_columns('users')}
        if 'email' not in cols:
            db.session.execute(text("ALTER TABLE users ADD COLUMN email VARCHAR(255) NULL"))
            db.session.commit()
        if 'role' not in cols:
            db.session.execute(text("ALTER TABLE users ADD COLUMN role VARCHAR(20) NULL"))
            db.session.commit()

    if 'graphisme_works' in inspector.get_table_names():
        cols = {c['name'] for c in inspector.get_columns('graphisme_works')}
        if 'position' not in cols:
            db.session.execute(text("ALTER TABLE graphisme_works ADD COLUMN position INT NOT NULL DEFAULT 0"))
            db.session.commit()

    if 'newsletter_campaigns' in inspector.get_table_names():
        cols = {c['name'] for c in inspector.get_columns('newsletter_campaigns')}
        if 'intro' not in cols:
            db.session.execute(text("ALTER TABLE newsletter_campaigns ADD COLUMN intro TEXT NULL"))
            # Backfill from the article's stored note. Accurate today because
            # every article carrying a note has been sent exactly once; where
            # that isn't true the note simply stays NULL rather than being
            # attributed to a send it may not have accompanied.
            db.session.execute(text(
                "UPDATE newsletter_campaigns c "
                "JOIN articles a ON a.id = c.article_id "
                "SET c.intro = a.newsletter_intro "
                "WHERE a.newsletter_intro IS NOT NULL "
                "  AND (SELECT COUNT(*) FROM (SELECT * FROM newsletter_campaigns) x "
                "       WHERE x.article_id = c.article_id) = 1"
            ))
            db.session.commit()
        if 'skipped_count' not in cols:
            db.session.execute(text(
                "ALTER TABLE newsletter_campaigns "
                "ADD COLUMN skipped_count INTEGER NOT NULL DEFAULT 0"
            ))
            db.session.commit()

    if 'book_docs' in inspector.get_table_names():
        cols = {c['name'] for c in inspector.get_columns('book_docs')}
        ajouts = {'title': 'VARCHAR(300) NULL', 'written_at': 'DATE NULL', 'intro': 'TEXT NULL',
                  'intro_at': 'DATETIME NULL', 'source_html': 'MEDIUMTEXT NULL',
                  'in_book': 'BOOLEAN NOT NULL DEFAULT 1', 'book_position': 'INTEGER NULL',
                  'no_intro': 'BOOLEAN NOT NULL DEFAULT 0',
                  'corrige_at': 'DATETIME NULL', 'titre_avant_correction': 'VARCHAR(300) NULL',
                  'content_avant_correction': 'MEDIUMTEXT NULL'}
        for col, typ in ajouts.items():
            if col not in cols:
                db.session.execute(text(f"ALTER TABLE book_docs ADD COLUMN {col} {typ}"))
        db.session.commit()

    # Commentaires et réactions sur les vidéos de La Minute : colonnes video_id,
    # et les FK d'article deviennent facultatives (un commentaire porte sur l'un
    # ou l'autre).
    for table in ('comments', 'reactions'):
        if table in inspector.get_table_names():
            cols = {c['name'] for c in inspector.get_columns(table)}
            if 'video_id' not in cols:
                db.session.execute(text(f"ALTER TABLE {table} ADD COLUMN video_id INTEGER NULL"))
                db.session.execute(text(f"ALTER TABLE {table} MODIFY article_id INTEGER NULL"))
                db.session.commit()
                try:
                    db.session.execute(text(f"CREATE INDEX ix_{table}_video_id ON {table} (video_id)"))
                    db.session.commit()
                except OperationalError:
                    db.session.rollback()
            if table == 'reactions':
                try:
                    db.session.execute(text(
                        "ALTER TABLE reactions ADD CONSTRAINT uq_reaction_visitor_video "
                        "UNIQUE (video_id, emoji, visitor_hash)"))
                    db.session.commit()
                except OperationalError:
                    db.session.rollback()

    if 'tiktok_posts' in inspector.get_table_names():
        cols = {c['name'] for c in inspector.get_columns('tiktok_posts')}
        if 'youtube_video_id' not in cols:
            db.session.execute(text("ALTER TABLE tiktok_posts ADD COLUMN youtube_video_id VARCHAR(40) NULL"))
            db.session.execute(text("ALTER TABLE tiktok_posts ADD COLUMN youtube_posted_at DATETIME NULL"))
            db.session.commit()
        if 'youtube_views' not in cols:
            for c in ('youtube_views INTEGER NULL', 'youtube_likes INTEGER NULL',
                      'youtube_comments INTEGER NULL', 'youtube_metrics_at DATETIME NULL'):
                db.session.execute(text(f"ALTER TABLE tiktok_posts ADD COLUMN {c}"))
            db.session.commit()
        if 'fb_post_id' not in cols:
            for c in ('fb_post_id VARCHAR(60) NULL', 'fb_posted_at DATETIME NULL',
                      'fb_views INTEGER NULL', 'instagram_media_id VARCHAR(60) NULL',
                      'instagram_posted_at DATETIME NULL', 'instagram_views INTEGER NULL',
                      'instagram_likes INTEGER NULL', 'instagram_comments INTEGER NULL',
                      'meta_metrics_at DATETIME NULL'):
                db.session.execute(text(f"ALTER TABLE tiktok_posts ADD COLUMN {c}"))
            db.session.commit()
        if 'fb_profile_post_url' not in cols:
            for c in ('fb_profile_post_url VARCHAR(500) NULL', 'fb_profile_posted_at DATETIME NULL',
                      'fb_profile_likes INTEGER NULL', 'fb_profile_comments INTEGER NULL',
                      'fb_profile_shares INTEGER NULL', 'fb_profile_metrics_at DATETIME NULL',
                      'fb_profile_views INTEGER NULL'):
                db.session.execute(text(f"ALTER TABLE tiktok_posts ADD COLUMN {c}"))
            db.session.commit()
        if 'fb_profile_views' not in cols:
            db.session.execute(text("ALTER TABLE tiktok_posts ADD COLUMN fb_profile_views INTEGER NULL"))
            db.session.commit()
        if 'hidden' not in cols:
            db.session.execute(text("ALTER TABLE tiktok_posts ADD COLUMN hidden BOOLEAN NOT NULL DEFAULT 0"))
            db.session.commit()

    if 'articles' in inspector.get_table_names():
        cols = {c['name'] for c in inspector.get_columns('articles')}
        if 'corrige_at' not in cols:
            db.session.execute(text("ALTER TABLE articles ADD COLUMN content_avant_correction TEXT NULL"))
            db.session.execute(text("ALTER TABLE articles ADD COLUMN titre_avant_correction VARCHAR(300) NULL"))
            db.session.execute(text("ALTER TABLE articles ADD COLUMN corrige_at DATETIME NULL"))
            db.session.commit()
        if 'fb_page_post_id' not in cols:
            db.session.execute(text("ALTER TABLE articles ADD COLUMN fb_page_post_id VARCHAR(60) NULL"))
            db.session.execute(text("ALTER TABLE articles ADD COLUMN fb_page_posted_at DATETIME NULL"))
            db.session.commit()
        if 'fb_profile_post_url' not in cols:
            for c in ('fb_profile_post_url VARCHAR(500) NULL', 'fb_profile_posted_at DATETIME NULL',
                      'fb_profile_likes INTEGER NULL', 'fb_profile_comments INTEGER NULL',
                      'fb_profile_shares INTEGER NULL', 'fb_profile_metrics_at DATETIME NULL',
                      'fb_profile_views INTEGER NULL'):
                db.session.execute(text(f"ALTER TABLE articles ADD COLUMN {c}"))
            db.session.commit()
        if 'fb_profile_views' not in cols:
            db.session.execute(text("ALTER TABLE articles ADD COLUMN fb_profile_views INTEGER NULL"))
            db.session.commit()
        if 'threads_post_id' not in cols:
            db.session.execute(text("ALTER TABLE articles ADD COLUMN threads_post_id VARCHAR(60) NULL"))
            db.session.execute(text("ALTER TABLE articles ADD COLUMN threads_posted_at DATETIME NULL"))
            db.session.commit()
        if 'audio_url' not in cols:
            for c in ('audio_url VARCHAR(500) NULL', 'audio_bytes INTEGER NULL',
                      'audio_duration INTEGER NULL', 'audio_generated_at DATETIME NULL'):
                db.session.execute(text(f"ALTER TABLE articles ADD COLUMN {c}"))
            db.session.commit()
        if 'threads_views' not in cols:
            for c in ('threads_views INTEGER NULL', 'threads_likes INTEGER NULL',
                      'threads_replies INTEGER NULL', 'threads_reposts INTEGER NULL',
                      'threads_metrics_at DATETIME NULL', 'fb_page_likes INTEGER NULL',
                      'fb_page_comments INTEGER NULL', 'fb_page_shares INTEGER NULL',
                      'fb_page_metrics_at DATETIME NULL'):
                db.session.execute(text(f"ALTER TABLE articles ADD COLUMN {c}"))
            db.session.commit()

    if 'subscribers' in inspector.get_table_names():
        cols = {c['name'] for c in inspector.get_columns('subscribers')}
        if 'confirmed_at' not in cols:
            db.session.execute(text("ALTER TABLE subscribers ADD COLUMN confirmed_at DATETIME NULL"))
            # Everyone who existed before double opt-in stays mailable: treat
            # them as already confirmed (as of when they subscribed).
            db.session.execute(text("UPDATE subscribers SET confirmed_at = subscribed_at WHERE confirmed_at IS NULL"))
            db.session.commit()
        if 'wants_lettre' not in cols:
            # Tous les abonnés actuels reçoivent les deux : ils se sont inscrits
            # à la lettre, La Minute leur est ajoutée, et chacun peut se retirer
            # de l'une des deux séparément.
            for col in ('wants_lettre', 'wants_minute'):
                db.session.execute(text(
                    f"ALTER TABLE subscribers ADD COLUMN {col} BOOLEAN NOT NULL DEFAULT 1"))
            for col in ('lettre_unsub_at', 'minute_unsub_at'):
                db.session.execute(text(
                    f"ALTER TABLE subscribers ADD COLUMN {col} DATETIME NULL"))
            db.session.commit()

        if 'bounced_at' not in cols:
            db.session.execute(text("ALTER TABLE subscribers ADD COLUMN bounced_at DATETIME NULL"))
            db.session.commit()
        if 'bounce_reason' not in cols:
            db.session.execute(text("ALTER TABLE subscribers ADD COLUMN bounce_reason VARCHAR(255) NULL"))
            db.session.commit()
        if 'source' not in cols:
            try:
                db.session.execute(text(
                    "ALTER TABLE subscribers ADD COLUMN source VARCHAR(12) NULL"))
                db.session.execute(text(
                    "CREATE INDEX ix_subscribers_source ON subscribers (source)"))
                db.session.commit()
            except OperationalError as exc:
                db.session.rollback()
                if 'Duplicate' not in str(exc):
                    raise

        if 'spam_score' not in cols:
            db.session.execute(text("ALTER TABLE subscribers ADD COLUMN spam_score INTEGER NULL"))
            db.session.commit()

    for table in ('articles', 'tiktok_posts'):
        if table in inspector.get_table_names():
            cols = {c['name'] for c in inspector.get_columns(table)}
            if 'linkedin_impressions' not in cols:
                try:
                    for col, typ in (('linkedin_impressions', 'INTEGER'),
                                     ('linkedin_interactions', 'INTEGER'),
                                     ('linkedin_metrics_at', 'DATETIME')):
                        db.session.execute(text(
                            f"ALTER TABLE {table} ADD COLUMN {col} {typ} NULL"))
                    db.session.commit()
                except OperationalError as exc:
                    db.session.rollback()
                    if 'Duplicate column' not in str(exc):
                        raise

    for table in ('articles', 'tiktok_posts'):
        if table in inspector.get_table_names():
            cols = {c['name'] for c in inspector.get_columns(table)}
            if 'linkedin_post_id' not in cols:
                try:
                    db.session.execute(text(
                        f"ALTER TABLE {table} ADD COLUMN linkedin_post_id VARCHAR(120) NULL"))
                    db.session.execute(text(
                        f"ALTER TABLE {table} ADD COLUMN linkedin_posted_at DATETIME NULL"))
                    db.session.commit()
                except OperationalError as exc:
                    db.session.rollback()
                    if 'Duplicate column' not in str(exc):
                        raise

    if 'newsletter_email_events' in inspector.get_table_names():
        cols = {c['name'] for c in inspector.get_columns('newsletter_email_events')}
        if 'automated' not in cols:
            try:
                db.session.execute(text(
                    "ALTER TABLE newsletter_email_events "
                    "ADD COLUMN automated BOOLEAN NOT NULL DEFAULT 0"))
                db.session.execute(text(
                    "ALTER TABLE newsletter_email_events "
                    "ADD COLUMN user_agent VARCHAR(300) NULL"))
                db.session.execute(text(
                    "CREATE INDEX ix_newsletter_email_events_automated "
                    "ON newsletter_email_events (automated)"))
                db.session.commit()
            except OperationalError as exc:
                db.session.rollback()
                if 'Duplicate' not in str(exc):
                    raise

        if 'category' not in cols:
            try:
                db.session.execute(text(
                    "ALTER TABLE newsletter_email_events ADD COLUMN category VARCHAR(60) NULL"))
                db.session.execute(text(
                    "CREATE INDEX ix_newsletter_email_events_category "
                    "ON newsletter_email_events (category)"))
                # Les lignes déjà là : la catégorie se déduit de l'article
                # quand il est connu, et reste vide sinon — l'information
                # n'existe nulle part pour les anciennes.
                db.session.execute(text(
                    "UPDATE newsletter_email_events "
                    "SET category = CONCAT('article-', article_id) "
                    "WHERE article_id IS NOT NULL"))
                db.session.commit()
            except OperationalError as exc:
                db.session.rollback()
                if 'Duplicate' not in str(exc):
                    raise

    if 'gmail_contacts' in inspector.get_table_names():
        cols = {c['name'] for c in inspector.get_columns('gmail_contacts')}
        if 'created_subscriber' not in cols:
            # Tolérer la colonne déjà présente : l'inspecteur est lu une fois
            # au début, et deux processus qui démarrent ensemble — le serveur
            # qui redémarre et un script lancé à la main — voient tous deux la
            # colonne manquante, puis le second échoue sur l'ALTER.
            try:
                db.session.execute(text(
                    "ALTER TABLE gmail_contacts ADD COLUMN created_subscriber "
                    "BOOLEAN NOT NULL DEFAULT 0"))
                db.session.commit()
            except OperationalError as exc:
                db.session.rollback()
                if 'Duplicate column' not in str(exc):
                    raise

    if 'themes' in inspector.get_table_names():
        cols = {c['name'] for c in inspector.get_columns('themes')}
        if 'description' not in cols:
            db.session.execute(text("ALTER TABLE themes ADD COLUMN description TEXT NULL"))
            db.session.execute(text("ALTER TABLE themes ADD COLUMN description_at DATETIME NULL"))
            db.session.commit()

    if 'tiktok_posts' in inspector.get_table_names():
        cols = {c['name'] for c in inspector.get_columns('tiktok_posts')}
        # video_url started out NOT NULL, when a post was created by uploading a
        # file. Posts now arrive from the scrape and the render is attached
        # later, so the column has to accept NULL.
        if 'tiktok_id' not in cols:
            db.session.execute(text("ALTER TABLE tiktok_posts MODIFY video_url VARCHAR(500) NULL"))
            db.session.execute(text("ALTER TABLE tiktok_posts ADD COLUMN tiktok_id VARCHAR(64) NULL"))
            db.session.execute(text("CREATE UNIQUE INDEX ix_tiktok_posts_tiktok_id ON tiktok_posts (tiktok_id)"))
            for col, typ in (('x_post_id', 'VARCHAR(40)'), ('x_posted_at', 'DATETIME'),
                             ('views', 'INTEGER'), ('likes', 'INTEGER'),
                             ('comments_count', 'INTEGER'), ('shares', 'INTEGER'),
                             ('scraped_at', 'DATETIME')):
                db.session.execute(text(f"ALTER TABLE tiktok_posts ADD COLUMN {col} {typ} NULL"))
            db.session.commit()

        if 'x_post_id' not in cols:
            db.session.execute(text("ALTER TABLE tiktok_posts ADD COLUMN x_post_id VARCHAR(40) NULL"))
            db.session.execute(text("ALTER TABLE tiktok_posts ADD COLUMN x_posted_at DATETIME NULL"))
            db.session.commit()

        if 'banner_title' not in cols:
            db.session.execute(text(
                "ALTER TABLE tiktok_posts ADD COLUMN banner_title VARCHAR(120) NULL"))
            db.session.execute(text(
                "ALTER TABLE tiktok_posts ADD COLUMN x_text TEXT NULL"))
            db.session.commit()

        if 'poster_url' not in cols:
            db.session.execute(text(
                "ALTER TABLE tiktok_posts ADD COLUMN poster_url VARCHAR(500) NULL"))
            db.session.commit()

        if 'boosted' not in cols:
            db.session.execute(text(
                "ALTER TABLE tiktok_posts ADD COLUMN boosted BOOLEAN NOT NULL DEFAULT 0"))
            db.session.commit()

        # Métriques X du post vidéo, ajoutées après coup : sans elles, la page
        # Twitter n'avait rien à afficher pour les clips qu'on y publie.
        if 'x_like_count' not in cols:
            for col in ('x_like_count', 'x_view_count', 'x_reply_count',
                        'x_retweet_count'):
                db.session.execute(text(
                    f"ALTER TABLE tiktok_posts ADD COLUMN {col} INTEGER NULL"))
            db.session.execute(text(
                "ALTER TABLE tiktok_posts ADD COLUMN x_metrics_at DATETIME NULL"))
            db.session.commit()

    if 'articles' in inspector.get_table_names():
        cols = {c['name'] for c in inspector.get_columns('articles')}
        if 'newsletter_intro' not in cols:
            db.session.execute(text("ALTER TABLE articles ADD COLUMN newsletter_intro TEXT NULL"))
            db.session.commit()
        if 'x_posted_at' not in cols:
            db.session.execute(text("ALTER TABLE articles ADD COLUMN x_posted_at DATETIME NULL"))
            db.session.commit()
        if 'social_summary' not in cols:
            db.session.execute(text("ALTER TABLE articles ADD COLUMN social_summary TEXT NULL"))
            db.session.commit()
        if 'x_post_id' not in cols:
            db.session.execute(text("ALTER TABLE articles ADD COLUMN x_post_id VARCHAR(40) NULL"))
            db.session.commit()
        # Engagement counters synced from the X API by the daily poll.
        for col in ('x_like_count', 'x_view_count', 'x_reply_count', 'x_retweet_count'):
            if col not in cols:
                db.session.execute(text(f"ALTER TABLE articles ADD COLUMN {col} INTEGER NULL"))
                db.session.commit()
        if 'x_metrics_at' not in cols:
            db.session.execute(text("ALTER TABLE articles ADD COLUMN x_metrics_at DATETIME NULL"))
            db.session.commit()
        if 'image_url' not in cols:
            db.session.execute(text("ALTER TABLE articles ADD COLUMN image_url VARCHAR(500) NULL"))
            db.session.commit()


def _seed_admin_user():
    """Create the bootstrap admin user if no users exist yet."""
    from auth.models import User

    if User.query.count() > 0:
        return

    username = os.environ.get('ADMIN_USERNAME', 'admin')
    password = os.environ.get('ADMIN_PASSWORD', '38HytheRoad$')

    admin = User(username=username, is_admin=True)
    admin.set_password(password)
    db.session.add(admin)
    db.session.commit()


def _seed_default_author():
    """Create a default 'Bernard Poignant' author so the article form has a
    sensible option out of the box."""
    from articles.models import Author

    if Author.query.count() > 0:
        return
    db.session.add(Author(name='Bernard Poignant'))
    db.session.commit()


def _seed_default_pages():
    """Seed the three baseline editable pages on first boot: biographie,
    mentions-legales, confidentialite. Each is inserted only if its slug is
    missing — never overwritten — so the admin's edits are preserved.
    """
    from pages.models import Page
    from pages.seed_content import DEFAULT_PAGES

    for spec in DEFAULT_PAGES:
        if Page.query.filter_by(slug=spec['slug']).first():
            continue
        db.session.add(Page(
            slug=spec['slug'],
            title=spec['title'],
            meta_description=spec.get('meta_description'),
            content_html=spec['content_html'],
            published=True,
        ))
    db.session.commit()
