"""Collect runtime licenses from the exact build interpreter and wheels."""
from importlib.metadata import distribution
from pathlib import Path
import shutil
import sys
import sysconfig


def copy_licenses(pkg, out):
    package = distribution(pkg)
    target = out / f"{pkg}-{package.version}"
    target.mkdir()
    for member in package.files or ():
        if member.name.upper().startswith(("LICENSE", "COPYING", "NOTICE")):
            shutil.copyfile(package.locate_file(member), target / member.name)
    if not any(target.iterdir()):
        raise FileNotFoundError(f"Missing license for {pkg}")


dest = Path(sys.argv[1])
copy_licenses("libusb1", dest)
copy_licenses("pyinstaller", dest)
stdlib = Path(sysconfig.get_path("stdlib"))
python_license = next(path for path in (
    stdlib / "LICENSE.txt", Path(sys.base_prefix) / "LICENSE.txt",
    Path(sys.base_prefix) / "LICENSE",
) if path.is_file())
shutil.copyfile(python_license, dest / "Python-LICENSE.txt")
(dest / "NOTICE.txt").write_text(
    f"""LabUSB runtime dependencies

CPython {sys.version.split()[0]} under the Python Software Foundation license.
https://www.python.org/

PyInstaller bootloader and runtime hooks with the PyInstaller distribution exception.
https://pyinstaller.org/

libusb 1.0.30 is dynamically linked under LGPL-2.1-or-later.
The original source archive, build inputs and license are included here.
https://github.com/libusb/libusb/releases/tag/v1.0.30

python-libusb1 3.4.0 under LGPL-2.1-or-later.
The original wheel contains its complete Python sources and license texts.
https://pypi.org/project/libusb1/3.4.0/

LabUSB sources and reproducible build instructions for replacing these libraries
are available at https://github.com/INCWUC/LabUSB in mac/build-app.sh.
""", encoding="utf-8")
