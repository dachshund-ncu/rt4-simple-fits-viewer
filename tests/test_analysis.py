from csv import reader
from io import BytesIO, StringIO
from math import hypot
from zipfile import ZipFile

from astropy.io import fits
from ncu_salsa_rt4 import FitsCube, FitsSpectrum
import numpy as np

from rt4_simple_fits_viewer import create_app
from rt4_simple_fits_viewer.api.desktop import spectral_rms
from rt4_simple_fits_viewer.api.services import SAMPLE_ARRAYS
from science_response import decode
from test_viewer import SAMPLES, amended, dataset_url, upload


def manifest(client):
    with client.get(dataset_url(client)) as response:
        return response.json


def bounds(dataset, start, end):
    observations = dataset["observations"]
    return {"first": observations[start]["id"], "last": observations[end]["id"]}


def test_averages_use_native_salsa_and_desktop_rms(tmp_path):
    client = create_app(SAMPLES, {"TESTING": True}).test_client()
    dataset = manifest(client)
    spectra = [FitsSpectrum(str(path)) for path in SAMPLES]
    for start, end in [(0, 0), (1, 3), (0, 4), (4, 4)]:
        selection = bounds(dataset, start, end)
        with client.get(dataset["average_url"], query_string=selection) as response:
            packet = decode(response)
        assert packet["kind"] == "average"
        assert packet["revision"] == dataset["revision"]
        result = packet["data"]
        assert result["epoch_range"]["first_epoch"] == start + 1
        assert result["epoch_range"]["last_epoch"] == end + 1
        assert result["observation_ids"] == [o["id"] for o in dataset["observations"][start:end + 1]]
        cube = FitsCube(str(tmp_path), [], strict=True)
        cube.spectra = spectra[start:end + 1]
        frame = cube.get_mean_spectrum()
        np.testing.assert_array_equal(result["velocity"], frame["Velocity"])
        for pol, field in SAMPLE_ARRAYS.items():
            np.testing.assert_array_equal(result["amplitude"][pol], frame[pol])
            expected = hypot(*(spectral_rms(getattr(s, field)) for s in cube.spectra)) / len(cube.spectra)
            np.testing.assert_allclose(result["rms"][pol], [expected], rtol=2e-15)


def test_epoch_ranges_preserve_duplicate_identity_and_validate_ownership(tmp_path):
    app = create_app(config={"TESTING": True})
    client = app.test_client()
    duplicate = amended(tmp_path)
    incompatible = amended(tmp_path, name="other-grid.fits", DOPP_VTO=2.0)
    assert upload(client, SAMPLES[0], duplicate, incompatible).status_code == 303
    dataset = manifest(client)
    url = dataset["average_url"]
    assert len({obs["mjd"] for obs in dataset["observations"]}) == 1
    assert client.get(url).status_code == 400
    assert client.get(url, query_string=bounds(dataset, 2, 0)).status_code == 400
    assert client.get(url, query_string=bounds(dataset, 0, 2)).status_code == 422
    for index in range(3):
        query = bounds(dataset, index, index)
        with client.get(url, query_string=query) as response:
            assert decode(response)["data"]["observation_ids"] == [query["first"]]
    assert app.test_client().get(url, query_string=bounds(dataset, 0, 0)).status_code == 404
    assert upload(client, SAMPLES[0]).status_code == 303
    assert client.get(url, query_string=bounds(dataset, 0, 0)).status_code == 404


def test_diagnostics_keep_native_noise_and_temperature_provenance(tmp_path):
    client = create_app(config={"TESTING": True}).test_client()
    missing = tmp_path / "missing-tsys.fits"
    with fits.open(SAMPLES[0]) as hdus:
        for key in ("TSYS", "TSYS1", "TSYS2"):
            hdus[1].header.remove(key, ignore_missing=True)
        hdus.writeto(missing)
    dual = amended(tmp_path, name="dual.fits", TSYS1=40, TSYS2=60, TSYS=100)
    scalar = amended(tmp_path, name="scalar.fits", TSYS1=30, TSYS2=50, TSYS=105)
    with fits.open(scalar, mode="update") as hdus:
        del hdus[1].header["TSYS2"]
    invalid = amended(tmp_path, name="invalid-tsys.fits", TSYS1=-10, TSYS2=-20)
    assert upload(client, missing, dual, scalar, invalid).status_code == 303
    dataset = manifest(client)
    with client.get(dataset["diagnostics_url"], query_string=bounds(dataset, 0, 3)) as response:
        packet = decode(response)
    result = packet["data"]
    assert packet["kind"] == "diagnostics"
    assert result["axes"]["tsys"]["unit"] == "K"
    assert result["axes"]["time"]["scale"] == "UTC"
    assert len(set(result["mjd"])) == 1
    expected_tsys = {"dual.fits": 50, "scalar.fits": 105, "missing-tsys.fits": np.nan, "invalid-tsys.fits": np.nan}
    np.testing.assert_array_equal(result["tsys"], [expected_tsys[obs["filename"]] for obs in dataset["observations"]])
    assert result["observation_ids"] == [obs["id"] for obs in dataset["observations"]]
    original = FitsSpectrum(str(SAMPLES[0]))
    for pol, field in SAMPLE_ARRAYS.items():
        np.testing.assert_array_equal(result["rms"][pol], [spectral_rms(getattr(original, field))] * 4)


