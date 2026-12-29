"""Start the distributed app with an isolated interpreter and pinned dependency."""
import hashlib
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parent
WHEEL = "libusb1-3.4.0-py3-none-any.whl"
SHA256 = "e83d034e44c3efe1c4599c6281d34bca50a38c12cab3b7b6217d583161a01ffd"


def start():
    wheel = ROOT / WHEEL
    if not wheel.is_file():
        sys.exit("缺少 libusb1 依赖。请使用完整发行包，或按照 README 的源码运行方法启动。")
    if hashlib.sha256(wheel.read_bytes()).hexdigest() != SHA256:
        sys.exit("libusb1 文件校验失败，请重新解压完整的 LabUSB 包。")
    sys.path[:0] = [str(wheel), str(ROOT)]
    from labusb.__main__ import main
    main()


if __name__ == "__main__":
    start()
