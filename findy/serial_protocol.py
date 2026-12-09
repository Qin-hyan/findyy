"""Findy M2 USB-serial privacy protocol — PC-side framing (shared by tools + Findy).

Wire format (little-endian): 24-byte header + payload.

    off  size  field
    0    4     magic 0x52505946  (bytes 'F','Y','P','R')
    4    1     proto_version (1)
    5    1     msg_type
    6    2     flags
    8    4     frame_id
    12   4     payload_len
    16   4     payload_crc32 (IEEE, zlib-compatible)
    20   2     header_crc16 (CRC16-CCITT-FALSE over bytes 0..19)
    22   2     reserved

This module is deliberately dependency-free (stdlib only) so both the Findy
server and standalone acceptance tools use exactly the same code.
"""

from __future__ import annotations

import struct
import time
import zlib
from dataclasses import dataclass, field
from typing import Any, Iterable

MAGIC = 0x52505946
PROTO_VERSION = 1
HEADER_SIZE = 24

# message types
MSG_HELLO = 0x01
MSG_DEVICE_INFO = 0x02
MSG_CONFIG_SYNC = 0x03
MSG_FRAME_BEGIN = 0x10
MSG_FRAME_DATA = 0x11
MSG_FRAME_END = 0x12
MSG_FRAME_ACK = 0x13
MSG_PROCESS_RESULT = 0x20
MSG_FRAME_RESULT_DATA = 0x21
MSG_ERROR = 0x30
MSG_HEARTBEAT = 0x40

TYPE_NAMES = {
    MSG_HELLO: "HELLO",
    MSG_DEVICE_INFO: "DEVICE_INFO",
    MSG_CONFIG_SYNC: "CONFIG_SYNC",
    MSG_FRAME_BEGIN: "FRAME_BEGIN",
    MSG_FRAME_DATA: "FRAME_DATA",
    MSG_FRAME_END: "FRAME_END",
    MSG_FRAME_ACK: "FRAME_ACK",
    MSG_PROCESS_RESULT: "PROCESS_RESULT",
    MSG_FRAME_RESULT_DATA: "FRAME_RESULT_DATA",
    MSG_ERROR: "ERROR",
    MSG_HEARTBEAT: "HEARTBEAT",
}

# status codes
OK = 0x0000
ERR_BAD_MAGIC = 0x0001
ERR_BAD_VERSION = 0x0002
ERR_BAD_HEADER_CRC = 0x0003
ERR_BAD_PAYLOAD_CRC = 0x0004
ERR_UNKNOWN_TYPE = 0x0005
ERR_BAD_LENGTH = 0x0006
ERR_UNEXPECTED_STATE = 0x0007
ERR_BAD_FRAME_ID = 0x0008
ERR_FRAME_TOO_LARGE = 0x0010
ERR_FRAME_SIZE_MISMATCH = 0x0011
ERR_FRAME_CRC_MISMATCH = 0x0012
ERR_FRAME_INCOMPLETE = 0x0013
ERR_DECODE_FAILED = 0x0020
ERR_JPEG_UNSUPPORTED = 0x0021
ERR_DIM_MISMATCH = 0x0022
ERR_NO_MEM_PSRAM = 0x0030
ERR_NO_MEM_OUTPUT = 0x0031
ERR_ENCODE_FAILED = 0x0032
ERR_ENCODE_OVERFLOW = 0x0033
ERR_TIMEOUT_RX = 0x0040
ERR_TIMEOUT_PROCESS = 0x0041
ERR_TX_STALL = 0x0042
ERR_BUSY = 0x0050
ERR_UNSUPPORTED_RESOLUTION = 0x0060
ERR_CONFIG_INVALID = 0x0070
ERR_INTERNAL = 0x00FF

ERROR_NAMES = {
    value: name
    for name, value in list(globals().items())
    if name.startswith("ERR_") and isinstance(value, int)
}

DET_FIXED_REGIONS = 0x0001
DET_FACE_ATTEMPTED = 0x0002
DET_SCREEN_ATTEMPTED = 0x0004

CAP_DECODE = 0x01
CAP_FIXED_REGION_MASK = 0x02
CAP_ENCODE = 0x04
CAP_FACE_DETECT = 0x08
CAP_SCREEN_DETECT = 0x10
CAP_CONFIG_PERSIST = 0x20

