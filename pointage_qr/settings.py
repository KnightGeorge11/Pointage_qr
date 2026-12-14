# settings.py — version corrigée

import os
import sys
from pathlib import Path
from decouple import config, Csv

BASE_DIR = Path(__file__).resolve().parent.parent

SECRET_KEY = config('SECRET_KEY')
# Sécurité : une installation sans variable DEBUG doit démarrer en mode sûr.
# Le développement local peut toujours activer DEBUG=True dans .env.
DEBUG = config('DEBUG', default=False, cast=bool)

# ADMIN_SECRET_CODE était obligatoire mais lu nulle part : retiré. Une
# variable encore présente dans un ancien .env est simplement ignorée.

# ── Hosts / réseau ───────────────────────────────────────────────────────────
ALLOWED_HOSTS = config(
    'DJANGO_ALLOWED_HOSTS',
    default='localhost,127.0.0.1,pointageqr.local,testserver',
    cast=Csv(),
)

INSTALLED_APPS = [
    'jazzmin',
    'django.contrib.admin',
    'django.contrib.auth',
    'django.contrib.contenttypes',
    'django.contrib.sessions',
    'django.contrib.messages',
    'django.contrib.staticfiles',
    'rest_framework',
    'rest_framework.authtoken',
    'pointage',
    'corsheaders',
]

MIDDLEWARE = [
    'corsheaders.middleware.CorsMiddleware',
    'django.middleware.security.SecurityMiddleware',
    'django.contrib.sessions.middleware.SessionMiddleware',
    'django.middleware.common.CommonMiddleware',
    'django.middleware.csrf.CsrfViewMiddleware',
    'django.contrib.auth.middleware.AuthenticationMiddleware',
    'django.contrib.messages.middleware.MessageMiddleware',
    'django.middleware.clickjacking.XFrameOptionsMiddleware',
]

# La session web est conservée uniquement pendant la durée de vie de la
# fenêtre du navigateur. À la fermeture du navigateur, le cookie de session
# est supprimé et le compte devra se reconnecter à la prochaine ouverture.
SESSION_EXPIRE_AT_BROWSER_CLOSE = True

CORS_ALLOWED_ORIGINS = config(
    'CORS_EXTRA_ORIGINS',
    default='http://localhost:8000,http://127.0.0.1:8000,http://pointageqr.local:8000',
    cast=Csv(),
)
CORS_ALLOW_ALL_ORIGINS = DEBUG

# Sécurité HTTP en production : activée uniquement quand DEBUG=False.
#
# HTTPS est la cible (voir NETWORK_SETUP.md). Pour un déploiement encore en
# HTTP sur le réseau local, il faut le déclarer explicitement dans .env :
#     SECURE_SSL_REDIRECT=False
#     SECURE_COOKIES=False
# plutôt que de repasser DEBUG=True (qui ouvre aussi CORS à toutes les
# origines et affiche les erreurs détaillées).
if not DEBUG:
    SECURE_SSL_REDIRECT = config('SECURE_SSL_REDIRECT', default=True, cast=bool)
    _secure_cookies = config('SECURE_COOKIES', default=True, cast=bool)
    SESSION_COOKIE_SECURE = _secure_cookies
    CSRF_COOKIE_SECURE = _secure_cookies
    SECURE_BROWSER_XSS_FILTER = True
    SECURE_CONTENT_TYPE_NOSNIFF = True
    SECURE_REFERRER_POLICY = 'same-origin'
    # HSTS seulement si le site est réellement servi en HTTPS : sinon le
    # navigateur refuserait ensuite tout accès HTTP pendant un an.
    if SECURE_SSL_REDIRECT:
        SECURE_HSTS_SECONDS = config('SECURE_HSTS_SECONDS', default=31536000, cast=int)
        SECURE_HSTS_INCLUDE_SUBDOMAINS = True
        SECURE_HSTS_PRELOAD = True

CORS_ALLOW_HEADERS = [
    'accept', 'accept-encoding', 'authorization', 'content-type',
    'dnt', 'origin', 'user-agent', 'x-csrftoken', 'x-requested-with',
]

