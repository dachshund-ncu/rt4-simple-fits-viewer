"""Desktop-compatible scientific tables and download packaging."""

from calendar import monthrange
from csv import writer
from io import BytesIO, StringIO
from math import isfinite
from pathlib import PurePath
from zipfile import ZIP_DEFLATED, ZipFile

from ..datasets import ViewerError
from .analysis import (average_estimate, averaged_spectrum, diagnostic_data, diagnostic_estimate, epoch_slice,
                       integrated_light_curve, integration_estimate)
from .desktop import spectral_rms
from .services import POLARIZATIONS, SAMPLE_ARRAYS, native_light_curve, series

RULE = "# ----------------------------------------------\n"
FLUX_FIELDS = tuple(field for pol in POLARIZATIONS for field in (pol, f"{pol}_error"))
MIME_TYPES = {"txt": "text/plain", "csv": "text/csv"}
EXPORT_KINDS = ("spectrum-preview", "spectrum", "light", "average", "rms", "tsys", "diagnostics", "integrated")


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
    def __init__(self, output, extension, separator, headings, widths, comments, text_headings, flux_columns=FLUX_FIELDS):
        self.output = output
        self.widths = widths
        self.csv = writer(output, delimiter=separator, lineterminator="\n") if extension == "csv" else None
        if self.csv:
            self.csv.writerow((*headings, *flux_columns))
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
    return spectrum_rows(name, comments, velocities, frame, rms, extension, separator)


def spectrum_rows(name, comments, velocities, amplitude, rms, extension, separator):
    headings = ("channel", "V_lsr (km/s)")
    text_headings = [(label, 13) for label in (
        "channel", "V_lsr (km/s)  ", "I ", "+/- ", "V ", "+/- ", "LHC ", "+/- ", "RHC ", "+/- ",
    )]
    output = StringIO()
    table = ExportTable(output, extension, separator, headings, (12,) * 10, comments, text_headings)
    samples = zip(*(amplitude[pol] for pol in POLARIZATIONS))
    for channel, (velocity, row) in enumerate(zip(velocities, samples), 1):
        table.row((channel, velocity, *flux_fields(row, rms)))
    return f"{name}.{extension}", output.getvalue()


def average_table(dataset, start, stop, extension, separator):
    result = averaged_spectrum(dataset, start, stop)
    first, last = result["epoch_range"]["first"], result["epoch_range"]["last"]
    prefix = filename_label(dataset.export_source_label.replace(" ", ""))
    name = f"{prefix}_averaged_over_time_from_{start + 1}_to_{stop}"
    comments = (
        f"averaged over time from epoch {start + 1} to {stop}",
        f"time range (MJD): {first['mjd']:.6g} to {last['mjd']:.6g}",
        f"time range (ISO): {first['utc']} to {last['utc']}",
    )
    rms = [result["rms"][pol][0] for pol in POLARIZATIONS]
    return spectrum_rows(name, comments, result["velocity"], result["amplitude"], rms, extension, separator)


def time_table(output, extension, separator, include_iso, comments):
    headings = ["MJD", "year"]
    widths = [15, 13] + [13] * 8
    text_headings = [("MJD  ", 14), ("year ", 17)] + [
        (f"{label} ", 14) for label in ("I", "+/-", "V", "+/-", "LHC", "+/-", "RHC", "+/-")
    ]
    if include_iso:
        headings.insert(0, "time_in_isoformat")
        widths.insert(0, 0)
        text_headings.insert(0, ("time_in_isoformat ", 28))
    return ExportTable(output, extension, separator, headings, widths, comments, text_headings)


def light_curve_table(dataset, cube, channel, extension, separator, include_iso, rms):
    axis = cube.get_vel_array()
    if not 1 <= channel <= len(axis):
        raise ViewerError("invalid_channel", f"Choose a channel from 1 to {len(axis)}.", 400)
    velocity = axis[channel - 1]
    frame = native_light_curve(cube, velocity)
    label = filename_label(dataset.export_source_label.replace(" ", ""))
    comments = (
        f"averaged over velocity from channel {channel} to {channel}",
        f"velocity range: {velocity:.6g} to {velocity:.6g} km/s",
        f"central velocity: {velocity:.6g} km/s",
    )
    output = StringIO()
    table = time_table(output, extension, separator, include_iso, comments)
    for spectrum, samples, errors in zip(cube.spectra, frame[list(POLARIZATIONS)].itertuples(index=False, name=None), rms):
        iso = (spectrum.isotime,) if include_iso else ()
        table.row((*iso, spectrum.mjd, decimal_year(spectrum.isotime), *flux_fields(samples, errors)))
    return f"{label}_lc_over_channel_{channel}.{extension}", output.getvalue()


