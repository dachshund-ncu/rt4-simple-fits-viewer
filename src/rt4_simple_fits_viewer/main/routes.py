from flask import Blueprint, render_template, request
from ncu_salsa_rt4 import FitsSpectrum
import pandas as pd

bp = Blueprint(
    "main",
    __name__,
    template_folder="templates",
    static_folder="static",
    static_url_path="/static")

@bp.route("/")
def index():
    return render_template("index.html")

@bp.route("/load_fits_file", methods=["GET", "POST"])
def load_fits_file():
    fits_file = request.files["fits_spectral_file"]
    spec = FitsSpectrum(fits_file)
    dictionary = spec.get_header_data()
    df = pd.DataFrame(list(dictionary.items()), columns=["parameter", "value"] )
    return render_template("fits_contents.html", header_content=df.to_html(index=False))


