"""HTTP boundary for the revision-scoped scientific API."""

from flask import Blueprint, jsonify, request, url_for

from ..datasets import ViewerError
from ..main.routes import current_revision
from .services import light_curve_data, matrix_data, observation, spectrum_data

bp = Blueprint("api", __name__, url_prefix="/api/datasets/<dataset_id>/revisions/<revision>")


@bp.after_request
def no_cache(response):
    response.headers["Cache-Control"] = "no-store"
    return response


@bp.errorhandler(ViewerError)
def viewer_error(error):
    return jsonify(error={"code": error.code, "message": str(error)}), error.status


def owned_dataset(dataset_id, revision):
    active = current_revision()
    if not active or active.dataset.id != dataset_id or active.revision != revision:
        raise ViewerError("dataset_not_found", "Dataset is no longer available in this workspace.", 404)
    return active.dataset


def response(dataset_id, revision, **data):
    return jsonify(dataset_id=dataset_id, revision=revision, **data)


@bp.get("")
def dataset(dataset_id, revision):
    data = owned_dataset(dataset_id, revision)
    links = {"dataset_id": dataset_id, "revision": revision}
    observations = []
    for observation_id in data.observation_ids:
        details = observation(data, observation_id)
        details["spectrum_url"] = url_for("api.spectrum", observation_id=observation_id, **links)
        observations.append(details)
    return response(
        dataset_id, revision, observations=observations,
        dynamic_url=url_for("api.dynamic_spectrum", **links),
        light_curve_url=url_for("api.light_curve", **links),
    )


@bp.get("/observations/<observation_id>")
def spectrum(dataset_id, revision, observation_id):
    return response(dataset_id, revision, **spectrum_data(owned_dataset(dataset_id, revision), observation_id))


@bp.get("/dynamic-spectrum")
def dynamic_spectrum(dataset_id, revision):
    data = owned_dataset(dataset_id, revision)
    return response(dataset_id, revision, **matrix_data(data, request.args.get("pol", "I")))


@bp.get("/light-curve")
def light_curve(dataset_id, revision):
    data = owned_dataset(dataset_id, revision)
    velocity = request.args.get("velocity", type=float)
    if velocity is None:
        raise ViewerError("invalid_velocity", "Enter a finite velocity in km/s.", 400)
    return response(dataset_id, revision, **light_curve_data(data, velocity))
