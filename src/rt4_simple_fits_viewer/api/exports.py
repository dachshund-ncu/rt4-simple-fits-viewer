"""Desktop-compatible scientific tables and download packaging."""

from calendar import monthrange
from csv import writer
from io import BytesIO, StringIO
from math import isfinite
from pathlib import PurePath
from zipfile import ZIP_DEFLATED, ZipFile

from ..datasets import ViewerError
from .desktop import spectral_rms
from .services import POLARIZATIONS, SAMPLE_ARRAYS, native_light_curve, series

RULE = "# ----------------------------------------------\n"
FLUX_FIELDS = tuple(field for pol in POLARIZATIONS for field in (pol, f"{pol}_error"))
MIME_TYPES = {"txt": "text/plain", "csv": "text/csv"}


def filename_label(label):
    return "".join("_" if ord(c) < 32 or c in "/\\" else c for c in label)


def decimal_year(utc):
    date, _, time = utc.partition("T")
    year, month, day = map(int, date.split("-"))
    fields = time.rstrip("Z").split(":") if time else []
    hours, minutes, seconds = (fields + ["0", "0", "0"])[:3]
    # Match the historical desktop convention, including its one-based day.
    leap = year % 4 == 0 and (year % 100 != 0 or year % 400 != 0)
    elapsed = sum((29 if leap else 28) if m == 2 else monthrange(year, m)[1] for m in range(1, month))
    elapsed += day + int(hours) / 24 + int(minutes) / 1440 + float(seconds) / 86400
    return year + elapsed / (366.25 if leap else 365.25)


def field_text(value):
    if isinstance(value, (str, int)):
        return str(value)
    return f"{value:.7f}" if value is not None and isfinite(value) else "nan"


class ExportTable:
    def __init__(self, output, extension, separator, headings, widths, comments, text_headings):
        self.output = output
        self.widths = widths
        self.csv = writer(output, delimiter=separator, lineterminator="\n") if extension == "csv" else None
        if self.csv:
            self.csv.writerow((*headings, *FLUX_FIELDS))
        else:
            output.write(RULE)
            output.writelines(f"# {line}\n" for line in comments)
            output.write("# columns:\n# " + "".join(f"{label:<{width}}" for label, width in text_headings) + "\n")
            output.write(RULE)

    def row(self, values):
        fields = map(field_text, values)
        if self.csv:
            self.csv.writerow(fields)
        else:
            self.output.write("".join(f"{value:>{width}} " for value, width in zip(fields, self.widths)) + "\n")


def flux_fields(samples, errors):
    return (value for pair in zip(samples, errors) for value in pair)


def spectrum_table(dataset, observation_id, averaged, extension, separator, common_width):
    spectrum = dataset.spectrum(observation_id)
    epoch = dataset.observation_index(observation_id) + 1
    frame = spectrum.get_dataframe()
    velocities = frame["Velocity"]
    rms = [spectral_rms(getattr(spectrum, SAMPLE_ARRAYS[pol]), common_width) for pol in POLARIZATIONS]
    if averaged:
        name = f"{filename_label(dataset.export_source_label.replace(' ', ''))}_averaged_over_time_from_{epoch}_to_{epoch}"
        comments = (
            f"averaged over time from epoch {epoch} to {epoch}",
            f"time range (MJD): {spectrum.mjd:.6g} to {spectrum.mjd:.6g}",
            f"time range (ISO): {spectrum.isotime} to {spectrum.isotime}",
        )
    else:
        name = f"{filename_label(PurePath(spectrum.fits_original_fname).stem)}_ascii"
        comments = (
            f"ascii file, spectrum from epoch no. {epoch}",
            f"time (MJD): {spectrum.mjd:.6g}",
            f"time (ISO): {spectrum.isotime}",
        )
    headings = ("channel", "V_lsr (km/s)")
    text_headings = [(label, 13) for label in (
        "channel", "V_lsr (km/s)  ", "I ", "+/- ", "V ", "+/- ", "LHC ", "+/- ", "RHC ", "+/- ",
    )]
    output = StringIO()
    table = ExportTable(output, extension, separator, headings, (12,) * 10, comments, text_headings)
    samples = zip(*(frame[pol] for pol in POLARIZATIONS))
    for channel, (velocity, row) in enumerate(zip(velocities, samples), 1):
        table.row((channel, velocity, *flux_fields(row, rms)))
    return f"{name}.{extension}", output.getvalue()


