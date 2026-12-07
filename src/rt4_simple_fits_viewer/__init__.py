from pathlib import Path
from secrets import token_hex
from threading import BoundedSemaphore

from flask import Flask

from .workspaces import Workspaces


def create_app(initial_fits=None, config=None) -> Flask:
    app = Flask(__name__)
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
        FITS_CONCURRENT_LOADS=2,
        WORKSPACE_TTL=None,
        WORKSPACE_CAPACITY=8,
    )
    if config:
        app.config.update(config)
    app.extensions["workspaces"] = Workspaces()
    app.extensions["fits_load_slots"] = BoundedSemaphore(app.config["FITS_CONCURRENT_LOADS"])

    from .main.routes import bp as main_bp
    from .api.routes import bp as api_bp

    app.register_blueprint(main_bp)
    app.register_blueprint(api_bp)
    return app
