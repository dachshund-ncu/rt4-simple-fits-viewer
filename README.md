# NCU RT4 simple spectrum viewer

A local browser viewer for reduced FITS observations from the Nicolaus Copernicus University 32-meter radio telescope.

## Install

Use Python 3.11 or newer and Git. The scientific dependency and its astronomy dependency are pinned to specific Git revisions. The initial install needs access to those revisions and the Python package artifacts. Once installed, the viewer can load FITS files and display plots offline.

With uv:

```sh
uv sync --locked
uv run rt4fv
```

With pip in a virtual environment:

```sh
python -m pip install .
rt4fv
```

## Load and explore spectra

Start with `rt4fv` and choose one or more reduced RT4 FITS files, or launch with local files already selected:

```sh
rt4fv 'sample_data/*.fits'
```

The server listens on `127.0.0.1:5000` by default. Use `--port` to select another port or `--no-browser` to open the viewer manually.

Select an observation from the file list, dynamic spectrum, or light curve. Clicking the dynamic or single spectrum selects a velocity for the light curve. The curve displays the nearest sampled channel and SALSA's full-spectrum RMS. Zooming the dynamic spectrum also updates the visible range of the corresponding companion plot.

Use **Replace Dataset** to load a different series. If any file fails validation, the active dataset stays open. Use **Close Dataset** to release it immediately. Datasets belong to the current browser session and are held in memory while the server is running.

See the [Phase 1A implementation record](docs/architecture_audit.md#phase-1a-implementation) for API routes, scientific policies, limits and verification.

## Tests

```sh
uv run --locked python -m pytest -q
```
