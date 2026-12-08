"""Render the existing viewer and handle workspace mutations."""

from secrets import compare_digest, token_hex

from flask import Blueprint, current_app, jsonify, redirect, render_template, request, session, url_for
from werkzeug.exceptions import RequestEntityTooLarge

from ..datasets import STORAGE_FULL, ViewerError, load_dataset
from ..flags import filter_uploads, FITS_NAME, MAX_FLAG_BYTES
from ..uploads import READ_BLOCK, UploadSpool

bp = Blueprint("main", __name__)
BRAND = {
    "name": "RT4SV++",
    "description": "RT4 Spectra Visualizer",
    "institution": "NCU",
    "university": "Nicolaus Copernicus University",
    "department": "Institute of Astronomy",
    "icon": "icons/deathstaradder.svg",
}


def current_revision():
    owner = session.get("workspace")
    if owner is None:
        return None
    return current_app.extensions["workspaces"].current(owner, current_app.config["WORKSPACE_TTL"])


def replace_revision(expected, dataset):
    return current_app.extensions["workspaces"].replace(
        session["workspace"], expected, dataset,
        ttl=current_app.config["WORKSPACE_TTL"],
        capacity=current_app.config["WORKSPACE_CAPACITY"],
    )


def admit(expected, sources):
    with current_app.extensions["resources"].begin("load") as reservation:
        dataset = load_dataset(
            sources,
            max_files=current_app.config["FITS_MAX_FILES"],
            max_bytes=current_app.config["FITS_MAX_BYTES"],
            max_samples=current_app.config["FITS_MAX_SAMPLES"],
            reservation=reservation,
        )
        return replace_revision(expected, dataset)


def render_view(revision=None, message=None, status=200):
    dataset_url = None
    if revision:
        dataset_url = url_for("api.dataset", dataset_id=revision.dataset.id, revision=revision.revision)
    return render_template(
        "index.html", brand=BRAND, dataset_url=dataset_url,
        revision=revision.revision if revision else "",
        csrf=session.get("csrf", ""), message=message,
    ), status


def check_mutation():
    token = session.get("csrf")
    candidate = request.form.get("csrf", "")
    if not token or not compare_digest(token.encode(), candidate.encode()):
        raise ViewerError("invalid_session", "Reload the viewer before changing your dataset.", 403)
    expected = request.form.get("revision", "")
    current = current_revision()
    if expected != (current.revision if current else ""):
        raise ViewerError("stale_workspace", "The workspace changed or expired. Reload the page and try again.", 409)
    return expected


@bp.after_request
def no_cache_view(response):
    response.headers["Cache-Control"] = "no-store"
    return response


@bp.get("/")
def index():
    if "workspace" not in session:
        session["workspace"] = token_hex(32)
        session["csrf"] = token_hex(32)
        initial = current_app.config["INITIAL_FITS"]
        if initial:
            try:
                return render_view(admit("", initial))
            except ViewerError as exc:
                return render_view(message=str(exc), status=exc.status)
            except MemoryError:
                return render_view(message="The server ran out of memory while loading the dataset.", status=503)
    return render_view(current_revision())


def upload_error(message, status, code=None, details=None):
    if request.accept_mimetypes.best_match(["text/html", "application/json"]) == "application/json":
        return jsonify(error={"message": message, "code": code, "resources": details}), status
    return render_view(current_revision(), message, status)


def parse_upload(reservation):
    length = request.content_length
    limit = current_app.config["MAX_CONTENT_LENGTH"]
    if limit is not None and length is not None and length > limit:
        raise RequestEntityTooLarge()
    budget = length or READ_BLOCK
    multipart = request.mimetype == "multipart/form-data"
    reservation.resize(memory=2 * budget + 4 * READ_BLOCK, temp=budget if multipart else 0)
    if not multipart:
        return check_mutation()
    spool = UploadSpool(request.stream, reservation, length)
    request.environ["rt4.upload_spool"] = spool
    request.stream = spool
    return check_mutation()


@bp.post("/load_fits_file")
def load_fits_file():
    try:
        if not session.get("csrf"):
            raise ViewerError("invalid_session", "Reload the viewer before changing your dataset.", 403)
        with current_app.extensions["resources"].begin("upload") as reservation:
            try:
                expected = parse_upload(reservation)
                uploads = [file for file in request.files.getlist("fits_spectral_file") if file.filename]
                spool = request.environ.get("rt4.upload_spool")
                if spool is not None:
                    spool.file.flush()
                reservation.materialized()
                flags = request.files.getlist("flag_file")
                if len(flags) > 1 or (flags and FITS_NAME.search(flags[0].filename)):
                    raise ViewerError("invalid_flags", "Choose one auxiliary flag file.")
                if flags:
                    stream = flags[0].stream
                    size = stream.seek(0, 2)
                    stream.seek(0)
                    if size > MAX_FLAG_BYTES:
                        raise ViewerError("flag_too_large", "Flag lists must be at most 1 MiB.", 413)
                    # Bound temporary text, split lines, and basename set allocations.
                    reservation.resize(memory=40 * size + 64 * 1024)
                uploads, excluded = filter_uploads(uploads, flags[0] if flags else None)
                reservation.materialized()
                admit(expected, uploads)
            finally:
                spool = request.environ.pop("rt4.upload_spool", None)
                if spool is not None:
                    spool.file.close()
    except ViewerError as exc:
        return upload_error(str(exc), exc.status, exc.code, getattr(exc, "details", None))
    except OSError as exc:
        if exc.errno not in STORAGE_FULL:
            raise
        return upload_error("Temporary storage filled while parsing the upload. Free space and try again.", 503)
    except MemoryError:
        return upload_error("The server ran out of memory while loading the dataset. Close a dataset or choose a smaller series.", 503)
    if request.accept_mimetypes.best_match(["text/html", "application/json"]) == "application/json":
        return jsonify(location=url_for("main.index"), **({"excluded": excluded, "remaining": len(uploads)} if flags else {}))
    return redirect(url_for("main.index"), code=303)


@bp.post("/close_dataset")
def close_dataset():
    try:
        replace_revision(check_mutation(), None)
    except ViewerError as exc:
        return render_view(current_revision(), str(exc), exc.status)
    return redirect(url_for("main.index"), code=303)


@bp.app_errorhandler(RequestEntityTooLarge)
def request_limit(_error):
    return upload_error("The upload exceeds the request limit. Choose fewer or smaller FITS files.", 413)