def test_integration_matches_salsa_and_uses_native_trapezoid_weights(tmp_path):
    client = create_app(SAMPLES, {"TESTING": True}).test_client()
    dataset = manifest(client)
    cube = FitsCube(str(tmp_path), [], strict=True)
    cube.spectra = [FitsSpectrum(str(path)) for path in SAMPLES[1:4]]
    for lower, upper in [(1, 2048), (1243, 1246), (1205, 1252)]:
        query = dict(bounds(dataset, 1, 3), lower=lower, upper=upper)
        with client.get(dataset["integration_url"], query_string=query) as response:
            packet = decode(response)
        result = packet["data"]
        assert packet["kind"] == "integrated"
        assert result["sampled_channels"] == [lower + 1, upper - 1]
        assert result["channel_bounds"] == [lower, upper]
        expected = cube.get_integrated_flux_density(lower, upper, df=True)
        np.testing.assert_array_equal(result["mjd"], expected["MJD"])
        for pol, field in SAMPLE_ARRAYS.items():
            np.testing.assert_array_equal(result["amplitude"][pol], expected[pol])
            for i, spectrum in enumerate(cube.spectra):
                axis = spectrum.velocity_table[lower:upper - 1]
                dx = np.diff(axis)
                weights = (np.r_[0, dx] + np.r_[dx, 0]) / 2
                assert result["velocity_start"][i] == axis[0]
                assert result["velocity_end"][i] == axis[-1]
                np.testing.assert_allclose(result["rms"][pol][i],
                                           spectral_rms(getattr(spectrum, field)) * np.sqrt(sum(weights ** 2)))
    for lower, upper in [(0, 40), (10, 10), (40, 30), (10, 12), (10, 2049)]:
        query = dict(bounds(dataset, 0, 0), lower=lower, upper=upper)
        assert client.get(dataset["integration_url"], query_string=query).status_code == 400


def test_float64_integration_keeps_negative_flux_and_reports_units(tmp_path):
    output = tmp_path / "constant.fits"
    flux = [-1.25, -2.75]
    with fits.open(SAMPLES[0]) as hdus:
        columns = [fits.Column(name=column.name, format="D", unit="Jy", array=np.full(len(hdus[1].data), value))
                   for column, value in zip(hdus[1].columns, flux)]
        table = fits.BinTableHDU.from_columns(columns, header=hdus[1].header)
        fits.HDUList([hdus[0], table]).writeto(output)
    app = create_app([output], {"TESTING": True})
    client = app.test_client()
    dataset = manifest(client)
    query = dict(bounds(dataset, 0, 0), lower=100, upper=104)
    with client.get(dataset["integration_url"], query_string=query) as response:
        result = decode(response)["data"]
    width = result["velocity_end"][0] - result["velocity_start"][0]
    assert result["integrated_unit"] == "Jy km/s"
    assert result["amplitude"]["I"].dtype == np.dtype("<f8")
    for pol, value in [("I", -2), ("V", -0.75), ("LHC", -1.25), ("RHC", -2.75)]:
        np.testing.assert_allclose(result["amplitude"][pol], [value * width])
    with client.get(dataset["average_url"], query_string=bounds(dataset, 0, 0)) as response:
        mean = decode(response)["data"]
    assert mean["amplitude"]["I"].dtype == np.dtype("<f8")
    assert mean["amplitude"]["I"][100] == -2
    assert app.test_client().get(dataset["integration_url"], query_string=query).status_code == 404