def range_suffix(dataset, start, stop):
    return "" if start == 0 and stop == len(dataset.observation_ids) else f"_epochs_{start + 1}_to_{stop}"


def integrated_table(dataset, start, stop, lower, upper, extension, separator, include_iso):
    result = integrated_light_curve(dataset, start, stop, lower, upper)
    first, last = result["sampled_channels"]
    prefix = filename_label(dataset.export_source_label.replace(" ", ""))
    name = f"{prefix}_integrated_from_{first}_to_{last}{range_suffix(dataset, start, stop)}"
    comments = (
        f"integrated from channel {first} to {last}",
        f"velocity range: {result['velocity_start'][0]:.6g} to {result['velocity_end'][0]:.6g} km/s (first epoch)",
        f"SALSA exclusive channel bounds: {lower} to {upper}",
        f"epochs: {start + 1} to {stop}",
        f"integrated intensity unit: {result['integrated_unit'] or 'undeclared amplitude unit × km/s'}",
    )
    output = StringIO()
    table = time_table(output, extension, separator, include_iso, comments)
    samples = zip(*(result["amplitude"][pol] for pol in POLARIZATIONS))
    errors = zip(*(result["rms"][pol] for pol in POLARIZATIONS))
    for spectrum, row, rms in zip(dataset._spectra[start:stop], samples, errors):
        iso = (spectrum.isotime,) if include_iso else ()
        table.row((*iso, spectrum.mjd, decimal_year(spectrum.isotime), *flux_fields(row, rms)))
    return f"{name}.{extension}", output.getvalue()


def diagnostic_table(dataset, start, stop, result, kind, extension, separator, include_iso):
    prefix = filename_label(dataset.export_source_label.replace(" ", ""))
    label = "Tsys" if kind == "tsys" else "RMS"
    headings = ["MJD"] + ([label] if kind == "tsys" else [f"RMS_{pol}" for pol in POLARIZATIONS])
    text_headings = [(heading.replace("_", " ") + " ", 13) for heading in headings]
    widths = [13] * len(headings)
    if include_iso:
        headings.insert(0, "time_in_isoformat")
        widths.insert(0, 0)
        text_headings.insert(0, ("time_in_isoformat ", 28))
    columns = [result["tsys"]] if kind == "tsys" else [result["rms"][pol] for pol in POLARIZATIONS]
    if kind == "rms" and result["mixed_units"]:
        headings.append("FITS_amplitude_unit")
        text_headings.append(("FITS amplitude unit ", 24))
        widths.append(24)
        columns.append(["FITS " + ", ".join(unit["declared"]) if unit["declared"] else "undeclared"
                        for unit in result["observation_units"]])
    unit = "K" if kind == "tsys" else (result["amplitude_unit"]["unit"] or
                                     ("per observation" if result["mixed_units"] else "undeclared"))
    output = StringIO()
    table = ExportTable(output, extension, separator, headings, widths,
                        (f"{label} values from source {prefix}", f"epochs: {start + 1} to {stop}", f"unit: {unit}"),
                        text_headings, flux_columns=())
    for spectrum, row in zip(dataset._spectra[start:stop], zip(*columns)):
        iso = (spectrum.isotime,) if include_iso else ()
        table.row((*iso, spectrum.mjd, *row))
    return f"{prefix}_{kind}_vs_time{range_suffix(dataset, start, stop)}.{extension}", output.getvalue()


