"""Scientific result contracts. SALSA owns FITS interpretation and calculations."""

from math import isfinite

from ncu_salsa_rt4 import SpectralGridError

from ..datasets import ViewerError
from .desktop import spectral_rms

POLARIZATIONS = ("I", "V", "LHC", "RHC")
SAMPLE_ARRAYS = dict(zip(POLARIZATIONS, ("i_tab", "v_tab", "lhc_tab", "rhc_tab")))
VELOCITY = {"unit": "km/s", "convention": "radio", "reference": "SALSA RT4 VSYS + DOPP_VTO"}
TIME = {"format": "MJD", "scale": "UTC", "unit": "d"}


def values(array):
    return [float(value) if isfinite(value) else None for value in array]


def observation(dataset, observation_id):
    spectrum = dataset.spectrum(observation_id)
    return {
        "id": observation_id, "filename": spectrum.fits_original_fname,
        "mjd": float(spectrum.mjd), "utc": spectrum.isotime, "source": spectrum.sourcename,
    }


def units(spectrum):
    # SALSA 0.2.0 exposes parsed amplitude units only on the spectrum object.
    return spectrum._amplitude_units


def unit_contract(spectrum):
    declared = sorted(units(spectrum))
    return {"unit": declared[0] if len(declared) == 1 else None, "declared": declared}


def spectrum_data(dataset, observation_id):
    spectrum = dataset.spectrum(observation_id)
    frame = spectrum.get_dataframe()
    return {
        "observation": observation(dataset, observation_id),
        "metadata": spectrum.get_header_data(),
        "velocity": values(frame["Velocity"]),
        "amplitude": {pol: values(frame[pol]) for pol in POLARIZATIONS},
        "amplitude_unit": unit_contract(spectrum),
        "warnings": ["FITS amplitude units are undeclared."] if not units(spectrum) else [],
        "axes": {"velocity": VELOCITY},
    }


def series(dataset):
    cube = dataset.cube()
    if len({s.get_header_data()["Molecule"].strip().casefold() for s in cube.spectra}) != 1:
        raise ViewerError("transition_mismatch", "Select observations from the same spectral transition for joint analysis.")
    declared = {units(s) for s in cube.spectra}
    if len(declared) != 1 or any(len(group) > 1 for group in declared):
        raise ViewerError("unit_mismatch", "Joint analysis requires consistent FITS amplitude-unit declarations.")
    warnings = []
    if len({s.sourcename for s in cube.spectra}) > 1:
        warnings.append("FITS OBJECT labels differ across observations. Physical source identity is unverified.")
    if not next(iter(declared)):
        warnings.append("FITS amplitude units are undeclared for this series.")
    return cube, warnings


def shared_result(dataset, cube, warnings):
    return {
        "axes": {"velocity": VELOCITY, "time": TIME},
        "amplitude_unit": unit_contract(cube.spectra[0]),
        "observation_ids": list(dataset.observation_ids),
        "mjd": values(cube.get_mjd_array()),
        "warnings": warnings,
    }


def matrix_data(dataset, polarization):
    if polarization not in POLARIZATIONS:
        raise ViewerError("invalid_polarization", "Choose I, V, LHC or RHC.", 400)
    cube, warnings = series(dataset)
    try:
        matrix = cube.get2_ddata_array(pol=polarization)
    except SpectralGridError:
        raise ViewerError("incompatible_grid", "The FITS spectral grids differ. Open individual spectra or load a compatible series.") from None
    return {
        **shared_result(dataset, cube, warnings),
        "polarization": polarization, "velocity": values(cube.get_vel_array()),
        "amplitude": [values(row) for row in matrix],
        "color_rms": [spectral_rms(getattr(s, SAMPLE_ARRAYS[polarization])) for s in cube.spectra],
        "color_rms_method": "RT4SV++ default RMS windows, full spectrum",
        "dimensions": ["velocity", "observation"],
    }


def native_light_curve(cube, velocity):
    try:
        return cube.get_light_curve(velocity)
    except SpectralGridError:
        raise ViewerError("incompatible_grid", "The FITS spectral grids differ. Open individual spectra or load a compatible series.") from None


def light_curve_data(dataset, velocity):
    if not isfinite(velocity):
        raise ViewerError("invalid_velocity", "Enter a finite velocity in km/s.", 400)
    cube, warnings = series(dataset)
    axis = cube.get_vel_array()
    if not axis[0] <= velocity <= axis[-1]:
        raise ViewerError("velocity_out_of_range", f"Select a velocity from {axis[0]:.6g} to {axis[-1]:.6g} km/s.")
    frame = native_light_curve(cube, velocity)
    # SALSA returns the samples without reporting the nearest channel index.
    channel = int(abs(axis - velocity).argmin())
    return {
        **shared_result(dataset, cube, warnings),
        "requested_velocity": velocity,
        "selected_velocity": float(axis[channel]),
        "channel": channel + 1,
        "amplitude": {pol: values(frame[pol]) for pol in POLARIZATIONS},
        "rms": {pol: values(frame[f"{pol}_rms"]) for pol in POLARIZATIONS},
        "rms_method": "SALSA full-spectrum fixed edge windows",
    }