def test_new_exports_retain_selection_values_and_desktop_layout():
    app = create_app(SAMPLES, {"TESTING": True})
    client = app.test_client()
    dataset = manifest(client)
    span = bounds(dataset, 1, 3)

    def download(kind, selection, extension="csv", include_iso=False):
        response = client.post(dataset["export_urls"][kind],
                               json=dict(selection=selection, format=extension, separator=";", include_iso=include_iso))
        assert response.status_code == 200
        content = response.data
        filename = response.headers["Content-Disposition"]
        response.close()
        return filename, content

    name, averaged = download("average", [span])
    assert name.endswith("cepa_averaged_over_time_from_2_to_4.csv")
    rows = list(reader(StringIO(averaged.decode()), delimiter=";"))
    assert len(rows) == 2049 and rows[0][:4] == ["channel", "V_lsr (km/s)", "I", "I_error"]
    with client.get(dataset["average_url"], query_string=span) as response:
        native = decode(response)["data"]
    assert rows[1246][1:4] == [f'{native["velocity"][1245]:.7f}', f'{native["amplitude"]["I"][1245]:.7f}',
                              f'{native["rms"]["I"][0]:.7f}']
    first = dataset["observations"][0]
    name, mixed = download("spectrum", [span, first["id"], span])
    assert name.endswith("spectra.zip")
    with ZipFile(BytesIO(mixed)) as archive:
        names = archive.namelist()
        assert names == ["cepa_averaged_over_time_from_2_to_4.csv", f"{SAMPLES[0].stem}_ascii.csv"]
        assert archive.read(names[0]) == averaged

    name, diagnostics = download("diagnostics", [span], include_iso=True)
    assert name.endswith("diagnostics.zip")
    with ZipFile(BytesIO(diagnostics)) as archive:
        assert archive.namelist() == ["cepa_rms_vs_time_epochs_2_to_4.csv", "cepa_tsys_vs_time_epochs_2_to_4.csv"]
        rms, tsys = (archive.read(name).decode().splitlines() for name in archive.namelist())
        assert rms[0] == "time_in_isoformat;MJD;RMS_I;RMS_V;RMS_LHC;RMS_RHC"
        assert tsys[0] == "time_in_isoformat;MJD;Tsys"
        assert len(rms) == len(tsys) == 4
        assert tsys[1].startswith(dataset["observations"][1]["utc"] + ";")

    integral = dict(span, lower=1205, upper=1252)
    name, text = download("integrated", [integral], "txt", True)
    assert name.endswith("cepa_integrated_from_1206_to_1251_epochs_2_to_4.txt")
    assert b"# SALSA exclusive channel bounds: 1205 to 1252\n" in text
    assert b"# integrated from channel 1206 to 1251\n" in text
    _, csv = download("integrated", [integral], include_iso=True)
    with client.get(dataset["integration_url"], query_string=integral) as response:
        native = decode(response)["data"]
    rows = list(reader(StringIO(csv.decode()), delimiter=";"))
    assert rows[0][:5] == ["time_in_isoformat", "MJD", "year", "I", "I_error"]
    assert rows[1][3:5] == [f'{native["amplitude"]["I"][0]:.7f}', f'{native["rms"]["I"][0]:.7f}']
    options = dict(selection=[integral], format="csv")
    assert app.test_client().post(dataset["export_urls"]["integrated"], json=options).status_code == 404
    app.extensions["resources"].memory_budget = 256 * 1024
    assert client.post(dataset["export_urls"]["integrated"], json=options).status_code == 503
    assert not app.extensions["resources"].active


def test_new_binary_reservations_release_and_reject_stale_revisions():
    app = create_app(SAMPLES, {"TESTING": True, "SCIENCE_CONCURRENCY": 1})
    client, other = app.test_client(), app.test_client()
    dataset = manifest(client)
    span = bounds(dataset, 0, 4)
    operations = (
        (dataset["average_url"], span),
        (dataset["diagnostics_url"], span),
        (dataset["integration_url"], dict(span, lower=1205, upper=1252)),
    )
    admission = app.extensions["resources"]
    for endpoint, query in operations:
        assert other.get(endpoint, query_string=query).status_code == 404
        admission.memory_budget = 1
        assert client.get(endpoint, query_string=query).status_code == 503
        assert not admission.active
        admission.memory_budget = None
        with client.get(endpoint, query_string=query, buffered=False) as response:
            assert response.status_code == 200
            assert next(iter(response.response)).startswith(b"RT4B")
            assert [ticket.operation for ticket in admission.active] == ["science"]
            assert client.get(endpoint, query_string=query).status_code == 503
        assert not admission.active

    assert upload(client, SAMPLES[0]).status_code == 303
    for endpoint, query in operations:
        assert client.get(endpoint, query_string=query).status_code == 404
