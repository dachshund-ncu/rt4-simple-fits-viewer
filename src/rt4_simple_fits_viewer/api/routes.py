"""HTTP boundary for the revision-scoped scientific API."""

from io import BytesIO

from flask import Blueprint, current_app, jsonify, request, send_file, url_for
from werkzeug.wsgi import wrap_file

from ..datasets import ViewerError
from ..main.routes import current_revision
from .binary import ARRAY_MEDIA_TYPE, array_packet
from .exports import scientific_export, validate_selection
from .services import POLARIZATIONS, light_curve_data, matrix_data, observation, spectrum_data

bp = Blueprint("api", __name__, url_prefix="/api/datasets/<dataset_id>/revisions/<revision>")
BASE = 256 * 1024


@bp.after_request
def no_cache(response):
    response.headers["Cache-Control"] = "no-store"
    return response


@bp.errorhandler(ViewerError)
def viewer_error(error):
    return jsonify(error={"code": error.code, "message": str(error),
                          "resources": getattr(error, "details", None)}), error.status


@bp.errorhandler(MemoryError)
def out_of_memory(_error):
    return viewer_error(ViewerError("operation_memory", "The server ran out of memory generating this result. "
                                   "Close a dataset or use a smaller scientific selection.", 503))


def owned_dataset(dataset_id, revision):
    active = current_revision()
    if not active or active.dataset.id != dataset_id or active.revision != revision:
        raise ViewerError("dataset_not_found", "Dataset is no longer available in this workspace.", 404)
    return active.dataset


class ReservedBody:
    """Hold an active operation until WSGI (or the Waitress channel) closes its body."""

    def __init__(self, stream, reservation):
        self.stream = stream
        self.reservation = reservation

    def read(self, size=-1):
        return self.stream.read(size)

    def seekable(self):
        return True

    def seek(self, offset, whence=0):
        return self.stream.seek(offset, whence)

    def tell(self):
        return self.stream.tell()

    def close(self):
        try:
            self.stream.close()
        finally:
            self.reservation.close()


def reserved_response(operation, memory, make_response):
    ticket = current_app.extensions["resources"].begin(operation, memory=memory)
    try:
        response = make_response(ticket)
        # Serialization and export scratch has gone out of scope. The body is
        # materialized in live usage and the ticket still tracks its lifetime.
        ticket.materialized()
        return response
    except BaseException:
        ticket.close()
        raise


def json_body(ticket, dataset_id, revision, data):
    response = jsonify(dataset_id=dataset_id, revision=revision, **data)
    body = ReservedBody(BytesIO(response.get_data()), ticket)
    response.response = wrap_file(request.environ, body)
    response.direct_passthrough = True
    return response


def science_response(dataset_id, revision, memory, produce):
    return reserved_response("science", memory,
                             lambda ticket: json_body(ticket, dataset_id, revision, produce()))


def array_response(dataset_id, revision, kind, binary_estimate, produce):
    def make_response(ticket):
        packet = array_packet(dataset_id, revision, kind, produce())
        body = ReservedBody(packet, ticket)
        response = current_app.response_class(wrap_file(request.environ, body), mimetype=ARRAY_MEDIA_TYPE,
                                              direct_passthrough=True)
        response.content_length = packet.length
        return response

    return reserved_response("science", binary_estimate, make_response)


@bp.get("")
def dataset(dataset_id, revision):
    data = owned_dataset(dataset_id, revision)
    links = {"dataset_id": dataset_id, "revision": revision}

    def manifest():
        observations = []
        for observation_id in data.observation_ids:
            details = observation(data, observation_id)
            details["spectrum_url"] = url_for("api.spectrum", observation_id=observation_id, **links)
            observations.append(details)
        return dict(observations=observations,
                    dynamic_url=url_for("api.dynamic_spectrum", **links),
                    light_curve_url=url_for("api.light_curve", **links),
                    export_urls={kind: url_for("api.export_data", kind=kind, **links)
                                 for kind in ("spectrum-preview", "spectrum", "light")})

    label_bytes = sum(len(s.fits_original_fname) + len(s.isotime) + len(s.sourcename) for s in data._spectra)
    return science_response(dataset_id, revision, BASE + len(data.observation_ids) * 2048 + label_bytes * 32, manifest)


@bp.get("/observations/<observation_id>")
def spectrum(dataset_id, revision, observation_id):
    data = owned_dataset(dataset_id, revision)
    spectrum = data.spectrum(observation_id)
    width = len(spectrum.velocity_table)
    return array_response(dataset_id, revision, "spectrum", BASE + width * 5 * 8,
                          lambda: spectrum_data(data, observation_id))


@bp.get("/dynamic-spectrum")
def dynamic_spectrum(dataset_id, revision):
    data = owned_dataset(dataset_id, revision)
    pol = request.args.get("pol", "I")
    if pol not in POLARIZATIONS:
        raise ViewerError("invalid_polarization", "Choose I, V, LHC or RHC.", 400)
    width, epochs = data.max_channel_count, len(data.observation_ids)
    # SALSA builds a double matrix. Allow a second buffer for narrowing Float32
    # inputs or changing byte order. Axis checks and the directory are lower order.
    return array_response(dataset_id, revision, "dynamic",
                          BASE + width * epochs * 16 + width * 64 + epochs * 512,
                          lambda: matrix_data(data, pol))


@bp.get("/light-curve")
def light_curve(dataset_id, revision):
    data = owned_dataset(dataset_id, revision)
    velocity = request.args.get("velocity", type=float)
    if velocity is None:
        raise ViewerError("invalid_velocity", "Enter a finite velocity in km/s.", 400)
    epochs = len(data.observation_ids)
    axes = BASE + data.max_channel_count * 64
    # SALSA constructs typed columns and a table. Packing strided columns may copy them.
    return array_response(dataset_id, revision, "light", axes + epochs * 768,
                          lambda: light_curve_data(data, velocity))


@bp.post("/exports/<kind>")
def export_data(dataset_id, revision, kind):
    dataset = owned_dataset(dataset_id, revision)
    request_memory = BASE + 24 * (request.content_length or 0)

    def download(ticket):
        options = request.get_json(silent=True)
        if not isinstance(options, dict):
            raise ViewerError("invalid_export", "Send the export options as JSON.", 400)
        selection, extension, separator, include_iso = (options.get("selection"), options.get("format"),
                                                       options.get("separator", ","), options.get("include_iso", False))
        ids = validate_selection(kind, selection, extension, separator, include_iso)
        if kind == "light":
            width = dataset.common_channel_count
            if any(not 1 <= channel <= width for channel in ids):
                raise ViewerError("invalid_channel", f"Choose a channel from 1 to {width}.", 400)
            largest = len(dataset.observation_ids)
            rows = largest * len(ids)
        else:
            widths = [len(dataset.spectrum(obs).velocity_table) for obs in ids]
            rows, largest = sum(widths), max(widths)
        # Fixed decimal formatting may expand finite doubles. One table is formatted
        # at a time; the final attachment/archive and its directory remain resident.
        ticket.resize(memory=request_memory + (rows + 4 * largest) * 3320 + len(ids) * 4096)
        stream, name, mime = scientific_export(dataset, kind, ids, extension, separator, include_iso)
        body = ReservedBody(stream, ticket)
        try:
            response = send_file(body, mimetype=mime, as_attachment=True, download_name=name, conditional=False)
            response.content_length = stream.getbuffer().nbytes
            return response
        except BaseException:
            body.close()
            raise

    return reserved_response("export", request_memory, download)