STATE_NAMES = {
    0: "BOOT",
    1: "IDLE",
    2: "RX_FRAME",
    3: "PROCESSING",
    4: "TX_RESULT",
    5: "WAIT_ACK",
}

FRAME_CHUNK = 2048
ACK_WINDOW = 8192
RESULT_CHUNK = 4096
MAX_REGIONS = 16
MAX_FRAME_BYTES = 4 * 1024 * 1024
PROTO_MAX_W = 1920
PROTO_MAX_H = 1080

# struct formats (must match privacy_protocol.h exactly)
HEADER_FMT = "<IBBHIIIHH"          # 24 bytes
REGION_FMT = "<HHHHBBBB"           # 12 bytes
FRAME_BEGIN_FMT = "<IIIIHHHHq"     # 36 bytes
FRAME_ACK_FMT = "<IIHH"            # 12 bytes
FRAME_END_FMT = "<III"             # 12 bytes
PROCESS_RESULT_FMT = "<IHHIIIIIIIIHHHHIIHH"  # 60 bytes
ERROR_FMT = "<HHI64s"              # 72 bytes
HEARTBEAT_FMT = "<IBHB"            # 8 bytes


def crc32(data: bytes) -> int:
    return zlib.crc32(data) & 0xFFFFFFFF


def crc16_ccitt(data: bytes) -> int:
    crc = 0xFFFF
    for byte in data:
        crc ^= byte << 8
        for _ in range(8):
            if crc & 0x8000:
                crc = ((crc << 1) ^ 0x1021) & 0xFFFF
            else:
                crc = (crc << 1) & 0xFFFF
    return crc


def pack_header(msg_type: int, frame_id: int = 0, payload: bytes = b"", flags: int = 0) -> bytes:
    payload_len = len(payload)
    payload_crc = crc32(payload) if payload_len else 0
    head = struct.pack(
        "<IBBHIII", MAGIC, PROTO_VERSION, msg_type, flags, frame_id, payload_len, payload_crc
    )
    header_crc = crc16_ccitt(head)
    return head + struct.pack("<HH", header_crc, 0)


def pack_message(msg_type: int, payload: bytes = b"", frame_id: int = 0, flags: int = 0) -> bytes:
    return pack_header(msg_type, frame_id=frame_id, payload=payload, flags=flags) + payload


@dataclass
class Message:
    msg_type: int
    frame_id: int
    payload: bytes
    flags: int = 0

    @property
    def name(self) -> str:
        return TYPE_NAMES.get(self.msg_type, f"0x{self.msg_type:02X}")


def pack_hello(client_name: str = "findy-pc", flags: int = 0) -> bytes:
    raw = client_name.encode("utf-8")[:32]
    raw = raw + b"\x00" * (32 - len(raw))
    return pack_message(MSG_HELLO, struct.pack("<HH32s", PROTO_VERSION, flags, raw))


def pack_region(x: int, y: int, w: int, h: int, r: int = 0, g: int = 0, b: int = 0, mode: int = 0) -> bytes:
    return struct.pack(REGION_FMT, x, y, w, h, r, g, b, mode)


def pack_config_sync(regions: Iterable[dict[str, Any]], version: int) -> bytes:
    items = list(regions)
    if len(items) > MAX_REGIONS:
        raise ValueError(f"at most {MAX_REGIONS} regions")
    body = b"".join(
        pack_region(
            int(r["x"]), int(r["y"]), int(r["w"]), int(r["h"]),
            int(r.get("r", 0)), int(r.get("g", 0)), int(r.get("b", 0)),
            int(r.get("mode", 0)),
        )
        for r in items
    )
    body += b"\x00" * (REGION_FMT_SIZE * (MAX_REGIONS - len(items)))
    return pack_message(
        MSG_CONFIG_SYNC,
        struct.pack("<IHH", int(version), len(items), 0) + body,
    )


REGION_FMT_SIZE = struct.calcsize(REGION_FMT)  # 12


def pack_frame_begin(
    frame_id: int,
    total_len: int,
    jpeg_crc32: int,
    config_version: int,
    width: int,
    height: int,
    timestamp_ms: int,
    fmt: int = 1,
) -> bytes:
    payload = struct.pack(
        FRAME_BEGIN_FMT,
        frame_id, total_len, jpeg_crc32, config_version,
        width, height, fmt, 0, timestamp_ms,
    )
    return pack_message(MSG_FRAME_BEGIN, payload, frame_id=frame_id)


