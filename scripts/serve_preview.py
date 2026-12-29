import argparse
import os
import secrets
import sys
from pathlib import Path

root = Path(__file__).resolve().parent.parent
site = root / 'site'
local = site / '.local'
sys.path[:0] = [str(site), str(root)]
os.environ['DJANGO_SETTINGS_MODULE'] = 'siteconfig.settings'

from django.conf import settings
from django.core.management import call_command
from django.core.wsgi import get_wsgi_application
from django.urls import include, path, re_path
from django.views.generic import RedirectView
from django.views.static import serve as serve_asset
from waitress import serve

parser = argparse.ArgumentParser()
parser.add_argument('host')
parser.add_argument('--port', type=int, default=18090)
args = parser.parse_args()

data_dir = local / 'public-preview'
data_dir.mkdir(parents=True, exist_ok=True)
key_path = data_dir / 'secret.txt'
try:
    with key_path.open('x', encoding='utf-8') as key_file:
        key_file.write(secrets.token_urlsafe(48))
except FileExistsError:
    pass

settings.SECRET_KEY = key_path.read_text(encoding='utf-8').strip()
settings.DEBUG = False
settings.ALLOWED_HOSTS = [args.host, '127.0.0.1', 'localhost']
settings.CSRF_TRUSTED_ORIGINS = [f'https://{args.host}']
settings.SESSION_COOKIE_NAME = 'agregatorik_preview_session'
settings.CSRF_COOKIE_NAME = 'agregatorik_preview_csrf'
settings.SESSION_COOKIE_SECURE = True
settings.CSRF_COOKIE_SECURE = True
settings.DATABASES['default']['NAME'] = data_dir / 'preview.sqlite'
settings.STATIC_URL = '/static/'
settings.STATIC_ROOT = data_dir / 'static'
settings.ROOT_URLCONF = __name__
settings.MIDDLEWARE = [*settings.MIDDLEWARE, 'django.middleware.clickjacking.XFrameOptionsMiddleware']

application = get_wsgi_application()
urlpatterns = [
    path('design/', RedirectView.as_view(pattern_name='demo')),
    re_path(r'^static/(?P<path>.+)$', serve_asset, {'document_root': settings.STATIC_ROOT}),
    path('', include('siteconfig.urls')),
]

call_command('migrate', interactive=False, verbosity=0)
call_command('collectstatic', interactive=False, verbosity=0)
serve(application, host='127.0.0.1', port=args.port, url_scheme='https')
