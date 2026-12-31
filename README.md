# LabUSB

在 Mac 上接入多个 USB 设备，在局域网里的 Windows 电脑上使用原厂软件。适合把示波器、FPGA 下载器、串口板等放在同一张实验台上，按需从另一台电脑连接。

**0.4.0 试用版** · macOS 13+ 原生应用 · Windows WPF 客户端 · USB/IP 1.1.1

## 下载

在 [GitHub Releases](https://github.com/INCWUC/LabUSB/releases) 选择对应文件。GitHub 自动生成的 Source code 是源码包。

| 电脑 | 文件 | 首次使用 |
| --- | --- | --- |
| Mac，Apple 芯片或 Intel（推荐） | [Mac 通用版](https://github.com/INCWUC/LabUSB/releases/download/v0.4.0/LabUSB-Mac-universal2-0.4.0.zip) | 解压，把 LabUSB.app 拖进「应用程序」 |
| Mac，仅 Intel 处理器 | [Intel 精简包](https://github.com/INCWUC/LabUSB/releases/download/v0.4.0/LabUSB-Mac-x86_64-0.4.0.zip) | 与通用版功能相同，任选一个 |
| Windows 10/11 x64 | [Windows 客户端](https://github.com/INCWUC/LabUSB/releases/download/v0.4.0/LabUSB-Windows-0.4.0.zip) | 解压并运行 LabUSB.exe |

Mac 在「关于本机」查看芯片类型。应用使用 SwiftUI 与 AppKit，内置独立的 USB 服务、Python 运行时和 libusb。**Mac 无需安装 Python、Homebrew 或其他运行环境。** 关闭主窗口后应用仍在菜单栏运行。

通用版的主程序、USB 服务和内置库都已校验 arm64 与 x86_64 架构。解压后的启动自检在 Intel Mac 构建机上完成，Apple 芯片版本尚未在对应机器上运行验证。

Mac 版采用本地临时签名，未经 Apple Developer ID 签名或公证，Windows 客户端也未签名。系统可能提示无法验证开发者。请核对项目来源和发布页中的 SHA-256，按 [Apple 的应用安全说明](https://support.apple.com/zh-cn/102445) 决定是否打开。无需关闭 SIP、Gatekeeper 或 Windows 签名验证。

Windows 的自动发现和列表查询无需驱动。要接管设备，需要安装 [usbip-win2 的正式签名驱动](https://github.com/vadimgrn/usbip-win2/releases)，使用默认的 `%ProgramFiles%\USBip` 路径。已安装可用版本时跳过。安装会短暂重启本机 USB 集线器，请先结束关键操作并阅读[安装注意事项](https://github.com/vadimgrn/usbip-win2#install-usbip)。具体外设仍需要对应 Windows 驱动。

## 从 0.3 升级

结束采集或烧录，在 Windows 断开设备并退出两端旧程序，替换 Mac 和 Windows 应用。正常工作的 usbip-win2 驱动可继续使用。请重新查询设备，旧版总线号不会沿用。

- **区分同型号设备**。点 Mac 设备名旁的铅笔，给两个相同的下载器分别起名，例如「主板」和「备板」。Windows 刷新后会显示别名。别名仅在本次物理连接期间保留，不会改写硬件，拔插或退出 Mac 程序后清除。
- **查看实时流量**。Mac 显示已连接设备最近一秒的读写速度、累计字节和请求失败次数。速率按 USB 有效数据计算，不含网络协议开销。小回复会合并写入，减少短传输的系统调用。
- **可选断线重连**。在 Windows 查询到共享列表后，先打开「断线重连」，再手动连接需要保护的设备。默认关闭，只对本次运行中明确连接并确认成功的设备生效。每台最多重试三次，等待间隔为 5、15、45 秒，实际时间还取决于自动刷新及网络状态。可随时取消等待或主动断开。
- **防止连错设备**。仅在双方都升级到 0.4 后提供自动重连。客户端校验地址、会话、总线编号及硬件 ID。Mac 在接管时再次核对带会话标识的总线号。更换设备、拔插或重新开启共享后都需手动确认。自动重连只恢复 USB 连接，无法续传波形或继续烧录。

## 连接两台电脑

1. 在同一可信局域网打开两端，允许系统询问的本地网络和目标 USB 配件访问。先释放 VirtualHere 或其他程序对目标设备的占用。
2. 在 Mac 的「允许连接的 Windows」中选择附近的电脑，核对 Windows 窗口显示的六位匹配码。勾选一台或多台设备，点击「开始共享」。
3. 在 Windows 的「附近的 Mac」选择匹配的 Mac，点「查询设备」，选择目标行并连接。检查设备管理器，再启动原厂应用。
4. 用完先结束读写或烧录，在 Windows 断开。需要时在 Mac 单独收回设备或停止全部共享。退出 Mac 应用会结束所有连接。

### 界面预览

两张预览均由应用使用模拟数据渲染，图中设备、地址和速率仅作示例。

**Mac 共享端** · 给设备命名、查看读写速度，也可以单独收回一台设备。

![LabUSB Mac 共享端](docs/mac-preview.png)

**Windows 客户端** · 选择附近的 Mac，按需开启刷新和断线重连。

![LabUSB Windows 客户端](windows/preview.png)

### 发现与网络

- 自动发现默认打开。Windows 大约每 5 秒向本地 IPv4 子网广播 UDP 3241 请求。Mac 单播回复本次请求的随机数、临时匹配码和可用状态。约 18 秒未响应的电脑会从附近列表移除。发现报文不包含主机名、USB 设备名称或序列号。
- **匹配码便于区分电脑，不具备身份认证能力。** USB/IP 数据经 TCP 3240 明文传输。Mac 只向选定的 Windows 来源 IPv4 开放共享。请勿映射端口到公网，也不要在不受信任的网络上使用。
- 发现开关与设备连接相互独立。关闭发现不会断开已连接的设备。访客 Wi-Fi、隔离网络或防火墙可能拦截广播。此时在 Mac 手填 Windows IPv4，再在 Windows 手填 Mac 共享界面显示的 IPv4。
- 可在 Windows 打开「每 5 秒刷新」。未启用断线重连时，网络恢复后需要手动连接。Windows 只记住最近成功查询的地址与发现偏好，详见 [Windows 说明](windows/README.md)。

## 使用边界

- 支持控制、批量和中断传输，等时传输处于实验阶段。项目不按型号设置白名单，不能保证支持所有外设。USB Hub 下的设备可单独选择。复合设备的所有接口会一起交给 Windows，例如同一板上的 JTAG 与串口。
- 同一台 Mac 当前只授权一个 Windows 地址。多台外设各有独立连接。Mac 在共享期间后台检查拔插，新增的设备需手动选择。读写统计从每台设备开始共享时累计，失败次数也可能包括枚举阶段被设备拒绝的请求。
- macOS 系统驱动占用的 HID、存储、音视频或串口设备可能无法接管。原生应用按普通用户权限运行。不要转发系统盘、唯一输入设备或正在联网的 USB 网卡。共享外置存储前先卸载已挂载的卷，结束前在 Windows 安全弹出。
- 虚拟端口复位不会物理重置外设。不支持零长度等时分包或远端帧时钟同步。单次传输上限为 16 MiB，每台设备最多 128 个在途请求、64 MiB 在途数据。底层驱动的取消回调可能延迟设备释放。
- 自动化测试覆盖模拟 USB 设备、双端回环发现、并发读写和断线恢复。真实跨机局域网广播、仪器驱动兼容性和持续吞吐量需要实机验证。建议先用两台非关键外设，验证同时读写、单台断开和重新连接。示波器先读型号与波形，FPGA 下载器先扫 JTAG 链。确认稳定前避免写入重要数据或更新固件。

## 从源码构建

以下命令供开发使用。日常使用直接下载发布包。

**macOS** 需要原生架构的 Python 3.12 和 Xcode 命令行工具。脚本从带固定校验值的依赖构建当前架构的应用，执行测试和签名校验，再从压缩包解出运行自检。

```bash
bash mac/build-app.sh
```

如需同时支持两种处理器，使用带双架构的 Python 3.12，再执行 `bash mac/build-app.sh --universal`。构建时会逐一检查应用内所有 Mach-O 文件的两种架构。

**Windows** 在仓库根目录运行 PowerShell。编译使用系统的 .NET Framework 4.x C# 编译器。最后三个 Python 命令用于回环联调和打包。

```powershell
.\windows\build.ps1 -Test
python -B windows/interop.py
python -B tests/windows_discovery.py
python -B package_release.py
```

**协议测试** 需要 Python 3.10+、libusb1 和本机 libusb。运行时设置 `PYTHONPATH=mac`，执行 `python -B -m unittest discover -s tests`。可将环境变量 `LABUSB_ENDURANCE_ROUNDS` 设置为 100，增加多设备并发测试轮数。

**可选的浏览器控制台** 仍保留在 `mac/labusb`。如需开发调试，在装有 libusb 的 Mac 上进入 `mac` 目录，使用虚拟环境安装 `requirements.txt` 并执行 `python -m labusb`。使用 `--list` 只列出设备，使用 `--no-discovery` 禁用网络发现。高级选项 `--capture` 会尝试分离系统驱动，可能需要额外权限并影响整台设备，详见 [libusb 的 macOS 说明](https://github.com/libusb/libusb/wiki/FAQ#how-can-i-run-libusb-applications-under-macos-if-there-is-already-a-kernel-extension-installed-for-the-device-and-claim-exclusive-access)。

## 技术与第三方组件

参考 [Linux USB/IP 协议](https://docs.kernel.org/usb/usbip_protocol.html)。Windows 客户端调用独立安装的 [usbip-win2](https://github.com/vadimgrn/usbip-win2)，命令格式按 0.9.8.1 验证。Mac 应用的 `Contents/Resources/ThirdParty` 收录 Python、PyInstaller、python-libusb1 和 libusb 的许可信息及相应的库源码。Python 运行时带有 [OpenSSL 3](https://github.com/openssl/openssl)，发布 Mac 压缩包时在应用旁附上 [OpenSSL 许可证](docs/OpenSSL-LICENSE.txt)。构建流程见 [mac/build-app.sh](mac/build-app.sh) 和 [GitHub Actions](https://github.com/INCWUC/LabUSB/actions)。
