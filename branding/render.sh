#!/bin/sh
# Renders the raster assets from the SVG sources in a throwaway container, so
# no local image toolchain is needed. Works with podman or docker.
set -eu
cd "$(dirname "$0")"
engine="$(command -v podman || command -v docker)"
"$engine" run --rm -v "$PWD:/w:Z" -w /w docker.io/library/python:3.14-slim sh -euc '
  apt-get update -qq && apt-get install -y -qq --no-install-recommends libcairo2 fonts-inter fonts-jetbrains-mono >/dev/null
  pip install -q cairosvg pillow
  python - <<PY
import cairosvg, io
from PIL import Image
cairosvg.svg2png(url="icon.svg", write_to="apple-touch-icon.png", output_width=180, output_height=180)
cairosvg.svg2png(url="icon.svg", write_to="icon-512.png", output_width=512, output_height=512)
cairosvg.svg2png(url="social-preview.svg", write_to="social-preview.png", output_width=1280, output_height=640)
big = Image.open(io.BytesIO(cairosvg.svg2png(url="favicon.svg", output_width=256, output_height=256)))
big.save("favicon.ico", sizes=[(16, 16), (32, 32), (48, 48)])
PY
'
ls -l -- ./*.png ./*.ico
