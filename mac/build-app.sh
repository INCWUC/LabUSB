#!/bin/bash
# Run with Xcode command-line tools and native Python 3.12 on the target Mac.
set -euo pipefail
cd "$(dirname "$0")/.."
root=$PWD
if [[ "$(uname -s)" != Darwin ]]; then
    echo 'The native application must be built on macOS.' >&2
    exit 1
fi
arch=$(uname -m)
python3 -c 'import platform,sys
if sys.version_info[:2] != (3,12) or platform.machine() != sys.argv[1]:
    sys.exit("Use a Python 3.12 interpreter matching your runner architecture")' "$arch"

export MACOSX_DEPLOYMENT_TARGET=13.0
export PYTHONDONTWRITEBYTECODE=1
work=$(mktemp -d /tmp/LabUSB-build.XXXXXXXX)
echo "Isolated build directory: $work"
app="$work/LabUSB.app"
res="$app/Contents/Resources"
host="$app/Contents/Helpers/labusb-host"
mkdir -p "$res/ThirdParty" "$app/Contents/MacOS" "$host" "$work/LabUSB.iconset" "$root/dist"
cp mac/packaging/Info.plist "$app/Contents/"
plutil -lint "$app/Contents/Info.plist"
version=$(/usr/libexec/PlistBuddy -c "Print :CFBundleShortVersionString" "$app/Contents/Info.plist")
dest="$root/dist/LabUSB-Mac-$arch-$version.zip"

# Build the SwiftUI frontend directly with the macOS SDK, no Xcode project needed.
xcrun swiftc -O -swift-version 5 -parse-as-library -target "$arch-apple-macosx13.0" \
    mac/native/*.swift -o "$app/Contents/MacOS/LabUSB"
xcrun swift mac/packaging/Icon.swift "$work/LabUSB.iconset"
iconutil -c icns "$work/LabUSB.iconset" -o "$res/LabUSB.icns"

# Build against the deployment target instead of the runner's Homebrew libraries.
(
    cd "$work"
    archive=libusb-1.0.30.tar.bz2
    curl -fLsS --retry 3 --max-time 120 --proto '=https' \
        "https://github.com/libusb/libusb/releases/download/v1.0.30/$archive" -o "$archive"
    echo "fea36f34f9156400209595e300840767ab1a385ede1dc7ee893015aea9c6dbaf  $archive" | shasum -a 256 -c -
    tar -xjf "$archive"
    cp "$archive" "$res/ThirdParty/"
    cd libusb-1.0.30
    cp COPYING "$res/ThirdParty/libusb-COPYING.txt"
    ./configure --quiet --disable-static --enable-shared --prefix="$work/usb"
    make -s -j 3
    make -s install
    mkdir "$work/dylibs"
    cp -L "$work/usb/lib/libusb-1.0.dylib" "$work/dylibs/libusb-1.0.dylib"
)

python3 -m venv "$work/venv"
py="$work/venv/bin/python"
requirements=mac/packaging/requirements-build.txt
"$py" -m pip --disable-pip-version-check download --only-binary=:all: --require-hashes \
    --dest "$work/wheels" -r "$requirements"
"$py" -m pip --disable-pip-version-check install --only-binary=:all: --require-hashes \
    --no-index --find-links "$work/wheels" -r "$requirements"
"$py" -m pip check
cp "$work"/wheels/libusb1-*.whl "$res/ThirdParty/"
"$py" mac/packaging/notices.py "$res/ThirdParty"

# Exercise the actual USB adapter's Python bindings on each runner architecture.
DYLD_LIBRARY_PATH="$work/dylibs" DYLD_FALLBACK_LIBRARY_PATH="$work/dylibs" \
    PYTHONPATH="$root/mac" "$py" -B -m unittest discover -s tests

export PYINSTALLER_CONFIG_DIR="$work/pyinstaller-data"
"$py" -m PyInstaller --log-level WARN --onedir --console --name labusb-host \
    --target-architecture "$arch" --distpath "$work/frozen" --specpath "$work" \
    --workpath "$work/analysis" --paths "$root/mac" \
    --add-binary "$work/dylibs/libusb-1.0.dylib:." "$root/mac/worker.py"

# PyInstaller signs its Mach-O files automatically on macOS. Keep its private
# runtime tree together and preserve its internal symlinks across zip round trips.
mv "$work/frozen/labusb-host/_internal" "$res/Runtime"
mv "$work/frozen/labusb-host/labusb-host" "$host/labusb-host"
ln -s ../../Resources/Runtime "$host/_internal"
test -r "$host/_internal/libusb-1.0.dylib"
codesign --verify --strict "$host/_internal/libusb-1.0.dylib"
codesign --verify --strict "$host/labusb-host"
codesign --force --sign - --timestamp=none "$app"
codesign --verify --strict --deep --verbose=2 "$app"

# Verify the exact archive in a separate location, including non-ASCII paths,
# without build-time search paths or Python environment variables.
ditto -c -k --keepParent "$app" "$work/release.zip"
probe="$work/测试 LabUSB"
ditto -x -k "$work/release.zip" "$probe"
codesign --verify --strict --deep "$probe/LabUSB.app"
(
    cd "$probe"
    env -i HOME="$HOME" PATH=/usr/bin:/bin TMPDIR="$work/" LANG=en_US.UTF-8 \
        "$probe/LabUSB.app/Contents/MacOS/LabUSB" --self-test
)
cp "$work/release.zip" "$dest"
shasum -a 256 "$dest"