CSRF_TRUSTED_ORIGINS = config(
    'CSRF_TRUSTED_ORIGINS',
    default=','.join(CORS_ALLOWED_ORIGINS),
    cast=Csv(),
)

ROOT_URLCONF = 'pointage_qr.urls'

# ============================================================
# TEMPLATES - AJOUT DU CONTEXT PROCESSOR
# ============================================================
TEMPLATES = [
    {
        'BACKEND': 'django.template.backends.django.DjangoTemplates',
        'DIRS': [BASE_DIR / 'templates'],
        'APP_DIRS': True,
        'OPTIONS': {
            'context_processors': [
                'django.template.context_processors.debug',
                'django.template.context_processors.request',
                'django.contrib.auth.context_processors.auth',
                'django.contrib.messages.context_processors.messages',
                'pointage.context_processors.dashboard_context',
                'pointage.context_processors.admin_badge_counts',
            ],
        },
    },
]

WSGI_APPLICATION = 'pointage_qr.wsgi.application'

DATABASES = {
    'default': {
        'ENGINE': 'django.db.backends.postgresql',
        'NAME': config('DB_NAME', default='pointage_qr'),
        'USER': config('DB_USER', default='knight'),
        'PASSWORD': config('DB_PASSWORD'),
        'HOST': config('DB_HOST', default='localhost'),
        'PORT': config('DB_PORT', default='5432'),
    }
}

AUTH_USER_MODEL = 'pointage.CustomUser'

AUTH_PASSWORD_VALIDATORS = [
    {'NAME': 'django.contrib.auth.password_validation.UserAttributeSimilarityValidator'},
    {'NAME': 'django.contrib.auth.password_validation.MinimumLengthValidator'},
    {'NAME': 'django.contrib.auth.password_validation.CommonPasswordValidator'},
    {'NAME': 'django.contrib.auth.password_validation.NumericPasswordValidator'},
]

LANGUAGE_CODE = 'fr-fr'
TIME_ZONE = 'Indian/Antananarivo'
USE_I18N = True
USE_TZ = True

if 'runserver' in sys.argv:
    os.environ['TZ'] = 'Indian/Antananarivo'

STATIC_URL = 'static/'
STATICFILES_DIRS = [BASE_DIR / 'static']
STATIC_ROOT = BASE_DIR / 'staticfiles'

MEDIA_URL = '/media/'
MEDIA_ROOT = BASE_DIR / 'media'

DEFAULT_AUTO_FIELD = 'django.db.models.BigAutoField'

REST_FRAMEWORK = {
    'DEFAULT_AUTHENTICATION_CLASSES': [
        'rest_framework.authentication.SessionAuthentication',
        'rest_framework.authentication.TokenAuthentication',
    ],
    'DEFAULT_PERMISSION_CLASSES': [
        'rest_framework.permissions.IsAuthenticated',
    ],
    # Nombre de proxys de confiance devant Django (0 = accès direct à
    # Gunicorn, 1 = derrière nginx). Sans ce réglage, DRF identifie le client
    # par l'en-tête X-Forwarded-For fourni par le client lui-même : la limite
    # de tentatives de connexion se contournait en le faisant varier.
    'NUM_PROXIES': config('NUM_PROXIES', default=0, cast=int),
}

# Cache : par défaut en mémoire, donc propre à chaque worker Gunicorn. Les
# compteurs de tentatives de connexion doivent être partagés entre workers :
# en production, renseigner CACHE_DIR (dossier accessible en écriture).
_cache_dir = config('CACHE_DIR', default='')
CACHES = {
    'default': (
        {'BACKEND': 'django.core.cache.backends.filebased.FileBasedCache', 'LOCATION': _cache_dir}
        if _cache_dir else
        {'BACKEND': 'django.core.cache.backends.locmem.LocMemCache'}
    ),
}

LOGIN_URL = '/login/'
LOGIN_REDIRECT_URL = '/dashboard/'
LOGOUT_REDIRECT_URL = '/login/'


