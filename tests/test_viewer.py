from csv import reader
from io import BytesIO, StringIO
from pathlib import Path
import re
import sys
import tempfile
from zipfile import ZipFile

from astropy.io import fits
from ncu_salsa_rt4 import FitsSpectrum
import pytest

from rt4_simple_fits_viewer import create_app
from rt4_simple_fits_viewer import workspaces


SAMPLES = sorted((Path(__file__).resolve().parents[1] / "sample_data").glob("*.fits"))


@pytest.fixture
def app():
    return create_app(config={"TESTING": True})


def dataset_url(client):
    page = client.get("/").get_data(as_text=True)
    return re.search(r'data-dataset-url="([^"]*)"', page)[1]


def mutation(client, url, files=(), revision=None, csrf=None):
    if revision is None:
        revision = dataset_url(client).rsplit("/", 1)[-1]
    with client.session_transaction() as session:
        token = session["csrf"] if csrf is None else csrf
    return client.post(url, data={
        "csrf": token,
        "revision": revision,
        "fits_spectral_file": [(BytesIO(payload), name) for name, payload in files],
    })


def upload(client, *paths):
    return mutation(client, "/load_fits_file", [(p.name, p.read_bytes()) for p in paths])


def amended(tmp_path, name="changed.fits", **cards):
    path = tmp_path / name
    with fits.open(SAMPLES[0]) as hdus:
        for key, value in cards.items():
            hdus[1].header[key] = value
        hdus.writeto(path)
    return path


def test_empty_startup_and_local_assets(app):
    client = app.test_client()
    response = client.get("/")
    assert response.status_code == 200
    assert dataset_url(client) == ""
    assert client.get("/", headers={"Host": "unexpected.example"}).status_code == 400
    cookie = response.headers["Set-Cookie"]
    assert "HttpOnly" in cookie and "SameSite=Strict" in cookie
    stylesheet = client.get("/static/css/viewer.css")
    assert stylesheet.status_code == 200 and b"tailwindcss v4.1.18" in stylesheet.data
    assert client.get("/static/scripts/bootstrap.bundle.min.js").status_code == 404
    plotly = client.get("/assets/plotly-6.9.0.js")
    assert plotly.status_code == 200
    assert b"plotly.js v" in plotly.data[:200]
    assert b"cdn.plot.ly" not in response.data
    assert b"data-max-files" not in response.data
    assert b"data-max-bytes" not in response.data
    assert "barycorrpy" not in sys.modules


def test_cli_inputs_are_sorted_and_ignore_cwd_flags(tmp_path, monkeypatch):
    (tmp_path / "flagged_obs.dat").write_text(SAMPLES[0].name)
    monkeypatch.chdir(tmp_path)
    app = create_app(list(reversed(SAMPLES)), {"TESTING": True})
    client = app.test_client()
    details = client.get(dataset_url(client)).json
    assert [item["filename"] for item in details["observations"]] == [p.name for p in SAMPLES]
    assert str(SAMPLES[0].parent) not in str(details)
    assert mutation(client, "/close_dataset").status_code == 303
    assert dataset_url(client) == ""


def test_science_matches_salsa_and_uses_explicit_units(app):
    client = app.test_client()
    assert upload(client, *SAMPLES).status_code == 303
    url = dataset_url(client)
    dataset = client.get(url).json
    first = client.get(dataset["observations"][0]["spectrum_url"]).json
    expected = FitsSpectrum(str(SAMPLES[0]))
    assert first["dataset_id"] == dataset["dataset_id"]
    assert first["revision"] == dataset["revision"]
    assert first["amplitude"]["LHC"] == expected.lhc_tab.tolist()
    assert first["velocity"] == expected.velocity_table.tolist()
    assert first["amplitude_unit"] == {"unit": None, "declared": []}
    assert first["warnings"]

    matrix = client.get(dataset["dynamic_url"], query_string={"pol": "V"}).json
    assert matrix["dimensions"] == ["velocity", "observation"]
    assert matrix["observation_ids"] == [item["id"] for item in dataset["observations"]]
    assert [row[0] for row in matrix["amplitude"]] == expected.v_tab.tolist()
    assert matrix["axes"]["time"]["scale"] == "UTC"
    assert matrix["axes"]["velocity"]["convention"] == "radio"

    index = 537
    velocity = first["velocity"][index]
    light = client.get(dataset["light_curve_url"], query_string={"velocity": velocity}).json
    assert light["selected_velocity"] == velocity
    assert light["channel"] == index + 1
    assert light["amplitude"]["V"] == matrix["amplitude"][index]
    assert light["rms"]["I"][0] == expected.rmsIhc
    assert light["observation_ids"] == matrix["observation_ids"]


