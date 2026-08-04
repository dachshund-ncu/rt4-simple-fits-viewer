import json
import os
import pandas as pd
import plotly
import plotly.graph_objects as go
from plotly.subplots import make_subplots
from flask import (
    Blueprint,
    render_template,
    request,
    current_app,
    flash,
    redirect,
    url_for,
    jsonify,
)
from werkzeug.datastructures import FileStorage
from ncu_salsa_rt4 import FitsSpectrum, FitsCube

bp = Blueprint(
    "main",
    __name__,
    template_folder="templates",
    static_folder="static",
    static_url_path="/static",
)


def _generate_spectrum_plot(spec: FitsSpectrum):
    fig = make_subplots(rows=1, cols=1, shared_xaxes=True, shared_yaxes=False)
    traces = [
        (spec.i_tab, "I", "#22c55e"),
        (spec.v_tab, "V", "#c084fc"),
        (spec.lhc_tab, "LHC", "#ef4444"),
        (spec.rhc_tab, "RHC", "#3b82f6"),
    ]

    for data_tab, name, color in traces:
        fig.add_trace(
            go.Scatter(
                x=spec.velocity_table,
                y=data_tab,
                mode="lines",
                name=name,
                line=dict(color=color, width=1.5),
                hovertemplate=f"<b>{name}</b>: %{{y:.2f}}<extra></extra>",
            )
        )

    fig.update_layout(
        template="plotly_dark",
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

    fig.update_xaxes(
        title_text="Velocity [km/s]",
        showgrid=True,
        gridcolor="rgba(255,255,255,0.08)",
        showspikes=True,
        spikemode="across",
        spikesnap="cursor",
        spikecolor="rgba(255,255,255,0.35)",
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
def _parse_and_cache_spectra(sources: list[str | FileStorage] | str):
    """Parses spectra into RAM using FitsCube (handles flagging & MJD sorting)."""
    if isinstance(sources, str) and os.path.isdir(sources):
        cube = FitsCube(cat_with_source=sources)
    else:
        files_list = sources if isinstance(sources, list) else [sources]
        cube = FitsCube(fits_files=files_list)

    cached_spectra = []
    for spec in cube.spectra:
        filename = getattr(spec, "fits_original_fname", "spectrum.fits")

        dictionary = spec.get_header_data()
        df = pd.DataFrame(list(dictionary.items()), columns=["parameter", "value"])
        table_html = df.to_html(
            classes="table table-hover table-striped table-sm mb-0 align-middle",
            index=False,
            escape=False,
        )
        plot_json = json.loads(_generate_spectrum_plot(spec))

        cached_spectra.append({
            "filename": filename,
            "header_html": table_html,
            "plot_data": plot_json,
        })

    current_app.config["LOADED_SPECTRA"] = cached_spectra
    return cached_spectra


def _render_page_response(spectra_cache: list[dict]):
    if not spectra_cache:
        flash("No valid (unflagged) FITS files found.", "warning")
        return render_template("index.html")

    files_info = [
        {"index": idx, "name": item["filename"]}
        for idx, item in enumerate(spectra_cache)
    ]

    first_item = spectra_cache[0]

    return render_template(
        "index.html",
        header_content=first_item["header_html"],
        spectrum_plot_i=json.dumps(first_item["plot_data"]),
        loaded_files=files_info,
        active_index=0,
    )


@bp.route("/")
def index():
    loaded_spectra = current_app.config.get("LOADED_SPECTRA")
    if loaded_spectra and len(loaded_spectra) > 0:
        return _render_page_response(loaded_spectra)

    initial_fits = current_app.config.get("INITIAL_FITS")
    if initial_fits and len(initial_fits) > 0:
        cached = _parse_and_cache_spectra(initial_fits)
        return _render_page_response(cached)

    return render_template("index.html")


@bp.route("/load_fits_file", methods=["POST"])
def load_fits_file():
    uploaded_files = request.files.getlist("fits_spectral_file")

    if not uploaded_files or uploaded_files[0].filename == "":
        flash("No file selected", "warning")
        return redirect(url_for("main.index"))

    valid_files = [f for f in uploaded_files if f.filename != ""]
    cached = _parse_and_cache_spectra(valid_files)
    return _render_page_response(cached)


@bp.route("/api/spectrum/<int:index>", methods=["GET"])
def get_spectrum_api(index: int):
    spectra = current_app.config.get("LOADED_SPECTRA", [])

    if index < 0 or index >= len(spectra):
        return jsonify({"error": "Index out of range"}), 404

    target = spectra[index]
    return jsonify({
        "index": index,
        "filename": target["filename"],
        "header_html": target["header_html"],
        "plot_data": target["plot_data"],
    })