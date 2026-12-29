"""Create a portable Windows release or the optional web frontend for developers."""
import argparse
import hashlib
import io
from pathlib import Path
from urllib.request import urlopen
import zipfile

from mac.launch import SHA256, WHEEL

ROOT = Path(__file__).resolve().parent
OUT = ROOT / "dist"
VERSION = "0.3.0"
WHEEL_URL = ("https://files.pythonhosted.org/packages/d4/64/"
             "d4b59444e4d3b6979aa5eb58840634465a24b41a9ab03dcf8434c9b89551/" + WHEEL)


def dependency():
    cached = ROOT / ".deps" / WHEEL
    if cached.exists():
        wheel = cached.read_bytes()
    else:
        with urlopen(WHEEL_URL, timeout=30) as response:
            wheel = response.read()
    if hashlib.sha256(wheel).hexdigest() != SHA256:
        raise ValueError("libusb1 digest mismatch")
    return wheel


def package(mac_only, wheel):
    # Use a fixed allow-list so local environments, logs and USB metadata are
    # never copied to a release. Normalize line endings for the Mac launcher.
    files = {}
    if mac_only:
        patterns = ["README.md", "mac/Start.command", "mac/launch.py", "mac/requirements.txt",
                    "mac/labusb/*.py", "mac/labusb/index.html", "mac/labusb/panel.*"]
        files["mac/" + WHEEL] = wheel
        with zipfile.ZipFile(io.BytesIO(wheel)) as dep:
            for entry in dep.namelist():
                if "/licenses/" in entry:
                    files["mac/licenses/libusb1/" + Path(entry).name] = dep.read(entry)
    else:
        patterns = ["windows/LabUSB.exe", "windows/README.md"]
    for pattern in patterns:
        matches = list(ROOT.glob(pattern))
        if not matches:
            raise FileNotFoundError(pattern)
        for path in matches:
            data = path.read_bytes()
            if path.suffix not in (".png", ".exe", ".ico"):
                data = data.replace(b"\r\n", b"\n")
            files[path.relative_to(ROOT).as_posix() if mac_only else path.name] = data
    name = "LabUSB-Web" if mac_only else "LabUSB-Windows"
    dest = OUT / f"{name}-{VERSION}.zip"
    with zipfile.ZipFile(dest, "w") as archive:
        for entry, data in sorted(files.items()):
            info = zipfile.ZipInfo(f"{name}/{entry}")
            info.create_system = 3
            info.external_attr = (0o100755 if entry.endswith(".command") else 0o100644) << 16
            archive.writestr(info, data, zipfile.ZIP_DEFLATED)
    with zipfile.ZipFile(dest) as archive:
        if archive.testzip() is not None:
            raise RuntimeError(f"{dest} failed CRC verification")
    print(hashlib.sha256(dest.read_bytes()).hexdigest(), dest.name)


if __name__ == "__main__":
    OUT.mkdir(exist_ok=True)
    parser = argparse.ArgumentParser()
    parser.add_argument("--web", action="store_true", help="package the optional Python/browser frontend")
    args = parser.parse_args()
    package(args.web, dependency() if args.web else None)
