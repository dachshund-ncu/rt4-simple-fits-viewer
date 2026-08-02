from flask import Blueprint, render_template, request
from ncu_salsa_rt4 import FitsSpectrum
import pandas as pd
import plotly.graph_objects as go
import plotly
from plotly.subplots import make_subplots
import json

bp = Blueprint(
    "main",
    __name__,
    template_folder="templates",
    static_folder="static",
    static_url_path="/static")


def _generate_spectrum_plot(spec: FitsSpectrum):
    fig = make_subplots(rows=1, cols=1, shared_xaxes=True, shared_yaxes=False)
    fig.add_trace(
        go.Scatter(
            x=spec.velocity_table,
            y=spec.i_tab,
            mode="lines",
            name="I",
            line=dict(color="green", width=1.5),
        ),
        row=1, col=1,
    )
    fig.add_trace(
        go.Scatter(
            x=spec.velocity_table,
            y=spec.v_tab,
            mode="lines",
            name="V",
            line=dict(color="violet", width=1.5),
        ),
        row=1, col=1
    )
    fig.add_trace(
        go.Scatter(
            x=spec.velocity_table,
            y=spec.lhc_tab,
            mode="lines",
            name="LHC",
            line=dict(color="red", width=1.5),
        ),
        row=1, col=1
    )
    fig.add_trace(
        go.Scatter(
            x=spec.velocity_table,
            y=spec.rhc_tab,
            mode="lines",
            name="RHC",
            line=dict(color="blue", width=1.5),
        ),
        row=1, col=1
    )

    fig.update_layout(
        template="plotly_dark",
        title="Spectral Line (Stokes I)",
        xaxis_title="Velocity [km/s]",
        yaxis_title="Amplitude",
        margin=dict(l=50, r=20, t=40, b=40),
        paper_bgcolor="rgba(0,0,0,0)",
        plot_bgcolor="rgba(0,0,0,0)",
    )

    plot_json = json.dumps(fig, cls=plotly.utils.PlotlyJSONEncoder)
    return plot_json

@bp.route("/")
def index():
    return render_template("index.html")

@bp.route("/load_fits_file", methods=["GET", "POST"])
def load_fits_file():
    fits_file = request.files["fits_spectral_file"]
    spec = FitsSpectrum(fits_file)
    dictionary = spec.get_header_data()
    df = pd.DataFrame(list(dictionary.items()), columns=["parameter", "value"] )
    table_html = df.to_html(
        classes="table table-hover table-striped table-sm mb-0 align-middle",
        index=False,
        escape=False
    )
    return render_template(
        "index.html",
        header_content=table_html,
        spectrum_plot_i=_generate_spectrum_plot(spec))


