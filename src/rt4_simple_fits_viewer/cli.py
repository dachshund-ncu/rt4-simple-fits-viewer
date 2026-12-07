import argparse
import os
from math import ceil
import webbrowser
from threading import Timer
from rt4_simple_fits_viewer import create_app
from waitress import serve
import glob

def resolve_fits_paths(patterns: list[str]) -> list[str]:
    """Rozwija wzorce glob i ścieżki do posortowanej listy istniejących plików."""
    resolved = []
    for pattern in patterns:
        matched = glob.glob(pattern, recursive=True)
        if matched:
            resolved.extend(matched)
        elif os.path.isfile(pattern):
            resolved.append(pattern)

    seen = set()
    unique_files = []
    for p in resolved:
        abs_p = os.path.abspath(p)
        if abs_p not in seen and os.path.isfile(abs_p):
            seen.add(abs_p)
            unique_files.append(abs_p)

    return sorted(unique_files)

def main():
    parser = argparse.ArgumentParser(
        description="RT4 Simple FITS Viewer - NCU RT4 radio telescope spectra browser"
    )
    parser.add_argument(
        "fits_files",
        nargs="*",
        default=[],
        help=".fits files (eg. *.fits, data/*.fits)",
    )
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=5000)
    parser.add_argument("--no-browser", action="store_true")

    args = parser.parse_args()

    fits_paths = resolve_fits_paths(args.fits_files) if args.fits_files else []

    if args.fits_files and not fits_paths:
        print(" Warning: did not find any FITS files")

    browser_host = f"[{args.host}]" if ":" in args.host else args.host
    if args.host in ("0.0.0.0", "::"):
        browser_host = "localhost"
    trusted_hosts = ["localhost", "127.0.0.1", "[::1]", browser_host]
    app = create_app(initial_fits=fits_paths, config={"TRUSTED_HOSTS": trusted_hosts})
    url = f"http://{browser_host}:{args.port}"

    if not args.no_browser:
        Timer(1.0, lambda: webbrowser.open(url)).start()

    print(f"Launching RT4 FITS Viewer under {url} ...")
    if fits_paths:
        print(f"Loaded {len(fits_paths)} fits files")

    max_body_size = app.config["MAX_CONTENT_LENGTH"]
    if max_body_size is None:
        # Waitress requires an integer and rejects sizes at or above it.
        # Allow every body size representable by a signed 64-bit file offset.
        max_body_size = 2 ** 63
    cpus = app.extensions["resources"].measure().cpus
    threads = min(8, max(1, ceil(cpus))) if cpus is not None else 2
    serve(app=app, host=args.host, port=args.port, max_request_body_size=max_body_size, threads=threads)


if __name__ == "__main__":
    main()
