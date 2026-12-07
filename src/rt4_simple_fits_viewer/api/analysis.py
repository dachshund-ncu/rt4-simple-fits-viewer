"""Range-based scientific workflows over the admitted SALSA spectra."""

from math import hypot, isfinite

from ncu_salsa_rt4 import SpectralGridError
import numpy as np

from ..datasets import ViewerError
from .desktop import spectral_rms
from .services import POLARIZATIONS, SAMPLE_ARRAYS, TIME, VELOCITY, observation, series, unit_contract


DESKTOP_RMS = "RT4SV++ default RMS windows, full spectrum"


def epoch_slice(dataset, first, last):
    if not first or not last:
        raise ViewerError("invalid_epochs", "Specify the first and last observation IDs.", 400)
    start = dataset.observation_index(first)
    stop = dataset.observation_index(last) + 1
    if start >= stop:
        raise ViewerError("invalid_epochs", "The first epoch must precede or equal the last epoch.", 400)
    return start, stop


def epoch_range(dataset, start, stop):
    return {
        "first": observation(dataset, dataset.observation_ids[start]),
        "last": observation(dataset, dataset.observation_ids[stop - 1]),
        "first_epoch": start + 1, "last_epoch": stop,
    }


def average_estimate(width, count):
    # SALSA retains all observations and constructs a typed stack for one polarization at a time.
    return width * (8 * count + 128) + count * 512


def averaged_spectrum(dataset, start, stop):
    cube, warnings = series(dataset, start, stop)
    try:
        frame = cube.get_mean_spectrum()
    except SpectralGridError:
        raise ViewerError("incompatible_grid", "Averaging requires compatible FITS spectral grids.") from None
    count = stop - start
    errors = {}
    for pol in POLARIZATIONS:
        values = [spectral_rms(getattr(spectrum, SAMPLE_ARRAYS[pol])) for spectrum in cube.spectra]
        if all(value is not None and isfinite(value) for value in values):
            error = hypot(*(value / count for value in values))
        else:
            error = np.nan
        errors[pol] = np.asarray([error], dtype=np.float64)
    return {
        "operation": "mean spectrum",
        "epoch_range": epoch_range(dataset, start, stop),
        "observation_ids": list(dataset.observation_ids[start:stop]),
        "weighting": "equal observation weights",
        "rms_method": f"{DESKTOP_RMS}, independent observation noise propagated through the mean",
        "velocity": frame["Velocity"].to_numpy(),
        "amplitude": {pol: frame[pol].to_numpy() for pol in POLARIZATIONS},
        "rms": errors,
        "amplitude_unit": unit_contract(cube.spectra[0]),
        "warnings": warnings,
        "axes": {"velocity": VELOCITY},
    }


def rms_columns(spectra):
    return {
        pol: np.fromiter((spectral_rms(getattr(spectrum, field)) for spectrum in spectra),
                         dtype=np.float64, count=len(spectra))
        for pol, field in SAMPLE_ARRAYS.items()
    }


def diagnostic_estimate(count):
    # Include arrays and the JSON observation ID and unit directories.
    return count * 768


def diagnostic_data(dataset, start, stop):
    cube = dataset.cube(start, stop)
    spectra = cube.spectra
    declarations = [unit_contract(spectrum) for spectrum in spectra]
    distinct = {tuple(unit["declared"]) for unit in declarations}
    mixed = len(distinct) > 1 or any(len(group) > 1 for group in distinct)
    warnings = []
    if mixed:
        warnings.append("RMS values use mixed FITS amplitude units. Each observation retains its own units.")
    elif not declarations[0]["unit"]:
        warnings.append("FITS amplitude units are undeclared.")
    temperature = np.fromiter((spectrum.tsys for spectrum in spectra), dtype=np.float64, count=len(spectra))
    temperature[~np.isfinite(temperature) | (temperature <= 0)] = np.nan
    return {
        "operation": "observation diagnostics",
        "epoch_range": epoch_range(dataset, start, stop),
        "observation_ids": list(dataset.observation_ids[start:stop]),
        "mjd": cube.get_mjd_array(),
        "rms": rms_columns(spectra),
        "rms_method": DESKTOP_RMS,
        "tsys": temperature,
        "tsys_method": "SALSA FITS system temperature from TSYS1/TSYS2 or TSYS",
        "amplitude_unit": declarations[0] if not mixed else {"unit": None, "declared": []},
        "mixed_units": mixed,
        "observation_units": declarations if mixed else None,
        "warnings": warnings,
        "axes": {"time": TIME, "tsys": {"unit": "K"}},
    }


def integration_estimate(width, count):
    # One spectrum's selected arrays and weights at a time, then the per-epoch result and provenance.
    return width * 96 + count * 896


def integrated_light_curve(dataset, start, stop, lower, upper):
    if type(lower) is not int or type(upper) is not int or lower < 1 or upper - lower < 3:
        raise ViewerError("invalid_integration", "Choose channel bounds with at least two channels strictly between them.", 400)
    cube, warnings = series(dataset, start, stop)
    if upper > min(len(spectrum.velocity_table) for spectrum in cube.spectra):
        raise ViewerError("invalid_integration", "Integration bounds must exist in every selected observation.", 400)
    try:
        # The pinned integration API works on each native grid. Validate comparability first.
        cube._check_channel_compatibility("spectral integration")
    except SpectralGridError:
        raise ViewerError("incompatible_grid", "Integration requires compatible FITS spectral grids.") from None
    table = cube.get_integrated_flux_density(lower, upper)
    count = stop - start
    sampled_spans = np.empty((count, 2), dtype=np.float64)
    weights = np.empty(count, dtype=np.float64)
    for index, spectrum in enumerate(cube.spectra):
        # Translate SALSA's exclusive one-based bounds to the corresponding NumPy slice.
        axis = spectrum.velocity_table[lower:upper - 1]
        sampled_spans[index] = axis[0], axis[-1]
        half_widths = np.diff(axis) / 2
        # The two endpoints have one half-width each, interior samples belong to two trapezoids.
        weights[index] = hypot(half_widths[0], half_widths[-1], np.linalg.norm(half_widths[:-1] + half_widths[1:]))
    axis = cube.get_vel_array()
    amplitude = unit_contract(cube.spectra[0])
    return {
        "operation": "spectral integration",
        "epoch_range": epoch_range(dataset, start, stop),
        "observation_ids": list(dataset.observation_ids[start:stop]),
        "channel_bounds": [lower, upper],
        "channel_bounds_convention": "exclusive one-based channel numbers",
        "sampled_channels": [lower + 1, upper - 1],
        "velocity_bounds": [float(axis[lower - 1]), float(axis[upper - 1])],
        "velocity_start": sampled_spans[:, 0],
        "velocity_end": sampled_spans[:, 1],
        "integration_method": "SALSA trapezoidal integration on each observation's native radio velocity grid",
        "rms_method": f"{DESKTOP_RMS}, independent sample noise propagated through trapezoid weights",
        "mjd": table[:, 0],
        "amplitude": {pol: table[:, i] for i, pol in enumerate(POLARIZATIONS, 1)},
        "rms": {pol: values * weights for pol, values in rms_columns(cube.spectra).items()},
        "amplitude_unit": amplitude,
        "integrated_unit": f'{amplitude["unit"]} km/s' if amplitude["unit"] else None,
        "warnings": warnings,
        "axes": {"time": TIME, "velocity": VELOCITY},
    }
