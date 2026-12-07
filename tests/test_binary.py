from astropy.io import fits
from ncu_salsa_rt4 import FitsCube, FitsSpectrum
import numpy as np
import pytest

from rt4_simple_fits_viewer import create_app
from rt4_simple_fits_viewer.api.binary import ARRAY_MEDIA_TYPE
from rt4_simple_fits_viewer.resources import MiB

from science_response import decode, read_science
from rt4_simple_fits_viewer.api.desktop import spectral_rms
from rt4_simple_fits_viewer.api.services import SAMPLE_ARRAYS

from test_viewer import SAMPLES, dataset_url, mutation, upload


ARRAYS = {"Accept": ARRAY_MEDIA_TYPE}


@pytest.fixture
def client():
    return create_app(SAMPLES, {"TESTING": True}).test_client()


@pytest.mark.parametrize("pol", ["I", "V", "LHC", "RHC"])
def test_matrix_binary_native_equivalence(client, pol):
    manifest = client.get(dataset_url(client)).json
    with client.get(manifest["dynamic_url"], query_string={"pol": pol}, headers=ARRAYS) as response:
        header = decode(response)
    assert (header["dataset_id"], header["revision"], header["kind"]) == (
        manifest["dataset_id"], manifest["revision"], "dynamic",
    )
    binary = header["data"]
    assert binary["amplitude"].dtype == np.dtype("<f4")
    assert binary["amplitude"].shape == (2048, len(SAMPLES))
    native = [FitsSpectrum(str(path)) for path in SAMPLES]
    samples = [getattr(spectrum, SAMPLE_ARRAYS[pol]) for spectrum in native]
    np.testing.assert_array_equal(binary["velocity"], native[0].velocity_table)
    np.testing.assert_array_equal(binary["mjd"], [spectrum.mjd for spectrum in native])
    np.testing.assert_array_equal(binary["amplitude"], np.column_stack(samples))
    np.testing.assert_array_equal(binary["color_rms"], [spectral_rms(array) for array in samples])
    assert binary["observation_ids"] == [obs["id"] for obs in manifest["observations"]]
    assert binary["dimensions"] == ["velocity", "observation"] and binary["polarization"] == pol
    assert binary["velocity"].dtype == binary["mjd"].dtype == np.dtype("<f8")


def test_spectrum_and_light_binary_native_equivalence(client, tmp_path):
    manifest = client.get(dataset_url(client)).json
    cube = FitsCube(cat_with_source=tmp_path, fits_files=[], strict=True)
    cube.spectra = [FitsSpectrum(str(path)) for path in SAMPLES]
    observation = manifest["observations"][1]
    spectrum = read_science(client, observation["spectrum_url"], headers=ARRAYS)
    frame = cube.spectra[1].get_dataframe()
    np.testing.assert_array_equal(spectrum["velocity"], frame["Velocity"])
    assert spectrum["observation"]["id"] == observation["id"]
    for pol in SAMPLE_ARRAYS:
        np.testing.assert_array_equal(spectrum["amplitude"][pol], frame[pol])

    velocity = spectrum["velocity"][1245]
    with client.get(manifest["light_curve_url"], query_string={"velocity": velocity}, headers=ARRAYS) as response:
        header = decode(response)
    assert header["kind"] == "light"
    actual = header["data"]
    expected = cube.get_light_curve(velocity)
    np.testing.assert_array_equal(actual["mjd"], expected["MJD"])
    assert actual["channel"] == 1246 and actual["selected_velocity"] == velocity
    for pol in SAMPLE_ARRAYS:
        np.testing.assert_array_equal(actual["amplitude"][pol], expected[pol])
        np.testing.assert_array_equal(actual["rms"][pol], expected[f"{pol}_rms"])


def test_float64_fits_keeps_native_precision(tmp_path):
    path = tmp_path / "double.fits"
    delta = 2 ** -36
    with fits.open(SAMPLES[0]) as hdus:
        columns = []
        for column in hdus[1].columns:
            array = np.asarray(hdus[1].data[column.name], dtype=np.float64)
            array[1000] += delta
            columns.append(fits.Column(name=column.name, format="D", unit=column.unit, array=array))
        table = fits.BinTableHDU.from_columns(columns, header=hdus[1].header)
        fits.HDUList([hdus[0], table]).writeto(path)
    client = create_app([path], {"TESTING": True}).test_client()
    manifest = client.get(dataset_url(client)).json
    with client.get(manifest["dynamic_url"], query_string={"pol": "LHC"}, headers=ARRAYS) as response:
        matrix = decode(response)["data"]["amplitude"]
    assert matrix.dtype == np.dtype("<f8")
    assert matrix[1047, 0] != np.float32(matrix[1047, 0])
    with client.get(manifest["observations"][0]["spectrum_url"], headers=ARRAYS) as response:
        np.testing.assert_array_equal(matrix[:, 0], decode(response)["data"]["amplitude"]["LHC"])


def test_binary_reservation_admission_and_response_lifetime():
    app = create_app(SAMPLES * 64, {"TESTING": True, "SCIENCE_CONCURRENCY": 1})
    client, other = app.test_client(), app.test_client()
    with client.get(dataset_url(client)) as response:
        url = response.json["dynamic_url"]
    admission = app.extensions["resources"]
    admission.memory_budget = 10 * MiB
    with client.get(url) as response:
        assert response.status_code == 503
    admission.memory_budget = 20 * MiB
    assert other.get(url, headers=ARRAYS).status_code == 404
    with client.get(url, headers=ARRAYS, buffered=False) as response:
        assert response.status_code == 200
        assert next(iter(response.response)).startswith(b"RT4B")
        assert [ticket.operation for ticket in admission.active] == ["science"]
        assert client.get(url, headers=ARRAYS).status_code == 503
    assert not admission.active
    assert mutation(client, "/close_dataset").status_code == 303
    assert upload(client, SAMPLES[0]).status_code == 303
    assert client.get(url, headers=ARRAYS).status_code == 404
