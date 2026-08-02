import argparse
import os
import webbrowser
from threading import Timer
from rt4_simple_fits_viewer import create_app
from waitress import serve

def main():
    parser = argparse.ArgumentParser(
        description="RT4 Simple FITS Viewer - NCU RT4 radio telescope fits file browser."
    )
    parser.add_argument(
        "fits_file",
        nargs="?",
        default=None,
        help="Optional fits file path",
    )
    parser.add_argument(
        "--host",
        default="127.0.0.1",
        help="Host server adress",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=8080,
        help="Server port",
    )
    parser.add_argument(
        "--no-browser",
        action="store_true",
        help="Do not open browser at the start",
    )

    args = parser.parse_args()

    fits_path = None
    if args.fits_file:
        fits_path = os.path.abspath(args.fits_file)
        if not os.path.isfile(fits_path):
            print(f"Error: File '{args.fits_file}' does not exist!")
            return

    app = create_app(initial_fits=fits_path)
    url = f"http://{args.host}:{args.port}"

    if not args.no_browser:
        Timer(1.0, lambda: webbrowser.open(url)).start()

    print(f"Starting RT4 FITS viewer under address: {url} ...")
    serve(app, host=args.host, port=args.port)

if __name__ == "__main__":
    main()