def pack_frame_data(frame_id: int, offset: int, data: bytes) -> bytes:
    return pack_message(MSG_FRAME_DATA, struct.pack("<I", offset) + data, frame_id=frame_id)


def pack_frame_end(frame_id: int, total_len: int, jpeg_crc32: int) -> bytes:
    payload = struct.pack(FRAME_END_FMT, frame_id, total_len, jpeg_crc32)
    return pack_message(MSG_FRAME_END, payload, frame_id=frame_id)


def pack_frame_ack(frame_id: int, next_offset: int, status: int = OK, error_code: int = OK) -> bytes:
    return pack_message(
        MSG_FRAME_ACK, struct.pack(FRAME_ACK_FMT, frame_id, next_offset, status, error_code),
        frame_id=frame_id,
    )


@dataclass
class FrameAck:
    frame_id: int
    next_offset: int
    status: int
    error_code: int


@dataclass
class ProcessResult:
    frame_id: int
    status: int
    error_code: int
    decode_ms: int
    mask_ms: int
    encode_ms: int
    total_ms: int
    psram_used: int
    free_psram: int
    out_bytes: int
    out_crc32: int
    width: int
    height: int
    region_count: int
    det_flags: int
    config_version: int
    in_bytes: int
    cpu_mhz: int

    @property
    def ok(self) -> bool:
        return self.status == OK

    def to_dict(self) -> dict[str, Any]:
        return {
            "frame_id": self.frame_id,
            "status": self.status,
            "status_name": ERROR_NAMES.get(self.status, hex(self.status)),
            "decode_ms": self.decode_ms,
            "mask_ms": self.mask_ms,
            "encode_ms": self.encode_ms,
            "total_ms": self.total_ms,
            "psram_used": self.psram_used,
            "free_psram": self.free_psram,
            "out_bytes": self.out_bytes,
            "out_crc32": self.out_crc32,
            "width": self.width,
            "height": self.height,
            "region_count": self.region_count,
            "det_flags": self.det_flags,
            "config_version": self.config_version,
            "in_bytes": self.in_bytes,
            "cpu_mhz": self.cpu_mhz,
        }


@dataclass
class DeviceError:
    code: int
    severity: int
    frame_id: int
    detail: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "code": self.code,
            "code_name": ERROR_NAMES.get(self.code, hex(self.code)),
            "severity": self.severity,
            "frame_id": self.frame_id,
            "detail": self.detail,
        }


class ProtocolError(RuntimeError):
    """The device reported a protocol/processing error, or the link broke."""


