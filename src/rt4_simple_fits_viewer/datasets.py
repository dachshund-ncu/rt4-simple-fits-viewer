"""Load reduced FITS observations without HTTP or workspace state."""

from dataclasses import dataclass
from pathlib import Path, PureWindowsPath
from tempfile import TemporaryDirectory
from uuid import uuid4

from ncu_salsa_rt4 import FitsCube, FitsLoadError, FitsSpectrum


class ViewerError(ValueError):
    def __init__(self, code, message, status=422):
        super().__init__(message)
        self.code = code
        self.status = status


@dataclass(frozen=True)
class Dataset:
    id: str
    observation_ids: tuple[str, ...]
    _spectra: tuple[FitsSpectrum, ...]
    export_source_label: str

    @property
    def common_channel_count(self):
        return min(len(spectrum.velocity_table) for spectrum in self._spectra)

    def cube(self):
        # Load from the already admitted spectra. Never consult flags in cwd.
        with TemporaryDirectory() as catalog:
            cube = FitsCube(cat_with_source=catalog, fits_files=[], strict=True)
        cube.spectra = list(self._spectra)
        return cube

    def spectrum(self, observation_id):
        try:
            index = self.observation_ids.index(observation_id)
        except ValueError:
            raise ViewerError("observation_not_found", "Observation is not in this dataset.", 404) from None
        return self._spectra[index]


def load_dataset(sources, *, max_files=None, max_bytes=None, max_samples=None):
    """Eagerly read trusted Paths or seekable named uploads without retaining input handles."""
    if not sources:
        raise ViewerError("no_files", "Choose one or more reduced RT4 FITS files.", 400)
    if max_files is not None and len(sources) > max_files:
        raise ViewerError("too_many_files", f"Choose at most {max_files} FITS files.", 413)
    total_bytes = total_samples = 0
    spectra = []
    for source in sources:
        local = isinstance(source, Path)
        filename = source.name if local else source.filename.rsplit("/", 1)[-1]
        name = PureWindowsPath(filename).name
        try:
            if max_bytes is not None:
                total_bytes += source.stat().st_size if local else source.stream.seek(0, 2)
                if total_bytes > max_bytes:
                    raise ViewerError("dataset_too_large", "The FITS files exceed the dataset byte limit.", 413)
            spectrum = FitsSpectrum(str(source) if local else source)
        except FitsLoadError as exc:
            # Native FITS error details can contain the staged or local path.
            issue = str(exc).partition(f"FITS {filename!r}, ")[2].partition(":")[0]
            field = ""
            if issue and issue.replace(" ", "").replace("/", "").replace("-", "").isalnum():
                field = f" Check the {issue} field or extension."
            raise ViewerError("invalid_fits", f"{name} could not be read as a reduced RT4 FITS spectrum.{field}") from None
        except OSError:
            raise ViewerError("unreadable_file", f"{name} could not be read. Check the file and try again.") from None
        spectrum.fits_original_fname = name
        spectrum.fits_input = None
        if max_samples is not None:
            total_samples += len(spectrum.velocity_table)
            if total_samples > max_samples:
                raise ViewerError("too_many_samples", "The series exceeds the decoded channel limit. Load fewer observations.", 413)
        for array in (spectrum.velocity_table, spectrum.i_tab, spectrum.v_tab, spectrum.lhc_tab, spectrum.rhc_tab):
            array.flags.writeable = False
        spectra.append(spectrum)
    export_source_label = spectra[-1].sourcename
    spectra.sort(key=lambda spectrum: spectrum.mjd)
    return Dataset(uuid4().hex, tuple(uuid4().hex for _ in spectra), tuple(spectra), export_source_label)