EXPORT_FLUX_COLUMNS = ["I", "I_error", "V", "V_error", "LHC", "LHC_error", "RHC", "RHC_error"]


def test_desktop_export_tables_keep_salsa_samples(app):
    client = app.test_client()
    assert upload(client, *SAMPLES).status_code == 303
    dataset = client.get(dataset_url(client)).json
    item = dataset["observations"][1]
    science = client.get(item["spectrum_url"]).json
    channel = 1246

    def download(kind, selection, extension, **options):
        response = client.post(dataset["export_urls"][kind],
                               json={"selection": selection, "format": extension, **options})
        assert response.status_code == 200
        assert response.headers["Cache-Control"] == "no-store"
        return response

    txt = download("spectrum-preview", [item["id"]], "txt")
    assert txt.mimetype == "text/plain"
    assert txt.headers["Content-Disposition"] == "attachment; filename=cepa_averaged_over_time_from_2_to_2.txt"
    lines = txt.get_data(as_text=True).splitlines()
    assert lines[:5] == [
        "# ----------------------------------------------", "# averaged over time from epoch 2 to 2",
        "# time range (MJD): 59341.9 to 59341.9",
        "# time range (ISO): 2021-05-07T21:21:02 to 2021-05-07T21:21:02", "# columns:",
    ]
    assert len(lines) == 7 + len(science["velocity"])
    row = lines[7 + channel - 1].split()
    assert row[:2] == [str(channel), f'{science["velocity"][channel - 1]:.7f}']
    assert row[2::2] == [f'{science["amplitude"][pol][channel - 1]:.7f}' for pol in ("I", "V", "LHC", "RHC")]
    assert row[3::2] == ["0.2172871", "0.2235451", "0.2594278", "0.3564679"]
    assert lines[7].split()[2::2] == ["0.0000000"] * 4

    csv = download("spectrum", [item["id"]], "csv", separator=";")
    assert csv.mimetype == "text/csv"
    assert csv.headers["Content-Disposition"] == f"attachment; filename={SAMPLES[1].stem}_ascii.csv"
    rows = list(reader(StringIO(csv.get_data(as_text=True)), delimiter=";"))
    assert rows[0] == ["channel", "V_lsr (km/s)", *EXPORT_FLUX_COLUMNS]
    assert rows[channel] == row
    assert rows[-1][0] == str(len(science["velocity"]))

    light = download("light", [channel], "csv", include_iso=True)
    assert light.headers["Content-Disposition"] == f"attachment; filename=cepa_lc_over_channel_{channel}.csv"
    rows = list(reader(StringIO(light.get_data(as_text=True))))
    assert rows[0] == ["time_in_isoformat", "MJD", "year", *EXPORT_FLUX_COLUMNS]
    assert rows[2] == [item["utc"], f'{item["mjd"]:.7f}', "2021.3501427", *row[2:]]
    assert [entry[0] for entry in rows[1:]] == [obs["utc"] for obs in dataset["observations"]]
    assert download("light", [channel], "txt").get_data(as_text=True).splitlines()[2] == (
        f'# velocity range: {science["velocity"][channel - 1]:.6g} to {science["velocity"][channel - 1]:.6g} km/s'
    )
    matrix = client.get(dataset["dynamic_url"]).json
    assert f'{matrix["color_rms"][1]:.7f}' == row[3]


def test_export_collections_validate_revision_and_selection(app, tmp_path):
    client, other = app.test_client(), app.test_client()
    duplicate = amended(tmp_path, name=SAMPLES[0].name)
    assert upload(client, SAMPLES[0], duplicate).status_code == 303
    dataset = client.get(dataset_url(client)).json
    first, second = [entry["id"] for entry in dataset["observations"]]
    url = dataset["export_urls"]["spectrum"]
    options = {"format": "txt", "selection": [second, first, second]}
    response = client.post(url, json=options)
    assert response.status_code == 200
    assert response.mimetype == "application/zip"
    assert response.headers["Content-Disposition"] == "attachment; filename=spectra.zip"
    with ZipFile(BytesIO(response.data)) as archive:
        name = f"{SAMPLES[0].stem}_ascii.txt"
        assert archive.namelist() == [name, f"epoch_1/{name}"]
        assert b"spectrum from epoch no. 2" in archive.read(name)
        assert b"spectrum from epoch no. 1" in archive.read(f"epoch_1/{name}")

    light = dataset["export_urls"]["light"]
    response = client.post(light, json={"format": "csv", "selection": [2, 1, 2]})
    with ZipFile(BytesIO(response.data)) as archive:
        assert archive.namelist() == ["cepa_lc_over_channel_2.csv", "cepa_lc_over_channel_1.csv"]
        assert len(archive.read(archive.namelist()[0]).splitlines()) == 3

    assert other.post(url, json=options).status_code == 404
    assert client.post(url, json={"format": "txt", "selection": ["unknown"]}).status_code == 404
    assert client.post(url, json={"format": "zip", "selection": [first]}).status_code == 400
    assert client.post(light, json={"format": "txt", "selection": [False]}).status_code == 400
    assert client.post(light, json={"format": "txt", "selection": [2049]}).status_code == 400
    assert upload(client, SAMPLES[0], amended(tmp_path, DOPP_VTO=2.0)).status_code == 303
    assert client.post(url, json=options).status_code == 404
    new_dataset = client.get(dataset_url(client)).json
    result = client.post(new_dataset["export_urls"]["light"], json={"format": "txt", "selection": [1]})
    assert result.status_code == 422 and result.json["error"]["code"] == "incompatible_grid"