class SerialLink:
    """Blocking framed reader/writer over a pyserial-like port."""

    def __init__(self, port: Any, *, read_timeout: float = 10.0):
        self.port = port
        self.read_timeout = read_timeout
        self.raw_skipped = 0
        self.messages = 0
        self.last_heartbeat: dict[str, Any] | None = None

    # ---------------- low level ----------------
    def _read_exact(self, n: int, deadline: float) -> bytes:
        chunks = []
        remaining = n
        while remaining > 0:
            if time.monotonic() > deadline:
                raise TimeoutError(f"serial read timed out after {n - remaining}/{n} bytes")
            chunk = self.port.read(remaining)
            if not chunk:
                continue
            chunks.append(chunk)
            remaining -= len(chunk)
        return b"".join(chunks)

    def read_message(self, timeout: float | None = None) -> Message | None:
        """Read the next valid message, skipping non-protocol bytes (console logs)."""
        timeout = self.read_timeout if timeout is None else timeout
        deadline = time.monotonic() + timeout
        window = bytearray()
        while True:
            byte = self._read_exact(1, deadline)
            window += byte
            if len(window) < 4:
                continue
            if bytes(window[-4:]) != struct.pack("<I", MAGIC):
                continue
            # magic found; read the remaining 20 header bytes
            rest = self._read_exact(HEADER_SIZE - 4, deadline)
            header = bytes(window[-4:]) + rest
            (magic, proto, msg_type, flags, frame_id, payload_len, payload_crc, header_crc, _reserved) = (
                struct.unpack(HEADER_FMT, header)
            )
            head_crc_calc = crc16_ccitt(header[:20])
            if magic != MAGIC or proto != PROTO_VERSION or header_crc != head_crc_calc:
                self.raw_skipped += 1
                continue
            if payload_len > MAX_FRAME_BYTES:
                self.raw_skipped += 1
                continue
            if payload_len and payload_len > 1024 * 1024 and msg_type != MSG_FRAME_RESULT_DATA:
                self.raw_skipped += 1
                continue
            payload = self._read_exact(payload_len, deadline) if payload_len else b""
            if payload_len and crc32(payload) != payload_crc:
                self.raw_skipped += 1
                continue
            self.messages += 1
            return Message(msg_type=msg_type, frame_id=frame_id, payload=payload, flags=flags)

    def write(self, data: bytes) -> None:
        self.port.write(data)
        flush = getattr(self.port, "flush", None)
        if flush is not None:
            flush()

    # ---------------- high level ----------------
    def hello(self, timeout: float = 5.0) -> dict[str, Any]:
        self.write(pack_hello())
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            msg = self.read_message(timeout=max(0.1, deadline - time.monotonic()))
            if msg is None:
                continue
            if msg.msg_type == MSG_DEVICE_INFO:
                import json

                info = json.loads(msg.payload.decode("utf-8", "replace"))
                info["_payload_bytes"] = len(msg.payload)
                return info
            if msg.msg_type == MSG_ERROR:
                raise ProtocolError(f"device rejected HELLO: {parse_error(msg).to_dict()}")
        raise TimeoutError("no DEVICE_INFO after HELLO")

    def sync_config(self, regions: list[dict[str, Any]], version: int, timeout: float = 5.0) -> FrameAck:
        self.write(pack_config_sync(regions, version))
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            msg = self.read_message(timeout=max(0.1, deadline - time.monotonic()))
            if msg is None:
                continue
            if msg.msg_type == MSG_FRAME_ACK:
                ack = parse_frame_ack(msg)
                if ack.frame_id == version:
                    if ack.status != OK:
                        raise ProtocolError(f"CONFIG_SYNC rejected: {ERROR_NAMES.get(ack.status, ack.status)}")
                    return ack
            elif msg.msg_type == MSG_ERROR:
                raise ProtocolError(f"CONFIG_SYNC error: {parse_error(msg).to_dict()}")
        raise TimeoutError("no ACK for CONFIG_SYNC")

    def send_frame(self, jpeg: bytes, width: int, height: int, config_version: int,
                   frame_id: int | None = None) -> ProcessResult:
        """Upload one JPEG, receive the device-processed JPEG, return its metrics.

        Raises ProtocolError on any device-side failure and TimeoutError on link issues.
        """
        if frame_id is None:
            frame_id = int(time.time() * 1000) & 0x7FFFFFFF
        total_len = len(jpeg)
        if total_len == 0 or total_len > MAX_FRAME_BYTES:
            raise ValueError("frame size out of range")
        jpeg_crc = crc32(jpeg)
        self.write(pack_frame_begin(frame_id, total_len, jpeg_crc, config_version, width, height,
                                    int(time.time() * 1000)))
        deadline = time.monotonic() + 30.0
        ack = self._wait_ack(frame_id, deadline)
        if ack.status != OK:
            raise ProtocolError(f"FRAME_BEGIN rejected: {ERROR_NAMES.get(ack.status, ack.status)}")
        offset = 0
        unacked = 0
        while offset < total_len:
            chunk = jpeg[offset:offset + FRAME_CHUNK]
            self.write(pack_frame_data(frame_id, offset, chunk))
            offset += len(chunk)
            unacked += len(chunk)
            if unacked >= ACK_WINDOW or offset == total_len:
                if offset == total_len:
                    break  # final ACK arrives after FRAME_END
                ack = self._wait_ack(frame_id, deadline)
                if ack.status != OK:
                    raise ProtocolError(f"FRAME_DATA rejected at {offset}: {ERROR_NAMES.get(ack.status, ack.status)}")
                if ack.next_offset != offset:
                    raise ProtocolError(f"ACK offset mismatch: device {ack.next_offset} host {offset}")
                unacked = 0
        self.write(pack_frame_end(frame_id, total_len, jpeg_crc))
        # wait for the end ACK, then the processing result
        result: ProcessResult | None = None
        result_buf = bytearray()
        expected = None
        while True:
            msg = self.read_message(timeout=max(0.1, deadline - time.monotonic()))
            if msg is None:
                continue
            if msg.msg_type == MSG_FRAME_ACK and msg.frame_id == frame_id:
                continue
            if msg.msg_type == MSG_PROCESS_RESULT and msg.frame_id == frame_id:
                result = parse_process_result(msg)
                if not result.ok:
                    raise ProtocolError(
                        f"device privacy processing failed: {result.status} "
                        f"({ERROR_NAMES.get(result.status, '?')})"
                    )
                expected = result
                result_buf = bytearray(result.out_bytes)
                continue
            if msg.msg_type == MSG_FRAME_RESULT_DATA and msg.frame_id == frame_id:
                if expected is None:
                    continue
                offset_in_result = struct.unpack("<I", msg.payload[:4])[0]
                data = msg.payload[4:]
                if not data:
                    break
                if offset_in_result + len(data) > len(result_buf):
                    raise ProtocolError("result overflow")
                result_buf[offset_in_result:offset_in_result + len(data)] = data
                continue
            if msg.msg_type == MSG_ERROR:
                raise ProtocolError(f"device error: {parse_error(msg).to_dict()}")
            if msg.msg_type == MSG_HEARTBEAT:
                self.last_heartbeat = parse_heartbeat(msg)
                continue
        # send the terminal ACK so the device frees its result buffer
        self.write(pack_frame_ack(frame_id, len(result_buf), OK, OK))
        assert expected is not None
        processed = bytes(result_buf)
        if len(processed) != expected.out_bytes:
            raise ProtocolError(f"result size mismatch: {len(processed)} != {expected.out_bytes}")
        if crc32(processed) != expected.out_crc32:
            raise ProtocolError("result CRC mismatch (corrupted download)")
        expected._image = processed  # type: ignore[attr-defined]
        return expected

    def _wait_ack(self, frame_id: int, deadline: float) -> FrameAck:
        while True:
            msg = self.read_message(timeout=max(0.1, deadline - time.monotonic()))
            if msg is None:
                continue
            if msg.msg_type == MSG_FRAME_ACK and msg.frame_id == frame_id:
                return parse_frame_ack(msg)
            if msg.msg_type == MSG_ERROR:
                raise ProtocolError(f"device error: {parse_error(msg).to_dict()}")
            if msg.msg_type == MSG_HEARTBEAT:
                self.last_heartbeat = parse_heartbeat(msg)
                continue