# settings.py

# ============================================================
# CONFIGURATION JAZZMIN — Version Premium avec Navigation + Badges
# ============================================================
JAZZMIN_SETTINGS = {
    "custom_js": [
        "admin/js/jazzmin-badges.js",
        "admin/js/jazzmin-back-buttons.js",
    ],
    "custom_css": "admin/css/jazzmin-back-buttons.css",
    # ── Identité ──
    "site_title": "Pointage Admin",
    "site_header": "Pointage QR",
    "site_brand": "Pointage QR",
    "welcome_sign": "Bienvenue dans l'administration",
    "copyright": "Pointage QR © 2026",
    
    # ── Icônes ──
    "icons": {
        "auth": "fas fa-lock",
        "auth.user": "fas fa-user",
        "auth.Group": "fas fa-users",
        "pointage.CustomUser": "fas fa-user-gear",
        "pointage.Employe": "fas fa-users",
        "pointage.Pointage": "fas fa-clock-rotate-left",
        "pointage.Site": "fas fa-building",
        "pointage.Scan": "fas fa-qrcode",
        "pointage.Poste": "fas fa-briefcase",
        "pointage.JourFerie": "fas fa-calendar-days",
        "pointage.ConfigurationPointage": "fas fa-sliders",
        "pointage.AnomaliePointage": "fas fa-triangle-exclamation",
        "pointage.PointageAudit": "fas fa-shield-halved",
        "pointage.DemandeModification": "fas fa-pen-to-square",
    },
    
    # ── Liens du menu supérieur ──
    "topmenu_links": [
        {"name": "App Web", "url": "/", "new_window": False},
    ],
    
    "usermenu_links": [
        {"name": "App Web", "url": "/", "icon": "fas fa-home"},
    ],
    
    # ── Organisation de la sidebar ──
    "show_sidebar": True,
    "navigation_expanded": True,
    
    # ── Cacher les modèles inutiles ──
    "hide_models": [
        "authtoken.token",
        "authtoken.tokenproxy",
    ],
    
    "hide_apps": [],
    
    "order_with_respect_to": [
        "auth",
        "pointage",
    ],
    
    "default_icon_parents": "fas fa-folder",
    "default_icon_children": "fas fa-circle",
    
    "search_model": "pointage.Employe",
    "user_avatar": None,
    
    # ── Dashboard personnalisé ──
    "dashboard": "admin/index.html",
    
}

# ============================================================
# JAZZMIN UI TWEAKS — Version Premium
# ============================================================
JAZZMIN_UI_TWEAKS = {
    # ── Tailles ──
    "navbar_small_text": False,
    "footer_small_text": False,
    "body_small_text": False,
    "brand_small_text": False,
    
    # ── Couleurs ──
    "brand_colour": "navbar-dark",
    "accent": "accent-primary",
    
    # ── Navbar ──
    "navbar": "navbar-white navbar-light",
    "no_navbar_border": False,
    "navbar_fixed": True,
    
    # ── Layout ──
    "layout_boxed": False,
    "footer_fixed": False,
    
    # ── Sidebar ──
    "sidebar_fixed": True,
    "sidebar": "sidebar-dark-primary",
    "sidebar_nav_small_text": False,
    "sidebar_disable_expand": False,
    "sidebar_nav_child_indent": True,
    "sidebar_nav_compact_style": False,
    "sidebar_nav_legacy_style": False,
    "sidebar_nav_flat_style": True,
    
    # ── Thème ──
    "theme": "flatly",
    # On force le thème clair pour éviter que le mode sombre du navigateur
    # transforme le dashboard personnalisé (conçu en palette claire).
    "default_theme_mode": "light",
    
    # ── Boutons ──
    "button_classes": {
        "primary": "btn-primary",
        "secondary": "btn-outline-secondary",
        "info": "btn-outline-info",
        "warning": "btn-outline-warning",
        "danger": "btn-outline-danger",
        "success": "btn-success",
    },
}
