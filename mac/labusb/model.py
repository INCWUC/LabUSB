"""Contract between the USB/IP transport and a physical device backend."""
from dataclasses import dataclass
from typing import Protocol


@dataclass(frozen=True)
class Device:
    key: str
    name: str
    vid: int
    pid: int
    bcd: int
    speed: int
    device_class: int
    subclass: int
    protocol: int
    config: int
    num_configs: int
    interfaces: tuple[tuple[int, int, int], ...]


@dataclass(frozen=True)
class Request:
    seq: int
    endpoint: int
    incoming: bool
    flags: int
    length: int
    setup: bytes
    payload: bytes
    iso: tuple[int, ...] = ()


@dataclass(frozen=True)
class Reply:
    status: int = 0
    actual: int = 0
    data: bytes = b""
    iso: tuple[tuple[int, int], ...] = ()


class Handle(Protocol):
    async def submit(self, req: Request) -> Reply: ...
    async def close(self) -> None: ...


class Backend(Protocol):
    async def open(self, device: Device) -> Handle: ...
