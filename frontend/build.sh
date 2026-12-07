#!/bin/sh
set -eu
cd "$(dirname "$0")/.."
compiler=${TAILWIND_CSS:-tailwindcss}
version=$("$compiler" --help)
case "$version" in
  *"tailwindcss v4.1.18"*) ;;
  *) printf '%s\n' 'Use Tailwind CSS standalone CLI v4.1.18.' >&2; exit 1 ;;
esac
"$compiler" --input frontend/viewer.css --output src/rt4_simple_fits_viewer/static/css/viewer.css --minify
