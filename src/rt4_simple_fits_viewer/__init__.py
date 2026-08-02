from flask import Flask

def create_app():
    app = Flask(__name__)
    from rt4_simple_fits_viewer.main.routes import bp as main_bp
    app.register_blueprint(main_bp)
    return app