def light_curve_table(dataset, cube, channel, extension, separator, include_iso, rms):
    axis = cube.get_vel_array()
    if not 1 <= channel <= len(axis):
        raise ViewerError("invalid_channel", f"Choose a channel from 1 to {len(axis)}.", 400)
    velocity = axis[channel - 1]
    frame = native_light_curve(cube, velocity)
    label = filename_label(dataset.export_source_label.replace(" ", ""))
    headings = ["MJD", "year"]
    widths = [15, 13] + [13] * 8
    text_headings = [("MJD  ", 14), ("year ", 17)] + [
        (f"{label} ", 14) for label in ("I", "+/-", "V", "+/-", "LHC", "+/-", "RHC", "+/-")
    ]
    if include_iso:
        headings.insert(0, "time_in_isoformat")
        widths.insert(0, 0)
        text_headings.insert(0, ("time_in_isoformat ", 28))
    comments = (
        f"averaged over velocity from channel {channel} to {channel}",
        f"velocity range: {velocity:.6g} to {velocity:.6g} km/s",
        f"central velocity: {velocity:.6g} km/s",
    )
    output = StringIO()
    table = ExportTable(output, extension, separator, headings, widths, comments, text_headings)
    for spectrum, samples, errors in zip(cube.spectra, frame[list(POLARIZATIONS)].itertuples(index=False, name=None), rms):
        iso = (spectrum.isotime,) if include_iso else ()
        table.row((*iso, spectrum.mjd, decimal_year(spectrum.isotime), *flux_fields(samples, errors)))
    return f"{label}_lc_over_channel_{channel}.{extension}", output.getvalue()


def validate_selection(kind, selection, extension, separator, include_iso):
    if not isinstance(extension, str) or extension not in MIME_TYPES or separator not in (",", ";"):
        raise ViewerError("invalid_export_format", "Choose TXT or CSV and a supported separator.", 400)
    if type(include_iso) is not bool:
        raise ViewerError("invalid_export_format", "Choose whether to include ISO time.", 400)
    if kind not in ("spectrum-preview", "spectrum", "light"):
        raise ViewerError("invalid_export", "Choose a spectrum or light curve export.", 400)
    entry_type = int if kind == "light" else str
    if not isinstance(selection, list) or not selection or any(type(entry) is not entry_type for entry in selection):
        raise ViewerError("invalid_export_selection", "Select an observation or channel to export.", 400)
    ids = list(dict.fromkeys(selection))
    if kind == "spectrum-preview" and len(ids) != 1:
        raise ViewerError("invalid_export_selection", "Select one observation for the spectrum preview.", 400)

    return ids


def scientific_export(dataset, kind, selection, extension, separator=",", include_iso=False):
    """Format the selected observations or channels, independent of plot state."""
    ids = validate_selection(kind, selection, extension, separator, include_iso)
    if kind == "light":
        cube, _ = series(dataset)
        width = min(len(s.velocity_table) for s in cube.spectra)
        rms = [[spectral_rms(getattr(s, SAMPLE_ARRAYS[pol]), width) for pol in POLARIZATIONS] for s in cube.spectra]
        files = (light_curve_table(dataset, cube, channel, extension, separator, include_iso, rms) for channel in ids)
    else:
        width = dataset.common_channel_count
        files = (spectrum_table(dataset, obs, kind == "spectrum-preview", extension, separator, width) for obs in ids)

    if len(ids) == 1:
        name, content = next(files)
        return BytesIO(content.encode()), name, MIME_TYPES[extension]
    contents = BytesIO()
    with ZipFile(contents, "w", compression=ZIP_DEFLATED) as archive:
        names = set()
        for identifier, (name, content) in zip(ids, files):
            if name in names:
                epoch = dataset.observation_index(identifier) + 1
                name = f"epoch_{epoch}/{name}"
            names.add(name)
            archive.writestr(name, content.encode())
    contents.seek(0)
    return contents, "light-curves.zip" if kind == "light" else "spectra.zip", "application/zip"