def test_independent_clients_replace_close_and_reject_stale_mutations(app):
    first, second = app.test_client(), app.test_client()
    assert upload(first, SAMPLES[0]).status_code == 303
    first_url = dataset_url(first)
    assert dataset_url(second) == ""
    assert second.get(first_url).status_code == 404
    assert upload(second, SAMPLES[1]).status_code == 303
    second_url = dataset_url(second)
    assert first_url != second_url
    assert first.get(second_url).status_code == 404

    assert upload(first, SAMPLES[2]).status_code == 303
    replacement = dataset_url(first)
    assert first.get(first_url).status_code == 404
    assert first.get(replacement).json["observations"][0]["filename"] == SAMPLES[2].name
    assert second.get(second_url).json["observations"][0]["filename"] == SAMPLES[1].name
    assert mutation(first, "/close_dataset", revision=first_url.rsplit("/", 1)[-1]).status_code == 409
    assert mutation(first, "/close_dataset", csrf="wrong").status_code == 403
    assert mutation(first, "/close_dataset").status_code == 303
    assert first.get(replacement).status_code == 404
    assert not dataset_url(first)


def test_failed_replacement_preserves_old_data_and_cleans_scratch(app, tmp_path, monkeypatch):
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    client = app.test_client()
    assert upload(client, SAMPLES[0]).status_code == 303
    url = dataset_url(client)
    response = mutation(client, "/load_fits_file", [
        (SAMPLES[1].name, SAMPLES[1].read_bytes()), ("broken.fits", b"invalid FITS"),
    ])
    assert response.status_code == 422
    assert b"broken.fits could not be read" in response.data
    assert str(tmp_path).encode() not in response.data
    assert dataset_url(client) == url
    assert not list(tmp_path.iterdir())
    assert mutation(client, "/load_fits_file").status_code == 400


@pytest.mark.parametrize(("config", "inputs"), [
    ({"FITS_MAX_FILES": 1}, 2),
    ({"FITS_MAX_BYTES": 1024}, 1),
    ({"FITS_MAX_SAMPLES": 100}, 1),
    ({"MAX_CONTENT_LENGTH": 1024}, 1),
    ({"MAX_FORM_MEMORY_SIZE": 1024}, 1),
    ({"MAX_FORM_PARTS": 2}, 1),
])
def test_load_limits(config, inputs):
    app = create_app(config={"TESTING": True, **config})
    client = app.test_client()
    assert upload(client, *SAMPLES[:inputs]).status_code == 413
    assert not dataset_url(client)


def test_large_local_upload(app, tmp_path):
    client = app.test_client()
    payload = SAMPLES[0].read_bytes()
    paths = [tmp_path / f"observation-{index:04}.fits" for index in range(1025)]
    for path in paths:
        path.write_bytes(payload)

    assert upload(client, *paths).status_code == 303
    url = dataset_url(client)
    observations = client.get(url).json["observations"]
    assert [item["filename"] for item in observations] == [path.name for path in paths]
    assert len({item["id"] for item in observations}) == len(paths)
    assert client.get(observations[-1]["spectrum_url"]).status_code == 200
    assert mutation(client, "/close_dataset").status_code == 303
    assert client.get(url).status_code == 404


def test_local_workspace_does_not_expire(app, monkeypatch):
    now = 100
    monkeypatch.setattr(workspaces, "monotonic", lambda: now)
    client = app.test_client()
    assert upload(client, SAMPLES[0]).status_code == 303
    url = dataset_url(client)
    now += 86_400
    assert dataset_url(client) == url
    assert client.get(url).status_code == 200


def test_capacity_and_lazy_expiration(monkeypatch):
    now = 100
    monkeypatch.setattr(workspaces, "monotonic", lambda: now)
    app = create_app(config={"TESTING": True, "WORKSPACE_TTL": 10, "WORKSPACE_CAPACITY": 1})
    client, second = app.test_client(), app.test_client()
    assert upload(client, SAMPLES[0]).status_code == 303
    old_url = dataset_url(client)
    assert upload(second, SAMPLES[1]).status_code == 503
    now += 11
    assert upload(second, SAMPLES[1]).status_code == 303
    assert client.get(old_url).status_code == 404


