"""Same-origin deployment factory. Local development still uses main:create_app."""
from contextlib import asynccontextmanager
import os
from pathlib import Path
from urllib.parse import urlsplit

from fastapi import FastAPI
from starlette.exceptions import HTTPException
from starlette.staticfiles import StaticFiles

from .demo_access import DemoAccess
from .main import create_app as create_api

FRONTEND_DIST = Path(__file__).resolve().parents[2] / 'frontend' / 'dist'


class ProductionConfigurationError(RuntimeError):
    """Safe startup error, with no configuration values."""


class FrontendFiles(StaticFiles):
    async def get_response(self, path, scope):
        # Only known client-side navigation routes get the SPA shell. Missing
        # assets, traversal attempts and unknown paths stay real HTTP errors.
        if path in ('.', '', 'new') or (
            path.startswith('inspections/') and len(path.split('/')) == 2
            and path.split('/')[1] not in ('', '.', '..')
        ):
            path = 'index.html'
        return await super().get_response(path, scope)


def configuration():
    origin = os.environ.get('ROOMPROOF_PUBLIC_ORIGIN', '')
    password = os.environ.get('ROOMPROOF_DEMO_PASSWORD', '')
    secret = os.environ.get('ROOMPROOF_SESSION_SECRET', '')
    try:
        parsed = urlsplit(origin)
        if (parsed.scheme != 'https' or not parsed.hostname or parsed.username is not None
                or parsed.password is not None or parsed.path or parsed.query or parsed.fragment
                or any(c.isspace() for c in origin) or parsed.port == 0
                or origin != f'https://{parsed.netloc}'):
            raise ValueError()
        if not 24 <= len(password) <= 256 or not 32 <= len(secret) <= 256:
            raise ValueError()
        if not password.strip() or not secret.strip() or password == secret:
            raise ValueError()
        if (os.environ.get('ROOMPROOF_REPOSITORY') != 'postgresql'
                or os.environ.get('ROOMPROOF_IMAGE_STORAGE') != 's3'):
            raise ValueError()
        if not (FRONTEND_DIST / 'index.html').is_file() or not (FRONTEND_DIST / 'assets').is_dir():
            raise ValueError()
    except (ValueError, OSError):
        raise ProductionConfigurationError(
            'Production requires an HTTPS origin, distinct strong demo/session secrets, '
            'PostgreSQL + S3 configuration, and a built frontend'
        ) from None
    return origin, password, secret


def create_app():
    origin, password, secret = configuration()
    # Validate all deployment-only inputs before constructing owned DB/SDK clients.
    files = FrontendFiles(directory=FRONTEND_DIST, check_dir=True)
    api = create_api()

    @asynccontextmanager
    async def lifespan(app):
        # Mounted app lifespans do not run automatically. Forward explicitly so
        # the existing composition owns and closes its engine/storage/AI clients.
        async with api.router.lifespan_context(api):
            yield

    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)
    # Reserve /api itself as well as /api/*; never redirect it into SPA navigation.
    @app.api_route('/api', methods=['GET', 'HEAD', 'POST', 'PUT', 'PATCH', 'DELETE', 'OPTIONS'])
    def api_root():
        raise HTTPException(404, 'Not Found')

    app.mount('/api', api)
    app.mount('/', files)
    app.add_middleware(DemoAccess, origin=origin, password=password, session_secret=secret)
    return app
