import copy
import json
import os
from flask import (
    Blueprint,
    current_app,
    flash,
    jsonify,
    redirect,
    render_template,
    request,
    url_for,
)
from ncu_salsa_rt4 import FitsCube, FitsSpectrum
import pandas as pd
import plotly
import plotly.graph_objects as go
from plotly.subplots import make_subplots
from werkzeug.datastructures import FileStorage

bp = Blueprint(
    "main",
    __name__,
    template_folder="templates",
    static_folder="static",
    static_url_path="/static",
)


def _build_base_figure_template() -> dict:
    """Tworzy jednolitą strukturę (szablon) wykresu widma przy starcie aplikacji."""
    fig = make_subplots(rows=1, cols=1, shared_xaxes=True, shared_yaxes=False)
    traces = [
        ("I", "#22c55e"),
        ("V", "#c084fc"),
        ("LHC", "#ef4444"),
        ("RHC", "#3b82f6"),
    ]

    for name, color in traces:
        fig.add_trace(
            go.Scatter(
                x=[],
                y=[],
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

    return fig.to_dict()


def _build_light_curve_figure_template() -> dict:
    """Tworzy szablon wykresu krzywej blasku dostosowany do obserwacji radioastronomicznych."""
    fig = make_subplots(rows=1, cols=1, shared_xaxes=True, shared_yaxes=False)

    traces = [
        ("I", "#22c55e"),
        ("V", "#c084fc"),
        ("LHC", "#ef4444"),
        ("RHC", "#3b82f6"),
    ]

    for name, color in traces:
        fig.add_trace(
            go.Scatter(
                x=[],
                y=[],
                mode="markers",
                name=name,
                marker=dict(size=5, color=color),
                line=dict(color=color, width=1.0),
                hovertemplate=f"<b>{name}</b>: %{{y:.3f}}<extra></extra>",
            )
        )

    fig.update_layout(
        template="plotly_dark",
        hovermode="x unified",
        hoverlabel=dict(
            bgcolor="rgba(24, 24, 27, 0.9)",
            font_color="#ffffff",
            font_family="monospace",
            bordercolor="rgba(255, 255, 255, 0.1)",
        ),
        autosize=True,
        margin=dict(l=60, r=25, t=40, b=40),
        paper_bgcolor="rgba(0,0,0,0)",
        plot_bgcolor="rgba(0,0,0,0)",
    )

    fig.update_xaxes(
        title_text="Time [MJD]",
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
        title_text="Flux Density [Jy]",
        showgrid=True,
        gridcolor="rgba(255,255,255,0.08)",
        showspikes=False,
    )

    return fig.to_dict()


# Szablony figur tworzone raz w pamięci modułu
BASE_FIGURE_TEMPLATE = _build_base_figure_template()
LCS_FIGURE_TEMPLATE = _build_light_curve_figure_template()


def _generate_spectrum_plot(spec: FitsSpectrum) -> dict:
    """Wstrzykuje surowe wektory NumPy do skopiowanego szablonu figury widma."""
    plot_dict = copy.deepcopy(BASE_FIGURE_TEMPLATE)

    x_data = spec.velocity_table.tolist()
    y_datasets = [spec.i_tab, spec.v_tab, spec.lhc_tab, spec.rhc_tab]

    for idx, y_data in enumerate(y_datasets):
        plot_dict["data"][idx]["x"] = x_data
        plot_dict["data"][idx]["y"] = y_data.tolist()

    return plot_dict


def _generate_light_curve_plot(df: pd.DataFrame, velocity: float) -> dict:
    """Wstrzykuje dane serii czasowej z DataFrame do szablonu krzywej blasku wraz z niepewnościami."""
    plot_dict = copy.deepcopy(LCS_FIGURE_TEMPLATE)

    plot_dict["layout"]["title"] = {
        "text": f"Light Curve @ v = {velocity:.2f} km/s",
        "font": {"size": 13, "color": "#f8f9fa"},
    }

    mjd_data = df["MJD"].tolist()
    trace_mapping = {
        "I": ("I", "I_rms"),
        "V": ("V", "V_rms"),
        "LHC": ("LHC", "LHC_rms"),
        "RHC": ("RHC", "RHC_rms"),
    }

    active_traces = []
    for trace_template in plot_dict["data"]:
        name = trace_template["name"]
        if name in trace_mapping and trace_mapping[name][0] in df.columns:
            col_y, col_err = trace_mapping[name]
            trace_template["x"] = mjd_data
            trace_template["y"] = df[col_y].tolist()

            if col_err in df.columns:
                trace_template["error_y"] = {
                    "type": "data",
                    "array": df[col_err].tolist(),
                    "visible": True,
                    "thickness": 1,
                    "width": 3,
                    "color": trace_template["line"]["color"],
                }
            active_traces.append(trace_template)

    plot_dict["data"] = active_traces
    return plot_dict


def _get_spectrum_payload(spec: FitsSpectrum) -> dict:
    """Przygotowuje HTML tabeli i strukturę wykresu dla wybranego widma."""
    dictionary = spec.get_header_data()
    df = pd.DataFrame(list(dictionary.items()), columns=["parameter", "value"])
    table_html = df.to_html(
        classes="table table-hover table-striped table-sm mb-0 align-middle",
        index=False,
        escape=False,
    )
    return {
        "header_html": table_html,
        "plot_data": _generate_spectrum_plot(spec),
    }


def _parse_and_cache_spectra(sources: list[str | FileStorage] | str) -> list[dict]:
    """Ładuje dane do FitsCube, zachowuje surowy cube w configu i zwraca lekkie metadane."""
    if isinstance(sources, str) and os.path.isdir(sources):
        cube = FitsCube(cat_with_source=sources)
    else:
        files_list = sources if isinstance(sources, list) else [sources]
        cube = FitsCube(fits_files=files_list)

    current_app.config["FITS_CUBE"] = cube

    return [
        {
            "index": idx,
            "name": getattr(spec, "fits_original_fname", "spectrum.fits"),
        }
        for idx, spec in enumerate(cube.spectra)
    ]


def _render_page_response(files_info: list[dict]):
    if not files_info:
        flash("No valid (unflagged) FITS files found.", "warning")
        return render_template("index.html")

    cube: FitsCube = current_app.config.get("FITS_CUBE")
    first_payload = _get_spectrum_payload(cube.spectra[0])

    # -- initial light curve for the mid velocity --
    mid_vel = float(cube.get_vel_array()[len(cube.get_vel_array()) // 2 ])
    df_lc: pd.DataFrame = cube.get_light_curve(velocity=mid_vel, df=True)
    lc_plot_data = _generate_light_curve_plot(df=df_lc, velocity=mid_vel)

    return render_template(
        "index.html",
        header_content=first_payload["header_html"],
        spectrum_plot_i=json.dumps(
            first_payload["plot_data"], cls=plotly.utils.PlotlyJSONEncoder
        ),
        light_curve_plot_i=json.dumps(
            lc_plot_data, cls=plotly.utils.PlotlyJSONEncoder
        ),
        loaded_files=files_info,
        active_index=0,
    )


@bp.route("/")
def index():
    cube: FitsCube = current_app.config.get("FITS_CUBE")
    if cube and len(cube.spectra) > 0:
        files_info = [
            {
                "index": idx,
                "name": getattr(spec, "fits_original_fname", "spectrum.fits"),
            }
            for idx, spec in enumerate(cube.spectra)
        ]
        return _render_page_response(files_info)

    initial_fits = current_app.config.get("INITIAL_FITS")
    if initial_fits and len(initial_fits) > 0:
        files_info = _parse_and_cache_spectra(initial_fits)
        return _render_page_response(files_info)

    return render_template("index.html")


@bp.route("/load_fits_file", methods=["POST"])
def load_fits_file():
    uploaded_files = request.files.getlist("fits_spectral_file")

    if not uploaded_files or uploaded_files[0].filename == "":
        flash("No file selected", "warning")
        return redirect(url_for("main.index"))

    valid_files = [f for f in uploaded_files if f.filename != ""]
    files_info = _parse_and_cache_spectra(valid_files)
    return _render_page_response(files_info)


@bp.route("/api/spectrum/<int:index>", methods=["GET"])
def get_spectrum_api(index: int):
    cube: FitsCube = current_app.config.get("FITS_CUBE")

    if not cube or index < 0 or index >= len(cube.spectra):
        return jsonify({"error": "Index out of range"}), 404

    spec = cube.spectra[index]
    payload = _get_spectrum_payload(spec)

    return jsonify({
        "index": index,
        "filename": getattr(spec, "fits_original_fname", "spectrum.fits"),
        "header_html": payload["header_html"],
        "plot_data": payload["plot_data"],
    })


@bp.route("/api/dynamic_spectrum", methods=["GET"])
def dynamic_spectrum():
    """Generuje dane widma dynamicznego (MJD na osi X, prędkość radialna na osi Y)."""
    cube = current_app.config.get("FITS_CUBE")
    if not cube or not hasattr(cube, "spectra") or len(cube.spectra) == 0:
        return jsonify({"error": "Brak załadowanego obiektu FitsCube w pamięci"}), 400

    try:
        z_matrix = cube.get2_ddata_array(pol="I")
        x_axis = cube.get_mjd_array().tolist()
        y_axis = cube.get_vel_array().tolist()
    except (BufferError, AttributeError, ValueError) as e:
        return jsonify({"error": f"Błąd podczas ekstrakcji danych z Cube: {str(e)}"}), 400

    if z_matrix.size == 0:
        return jsonify({"error": "Pusta macierz danych w FitsCube"}), 400

    fig = go.Figure(
        data=go.Heatmap(
            z=z_matrix,
            x=x_axis,
            y=y_axis,
            colorscale="jet",
            hoverongaps=False,
            colorbar=dict(title=dict(text="K / Jy", side="top"), thickness=15),
        )
    )

    fig.update_layout(
        template="plotly_dark",
        paper_bgcolor="rgba(0,0,0,0)",
        plot_bgcolor="rgba(0,0,0,0)",
        margin=dict(l=60, r=20, t=30, b=50),
        xaxis=dict(
            title="Time (MJD)",
            showgrid=True,
            gridcolor="#333333",
            tickformat=".4f",
        ),
        yaxis=dict(
            title="Radial Velocity (km/s)",
            showgrid=True,
            gridcolor="#333333",
        ),
    )

    return jsonify({"plot_data": json.loads(fig.to_json())})


@bp.route("/api/light_curve", methods=["GET"])
def get_light_curve_api():
    velocity = request.args.get("velocity", type=float)
    if velocity is None:
        return jsonify({"error": "Velocity parameter is required"}), 400

    cube: FitsCube = current_app.config.get("FITS_CUBE")
    if not cube:
        return jsonify({"error": "No FITS cube loaded"}), 400

    try:
        df = cube.get_light_curve(velocity, df=True)
    except Exception as e:
        return jsonify({"error": f"Failed to extract light curve: {str(e)}"}), 500

    if df.empty:
        return jsonify({"error": f"No data found for velocity {velocity}"}), 444

    plot_data = _generate_light_curve_plot(df, velocity)

    return jsonify({
        "plot_data": plot_data,
        "velocity": velocity,
    })