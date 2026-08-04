import os
from flask import Flask


def create_app(initial_fits: list[str] | None = None) -> Flask:
    app = Flask(__name__)
    app.config["INITIAL_FITS"] = initial_fits or []

    from rt4_simple_fits_viewer.main.routes import bp as main_bp
    app.register_blueprint(main_bp)

    return app