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
    traces = [
        (spec.i_tab, "I", "#22c55e"),  # Zwykła zieleń
        (spec.v_tab, "V", "#c084fc"),  # Fiolet
        (spec.lhc_tab, "LHC", "#ef4444"),  # Czerwień
        (spec.rhc_tab, "RHC", "#3b82f6"),  # Niebieski
    ]

    for data_tab, name, color in traces:
        fig.add_trace(
            go.Scatter(
                x=spec.velocity_table,
                y=data_tab,
                mode="lines",
                name=name,
                line=dict(color=color, width=1.5),
                # Tag <extra></extra> kasuje dodatkowy, brzydki blok z nazwą serii z boku:
                hovertemplate=f"<b>{name}</b>: %{{y:.2f}}<extra></extra>",
            )
        )

    fig.update_layout(
        template="plotly_dark",
        # KLUCZ 1: "closest" wyłącza domyślną, litych gabarytów białą linię 'hoverline'
        hovermode="x",
        hoverlabel=dict(
            bgcolor="rgba(24, 24, 27, 0.9)",
            font_color="#ffffff",
            font_family="monospace",
            bordercolor="rgba(255, 255, 255, 0.1)",
        ),
        autosize=True,
        margin=dict(l=60, r=25, t=30, b=40),
        paper_bgcolor="rgba(0,0,0,0)",
        plot_bgcolor="rgba(0,0,0,0)",
    )

    # KLUCZ 2: Konfiguracja jednorodnej, cienkiej linii spikeline 1px
    fig.update_xaxes(
        title_text="Velocity [km/s]",
        showgrid=True,
        gridcolor="rgba(255,255,255,0.08)",
        showspikes=True,
        spikemode="across",
        spikesnap="cursor",
        spikecolor="rgba(255,255,255,0.35)",  # Subtelny, półprzezroczysty szary/biały
        spikethickness=2,
        spikedash="dash",
    )

    fig.update_yaxes(
        title_text="Amplitude",
        showgrid=True,
        gridcolor="rgba(255,255,255,0.08)",
        showspikes=False,
    )

    return json.dumps(fig, cls=plotly.utils.PlotlyJSONEncoder)

@bp.route("/")
def index():
    return render_template("index.html")

@bp.route("/load_fits_file", methods=["GET", "POST"])
def load_fits_file():
    fits_file = request.files["fits_spectral_file"]
    filename = fits_file.filename  # Pobranie nazwy załadowanego pliku

    spec = FitsSpectrum(fits_file)
    dictionary = spec.get_header_data()
    df = pd.DataFrame(list(dictionary.items()), columns=["parameter", "value"])
    table_html = df.to_html(
        classes="table table-hover table-striped table-sm mb-0 align-middle",
        index=False,
        escape=False,
    )
    return render_template(
        "index.html",
        header_content=table_html,
        spectrum_plot_i=_generate_spectrum_plot(spec),
        loaded_filename=filename,  # Przekazanie nazwy pliku
    )