def validate_selection(kind, selection, extension, separator, include_iso):
    if not isinstance(extension, str) or extension not in MIME_TYPES or separator not in (",", ";"):
        raise ViewerError("invalid_export_format", "Choose TXT or CSV and a supported separator.", 400)
    if type(include_iso) is not bool:
        raise ViewerError("invalid_export_format", "Choose whether to include ISO time.", 400)
    if kind not in EXPORT_KINDS:
        raise ViewerError("invalid_export", "Choose a supported scientific export.", 400)
    if not isinstance(selection, list) or not selection:
        raise ViewerError("invalid_export_selection", "Select one or more scientific results to export.", 400)
    entries = []
    for entry in selection:
        if (kind == "light" and type(entry) is int) or (kind in ("spectrum", "spectrum-preview") and type(entry) is str):
            entries.append(entry)
            continue
        fields = ("first", "last", "lower", "upper") if kind == "integrated" else ("first", "last")
        if (kind in ("light", "spectrum-preview") or not isinstance(entry, dict) or set(entry) != set(fields) or
            any(type(entry[key]) is not str for key in fields[:2]) or
            any(type(entry[key]) is not int for key in fields[2:])):
            raise ViewerError("invalid_export_selection", "Select valid observations and channel bounds.", 400)
        entries.append(tuple(entry[key] for key in fields))
    ids = list(dict.fromkeys(entries))
    if kind == "spectrum-preview" and len(ids) != 1:
        raise ViewerError("invalid_export_selection", "Select one observation for the spectrum preview.", 400)

    return ids


def export_estimate(dataset, kind, ids):
    if kind == "light":
        width = dataset.common_channel_count
        if any(not 1 <= channel <= width for channel in ids):
            raise ViewerError("invalid_channel", f"Choose a channel from 1 to {width}.", 400)
        rows = [len(dataset.observation_ids)] * len(ids)
        compute = 0
    else:
        rows = []
        compute = 0
        for entry in ids:
            if isinstance(entry, str):
                rows.append(len(dataset.spectrum(entry).velocity_table))
                continue
            start, stop = epoch_slice(dataset, *entry[:2])
            count = stop - start
            if kind in ("average", "spectrum"):
                rows.append(dataset.max_channel_count)
                cost = average_estimate(dataset.max_channel_count, count)
            elif kind == "integrated":
                rows.append(count)
                cost = integration_estimate(dataset.max_channel_count, count)
            else:
                rows.extend([count] * (2 if kind == "diagnostics" else 1))
                cost = diagnostic_estimate(count)
            compute = max(compute, cost)
    return compute + (sum(rows) + 4 * max(rows)) * 3320 + len(rows) * 4096


def scientific_export(dataset, kind, selection, extension, separator=",", include_iso=False):
    """Format the selected observations or channels, independent of plot state."""
    ids = validate_selection(kind, selection, extension, separator, include_iso)

    def files():
        if kind == "light":
            cube, _ = series(dataset)
            width = min(len(s.velocity_table) for s in cube.spectra)
            rms = [[spectral_rms(getattr(s, SAMPLE_ARRAYS[pol]), width) for pol in POLARIZATIONS] for s in cube.spectra]
            for channel in ids:
                yield channel, light_curve_table(dataset, cube, channel, extension, separator, include_iso, rms)
            return
        for entry in ids:
            if isinstance(entry, str):
                yield entry, spectrum_table(dataset, entry, kind == "spectrum-preview", extension, separator,
                                            dataset.common_channel_count)
                continue
            start, stop = epoch_slice(dataset, *entry[:2])
            if kind in ("average", "spectrum"):
                yield entry, average_table(dataset, start, stop, extension, separator)
            elif kind == "integrated":
                yield entry, integrated_table(dataset, start, stop, *entry[2:], extension, separator, include_iso)
            else:
                result = diagnostic_data(dataset, start, stop)
                for table in ("rms", "tsys") if kind == "diagnostics" else (kind,):
                    yield entry, diagnostic_table(dataset, start, stop, result, table, extension, separator, include_iso)

    if len(ids) == 1 and kind != "diagnostics":
        _, (name, content) = next(files())
        return BytesIO(content.encode()), name, MIME_TYPES[extension]
    contents = BytesIO()
    with ZipFile(contents, "w", compression=ZIP_DEFLATED) as archive:
        names = set()
        for identifier, (name, content) in files():
            if name in names:
                epoch = dataset.observation_index(identifier) + 1
                name = f"epoch_{epoch}/{name}"
            names.add(name)
            archive.writestr(name, content.encode())
    contents.seek(0)
    archives = {"light": "light-curves", "integrated": "integrated-light-curves",
                "rms": "rms", "tsys": "tsys", "diagnostics": "diagnostics"}
    return contents, f"{archives.get(kind, 'spectra')}.zip", "application/zip"
