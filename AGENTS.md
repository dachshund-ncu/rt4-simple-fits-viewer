# RT4 web application

This repository contains the Flask-based RT4 FITS viewer and is the home of the future scientific viewer and archive. See [the architecture audit](docs/architecture_audit.md) for the baseline and roadmap.

- Work in this repository. Treat sibling `../ncu-salsa-rt4` (SALSA, Python scientific reference) and `../rt4svpp` (desktop scientific workflow and UX reference) as read-only.
- Keep reduced FITS science in SALSA. Keep HTTP, authorization, catalog association, quality policy, archive storage and result presentation in the application. RAW reduction and Web Reductor are outside the viewer's scope.
- Preserve archival FITS bytes. Use disposable files for failure tests. Keep physical source identity, original FITS OBJECT and telescope pointing distinct. Preserve units, time scales, velocity conventions, selection bounds and provenance in scientific contracts.
- Use Python 3.11+ and follow adjacent source style. The current entry points are `rt4fv`, `run.py` and `rt4_simple_fits_viewer.create_app`. Keep dependency declarations standard PEP 508 and verify changes with both pip and uv.
- Keep scientific services callable without a Flask request. Scope mutable data to an explicit operation or workspace and validate grid compatibility before shared-channel science. Keep routes and UI state separate from numerical processing.
- Use bundled `sample_data/` as read-only smoke fixtures and SALSA's existing numerical regressions as the library baseline. Prefer Flask test clients for API tests and browser tests for coordinated plot interactions.

- Treat the live observational archive and immutable publication
  datasets as separate concepts. Preserve reproducibility across
  archive updates, reprocessing and quality flag changes.

- Prefer incremental, functional improvements over speculative
  abstractions. Introduce new dependencies and infrastructure
  only when justified by concrete requirements.
## Viewer foundation

- Run the local viewer with `uv run rt4fv` and application tests with `uv run --locked python -m pytest -q`. Test with the SALSA commit in `pyproject.toml`, which is also recorded in `uv.lock`.
- Treat a dataset revision as fixed membership. Put dataset, revision and observation IDs in API traffic. Keep upload and close mutations scoped to the signed browser session and use the expected revision on replacement.
- Keep scientific payloads as plain JSON with explicit units and axis conventions. Render metadata as text, build Plotly figures in the browser, and use the locally served bundle from the pinned Plotly package.