@pytest.mark.parametrize(("cards", "code"), [
    ({"DOPP_VTO": 2.0}, "incompatible_grid"),
    ({"MOLECULE": "another-transition"}, "transition_mismatch"),
    ({"BUNIT": "Jy"}, "unit_mismatch"),
])
def test_series_rejection_keeps_individual_spectra(app, tmp_path, cards, code):
    client = app.test_client()
    path = amended(tmp_path, **cards)
    assert upload(client, SAMPLES[0], path).status_code == 303
    manifest = client.get(dataset_url(client)).json
    assert len({item["id"] for item in manifest["observations"]}) == 2
    for target in [manifest["dynamic_url"], manifest["light_curve_url"] + "?velocity=0"]:
        response = client.get(target)
        assert response.status_code == 422
        assert response.json["error"]["code"] == code
    for item in manifest["observations"]:
        assert client.get(item["spectrum_url"]).status_code == 200


def test_validation_and_duplicate_epochs(app, tmp_path):
    client = app.test_client()
    assert upload(client, SAMPLES[0], amended(tmp_path)).status_code == 303
    url = dataset_url(client)
    manifest = client.get(url).json
    matrix = client.get(manifest["dynamic_url"]).json
    assert matrix["mjd"][0] == matrix["mjd"][1]
    assert matrix["observation_ids"][0] != matrix["observation_ids"][1]
    assert client.get(manifest["dynamic_url"] + "?pol=bad").status_code == 400
    for value in ["", "nan", "-inf", "inf", "invalid"]:
        assert client.get(manifest["light_curve_url"] + "?velocity=" + value).status_code == 400
    assert client.get(manifest["light_curve_url"] + "?velocity=100000").status_code == 422
    assert client.get(url + "/observations/unknown").status_code == 404


def test_joint_plots_accept_different_object_labels(app, tmp_path):
    client = app.test_client()
    alias = amended(tmp_path, OBJECT="historical alias")
    assert upload(client, SAMPLES[0], alias).status_code == 303
    dataset = client.get(dataset_url(client)).json
    original = FitsSpectrum(str(SAMPLES[0]))
    observations = dataset["observations"]
    expected_labels = [original.sourcename, "historical alias"]
    assert [item["source"] for item in observations] == expected_labels
    assert [
        client.get(item["spectrum_url"]).json["metadata"]["Source name"] for item in observations
    ] == expected_labels

    matrix_response = client.get(dataset["dynamic_url"])
    velocity = original.velocity_table[1024]
    light_response = client.get(dataset["light_curve_url"], query_string={"velocity": velocity})
    for response in (matrix_response, light_response):
        assert response.status_code == 200
        assert response.json["observation_ids"] == [item["id"] for item in observations]
        assert any("FITS OBJECT labels differ" in warning for warning in response.json["warnings"])
    assert matrix_response.json["velocity"] == original.velocity_table.tolist()
    assert matrix_response.json["amplitude"] == [[value, value] for value in original.i_tab.tolist()]
    assert light_response.json["amplitude"]["I"] == [original.i_tab[1024]] * 2


def test_metadata_is_data_and_form_errors_are_escaped(app, tmp_path):
    client = app.test_client()
    text = "<b>source</b>"
    assert upload(client, amended(tmp_path, OBJECT=text)).status_code == 303
    chart = client.get(dataset_url(client)).json["observations"][0]["spectrum_url"]
    assert client.get(chart).json["metadata"]["Source name"] == text
    assert text.encode() not in client.get("/").data
    error = mutation(client, "/load_fits_file", [("<broken>.fits", b"bad")])
    assert b"<broken>" not in error.data
    assert b"&lt;" in error.data


def test_upload_json_preserves_revision_on_failure(app):
    client = app.test_client()
    client.get("/")
    with client.session_transaction() as session:
        csrf = session["csrf"]
    headers = {"Accept": "application/json"}
    response = client.post("/load_fits_file", headers=headers, data={
        "csrf": csrf, "revision": "",
        "fits_spectral_file": (BytesIO(SAMPLES[0].read_bytes()), SAMPLES[0].name),
    })
    assert response.status_code == 200 and response.json == {"location": "/"}
    url = dataset_url(client)
    revision = url.rsplit("/", 1)[-1]
    response = client.post("/load_fits_file", headers=headers, data={
        "csrf": csrf, "revision": revision,
        "fits_spectral_file": (BytesIO(b"bad"), "invalid.fits"),
    })
    assert response.status_code == 422 and "invalid.fits" in response.json["error"]["message"]
    assert dataset_url(client) == url