def parse_frame_ack(msg: Message) -> FrameAck:
    frame_id, next_offset, status, error_code = struct.unpack(FRAME_ACK_FMT, msg.payload[:12])
    return FrameAck(frame_id=frame_id, next_offset=next_offset, status=status, error_code=error_code)


def parse_process_result(msg: Message) -> ProcessResult:
    if len(msg.payload) < struct.calcsize(PROCESS_RESULT_FMT):
        raise ProtocolError("PROCESS_RESULT payload too short")
    values = struct.unpack(PROCESS_RESULT_FMT, msg.payload[: struct.calcsize(PROCESS_RESULT_FMT)])
    (
        frame_id, status, error_code, decode_ms, mask_ms, encode_ms, total_ms,
        psram_used, free_psram, out_bytes, out_crc32, width, height, region_count,
        det_flags, config_version, in_bytes, cpu_mhz, _reserved,
    ) = values
    return ProcessResult(
        frame_id=frame_id, status=status, error_code=error_code, decode_ms=decode_ms,
        mask_ms=mask_ms, encode_ms=encode_ms, total_ms=total_ms, psram_used=psram_used,
        free_psram=free_psram, out_bytes=out_bytes, out_crc32=out_crc32, width=width,
        height=height, region_count=region_count, det_flags=det_flags,
        config_version=config_version, in_bytes=in_bytes, cpu_mhz=cpu_mhz,
    )


def parse_error(msg: Message) -> DeviceError:
    code, severity, frame_id, detail = struct.unpack(ERROR_FMT, msg.payload[: struct.calcsize(ERROR_FMT)])
    return DeviceError(
        code=code, severity=severity, frame_id=frame_id,
        detail=detail.split(b"\x00")[0].decode("utf-8", "replace"),
    )


def parse_heartbeat(msg: Message) -> dict[str, Any]:
    uptime_ms, state, last_error, flags = struct.unpack(HEARTBEAT_FMT, msg.payload[:8])
    return {
        "uptime_ms": uptime_ms,
        "state": state,
        "state_name": STATE_NAMES.get(state, str(state)),
        "last_error": last_error,
        "flags": flags,
    }