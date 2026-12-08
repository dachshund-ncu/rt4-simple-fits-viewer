"""Load reduced FITS observations without HTTP or workspace state."""

from bz2 import BZ2File
from contextlib import contextmanager, nullcontext
from dataclasses import dataclass, field
import errno
from gzip import open as gzip_open
from io import SEEK_END
from pathlib import Path, PureWindowsPath
from shutil import copyfileobj
from tempfile import TemporaryDirectory
from uuid import uuid4

from fitsio import FITS
from ncu_salsa_rt4 import FitsCube, FitsLoadError, FitsSpectrum


STORAGE_FULL = (errno.ENOSPC, getattr(errno, "EDQUOT", errno.ENOSPC))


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

    common_channel_count: int = field(init=False)
    max_channel_count: int = field(init=False)
    _index: dict = field(init=False, repr=False, compare=False)

    def __post_init__(self):
        widths = [len(spectrum.velocity_table) for spectrum in self._spectra]
        object.__setattr__(self, "common_channel_count", min(widths))
        object.__setattr__(self, "max_channel_count", max(widths))
        object.__setattr__(self, "_index", dict(zip(self.observation_ids, range(len(widths)))))

    def observation_index(self, observation_id):
        try:
            return self._index[observation_id]
        except KeyError:
            raise ViewerError("observation_not_found", "Observation is not in this dataset.", 404) from None

    def cube(self, start=0, stop=None):
        # Load from the already admitted spectra. Never consult flags in cwd.
        with TemporaryDirectory() as catalog:
            cube = FitsCube(cat_with_source=catalog, fits_files=[], strict=True)
        cube.spectra = list(self._spectra[start:stop])
        return cube

    def spectrum(self, observation_id):
        return self._spectra[self.observation_index(observation_id)]


@contextmanager
def input_path(source, local, directory, size, remaining, reservation):
    """Provide CFITSIO a path, with bounded scratch for streamed or gzip/bzip2 input."""
    with (source.open("rb") if local else nullcontext(source.stream)) as stream:
        stream.seek(0)
        magic = stream.read(3)
        stream.seek(0)
        compression = {b"\x1f\x8b": gzip_open, b"BZ": BZ2File}.get(magic[:2])
        if local and compression is None:
            yield source, size
            return
        path = Path(directory) / "spectrum.fits"
        try:
            if compression is None:
                reservation.resize(memory=remaining + 256 * 1024, temp=size)
                with path.open("wb") as file:
                    copyfileobj(stream, file)
            else:
                written = budget = 0
                with compression(stream, "rb") as expanded, path.open("wb") as file:
                    while block := expanded.read(256 * 1024):
                        written += len(block)
                        if written > budget:
                            budget = written + 1024 ** 2
                            reservation.resize(memory=remaining + 1024 ** 2, temp=budget)
                        file.write(block)
                size = written
            # The scratch blocks now appear in filesystem and system usage.
            yield path, size
        finally:
            path.unlink(missing_ok=True)


def original_properties(path):
    """Read only the desktop's relevant header cards, never observation paths."""
    fields = {"OBJECT": "", "EQUINOX": "", "SRC_RA": "", "SRC_DEC": "",
              "DATE-OBS": "", "FREQ": "Hz", "FRQ_BEG": "MHz", "FRQ_END": "MHz",
              "FRQ_RANG": "MHz", "VSYS": "km/s", "DOPP_VSU": "km/s",
              "DOPP_VOB": "km/s", "DOPP_VTO": "km/s", "MOLECULE": "",
              "AZ": "deg", "Z": "deg", "TSYS": "K", "TSYS1": "K", "TSYS2": "K"}
    with FITS(str(path)) as fits:
        header = fits[1].read_header()
        return {key + (f" ({unit})" if unit else ""): str(header[key])
                for key, unit in fields.items() if key in header}


def load_dataset(sources, *, max_files=None, max_bytes=None, max_samples=None, reservation=None):
    """Eagerly read paths or named uploads without retaining input handles."""
    if not sources:
        raise ViewerError("no_files", "Choose one or more reduced RT4 FITS files.", 400)
    if max_files is not None and len(sources) > max_files:
        raise ViewerError("too_many_files", f"Choose at most {max_files} FITS files.", 413)
    sizes = []
    for source in sources:
        try:
            size = source.stat().st_size if isinstance(source, Path) else source.stream.seek(0, SEEK_END)
        except OSError:
            raise ViewerError("unreadable_file", "An input file could not be read. Check the files and try again.") from None
        sizes.append(size)
    if max_bytes is not None and sum(sizes) > max_bytes:
        raise ViewerError("dataset_too_large", "The FITS files exceed the dataset byte limit.", 413)
    if reservation is None:
        return _decode_dataset(sources, sizes, max_samples, None, None)
    # Typical reduced RT4 tables retain their record array, Stokes arrays and velocity.
    pending = sum(size * 2 + 4096 for size in sizes)
    reservation.resize(memory=pending + 256 * 1024)
    with TemporaryDirectory() as directory:
        return _decode_dataset(sources, sizes, max_samples, reservation, directory, pending)


def _decode_dataset(sources, sizes, max_samples, reservation, directory, pending=0):
    total_samples = 0
    spectra = []
    for source, size in zip(sources, sizes):
        local = isinstance(source, Path)
        filename = source.name if local else source.filename.rsplit("/", 1)[-1]
        name = PureWindowsPath(filename).name
        try:
            if reservation is None:
                spectrum = FitsSpectrum(str(source) if local else source)
                if local:
                    spectrum.viewer_properties = original_properties(source)
            else:
                pending -= size * 2 + 4096
                with input_path(source, local, directory, size, pending, reservation) as (path, decoded):
                    # Inspect actual FITS dimensions before SALSA reads the complete table.
                    reservation.resize(memory=pending + decoded * 4 + 256 * 1024)
                    try:
                        with FITS(str(path)) as fits:
                            hdu = fits[1]
                            rows = hdu.get_nrows() if hdu.get_exttype() == "BINARY_TBL" else 0
                            # Use the same decoded structured dtype as fitsio uses for
                            # SALSA's complete record read, including expanded fields.
                            fields = hdu.get_rec_dtype()[0].itemsize if rows else 0
                    except (OSError, ValueError, IndexError):
                        rows = fields = 0  # SALSA supplies the scientific validation error.
                    if max_samples is not None and total_samples + rows > max_samples:
                        raise ViewerError("too_many_samples", "The series exceeds the decoded channel limit. Load fewer observations.", 413)
                    reservation.resize(memory=pending + max(decoded * 4, rows * (2 * fields + 96)) + 256 * 1024)
                    spectrum = FitsSpectrum(str(path))
                    spectrum.viewer_properties = original_properties(path)
                reservation.resize(memory=pending + 256 * 1024)
        except EOFError:
            raise ViewerError("invalid_fits", f"{name} contains a truncated compressed FITS stream.") from None
        except FitsLoadError as exc:
            # Native FITS error details can contain the staged or local path.
            issue = str(exc).partition(", ")[2].partition(":")[0]
            field = ""
            if issue and issue.replace(" ", "").replace("/", "").replace("-", "").isalnum():
                field = f" Check the {issue} field or extension."
            raise ViewerError("invalid_fits", f"{name} could not be read as a reduced RT4 FITS spectrum.{field}") from None
        except OSError as exc:
            if exc.errno in STORAGE_FULL:
                raise ViewerError("temporary_storage", "Temporary storage filled during FITS decoding. Free space and try again.", 503) from None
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
