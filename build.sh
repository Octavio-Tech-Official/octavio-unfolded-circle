#!/bin/sh
# Build the custom driver archive for the Remote (aarch64), with the official
# PyInstaller image. Output: dist/uc-intg-octavio-<version>-aarch64.tar.gz
set -eu
cd "$(dirname "$0")"
VERSION=$(python3 -c 'import json; print(json.load(open("driver.json"))["version"])')
IMAGE=docker.io/unfoldedcircle/r2-pyinstaller:3.11.13-0.8.1
rm -rf build dist artifacts
docker run --rm --platform=linux/arm64/v8 --user="$(id -u):$(id -g)" \
  -v "$PWD":/workspace "$IMAGE" bash -c '
    cd /workspace &&
    PY=$(python --version | cut -d" " -f2 | cut -d. -f1,2) &&
    pip install --user -q -r requirements.txt &&
    PYTHONPATH=~/.local/lib/python$PY/site-packages pyinstaller --clean --onedir \
      --name intg-octavio --paths intg-octavio intg-octavio/driver.py'
mkdir -p artifacts
mv dist/intg-octavio artifacts/bin
mv artifacts/bin/intg-octavio artifacts/bin/driver
cp driver.json artifacts/
echo "$VERSION" > artifacts/version.txt
NAME=uc-intg-octavio-$VERSION-aarch64
tar czf "dist/$NAME.tar.gz" -C artifacts .
rm -rf artifacts build intg-octavio.spec
ls -lh "dist/$NAME.tar.gz"
