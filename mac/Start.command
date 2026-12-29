#!/bin/bash
# Use an existing native Python and libusb. No system changes on launch.
set -eu
cd "$(dirname "$0")"
for python in /opt/homebrew/bin/python3 /usr/local/bin/python3 python3; do
    if "$python" -I -S -c 'import sys; sys.exit(sys.version_info < (3,10))' 2>/dev/null; then
        exec "$python" -I -B -S launch.py "$@"
    fi
done
echo 'LabUSB 需要 Python 3.10 或更高版本及 libusb。'
echo '已使用 Homebrew 的 Mac 可在终端运行 brew install python libusb'
exit 1
