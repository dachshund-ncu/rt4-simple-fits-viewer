from pathlib import Path
from secrets import token_hex

from flask import Flask

from .resources import Admission, MiB
from .uploads import ViewerRequest
from .workspaces import Workspaces


def create_app(initial_fits=None, config=None) -> Flask:
    app = Flask(__name__)
    app.request_class = ViewerRequest
    app.config.from_mapping(
        SECRET_KEY=token_hex(32),
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Strict",
        TRUSTED_HOSTS=["localhost", "127.0.0.1", "[::1]"],
        INITIAL_FITS=tuple(Path(path).resolve() for path in (initial_fits or ())),
        MAX_CONTENT_LENGTH=None,
        MAX_FORM_MEMORY_SIZE=None,
        MAX_FORM_PARTS=None,
        FITS_MAX_FILES=None,
        FITS_MAX_BYTES=None,
        FITS_MAX_SAMPLES=None,
        FITS_CONCURRENT_LOADS=None,
        UPLOAD_CONCURRENCY=None,
        SCIENCE_CONCURRENCY=None,
        EXPORT_CONCURRENCY=None,
        RESOURCE_MEMORY_RESERVE=128 * MiB,
        RESOURCE_MEMORY_RESERVE_FRACTION=0.1,
        RESOURCE_TEMP_RESERVE=64 * MiB,
        RESOURCE_ESTIMATE_FACTOR=1.2,
        RESOURCE_MEMORY_BUDGET=None,
        RESOURCE_TEMP_BUDGET=None,
        WORKSPACE_TTL=None,
        WORKSPACE_CAPACITY=None,
    )
    if config:
        app.config.update(config)
    app.extensions["workspaces"] = Workspaces()
    app.extensions["resources"] = Admission(app.config)

    from .main.routes import bp as main_bp
    from .api.routes import bp as api_bp

    app.register_blueprint(main_bp)
    app.register_blueprint(api_bp)
    return app
