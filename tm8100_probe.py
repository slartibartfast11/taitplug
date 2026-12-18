#!/usr/bin/env python3
"""Read-only radio probe and offline TM8100 personality editor for Linux (Python 3.11+).

Uses the published boot-time programming protocol and DBVer 0094/0095
field research by M0LTE / packet.net:
https://github.com/M0LTE/tait-codeplug
https://github.com/packet-net/packet.net/blob/main/docs/research/tait-codeplug-protocol.md

Independent Python implementation of the wire format. DBVer 0089 and 0094 channel fields were compared against an unchanged CPS
save of the same radio, including all nine RF channels. One group selector
and its membership ring were verified; other group selectors and the type
bit remain unmapped. There are no codeplug write,
firmware, calibration, or RF-control commands in this tool.
"""
from __future__ import annotations

import argparse
from decimal import Decimal, InvalidOperation
from dataclasses import dataclass
from datetime import datetime
import fcntl
import json
import os
from pathlib import Path
import re
import select
import sys
import termios
import time
import tomllib
from typing import TextIO


# Sections observed in a full TM8100 CPS read. Additional nonempty sections
# are discovered from item 01, including tables absent in a one-channel image.
STANDARD = tuple(bytes.fromhex(
    "00 01 02 03 04 05 07 09 0A 0F 11 14 15 16 18 19 1E 22 24 26 "
    "27 2C 32 33 34 35 37 38 39 3A 3B 3C 41 43 44 45 48 4A 4B 4C "
    "4D 4E 52 53"
))
SUPPORTED = {"0089", "0094", "0095"}
BAUD = {9600: termios.B9600, 19200: termios.B19200}
HEX = re.compile(rb"[0-9a-fA-F]+")
ACK = re.compile(rb"\{C[0-9a-fA-F]{2}\}", re.I)


def notice(message: str) -> None:
    print(message, file=sys.stderr, flush=True)


class ProbeError(Exception):
    pass


def require(condition: bool, message: str) -> None:
    if not condition:
        raise ProbeError(message)


def new_private_file(path: Path) -> TextIO:
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    return os.fdopen(fd, "w", encoding="ascii", newline="")


@dataclass(frozen=True)
class Record:
    section: int
    index: int
    payload: bytes

    @classmethod
    def parse(cls, line: bytes) -> Record:
        require(bool(HEX.fullmatch(line)) and len(line) >= 8 and len(line) % 2 == 0,
                f"Invalid record: {line[:96]!r}")
        raw = bytes.fromhex(line.decode("ascii"))
        require(len(raw) == raw[2] + 4, f"Record {raw[:2].hex()}: length mismatch")
        require(sum(raw) % 256 == 0, f"Record {raw[:2].hex()}: bad checksum")
        return cls(raw[0], raw[1], raw[3:-1])

    def line(self) -> str:
        data = bytes((self.section, self.index, len(self.payload))) + self.payload
        return (data + bytes((-sum(data) % 256,))).hex().upper()


@dataclass(frozen=True)
class Item:
    width: int
    count: int
    aux: int


class Image:
    def __init__(self, records: list[Record], header: dict[str, str] | None = None):
        self.records = sorted(records, key=lambda r: (r.section, r.index))
        self.header = header or {}
        self.sections: dict[int, list[Record]] = {}
        for r in self.records:
            section = self.sections.setdefault(r.section, [])
            require(not section or section[-1].index != r.index,
                    f"Duplicate record {r.section:02X}/{r.index:02X}")
            section.append(r)

    def payload(self, section: int) -> bytes:
        records = self.sections.get(section, [])
        require(all(r.index == i for i, r in enumerate(records)),
                f"Non-contiguous records in item {section:02X}")
        return b"".join(r.payload for r in records)

    def identity(self) -> dict[str, str]:
        fields = {0: "model", 1: "firmware", 2: "versions", 5: "serial"}
        out = {}
        for r in self.sections.get(0, []):
            if r.index in fields:
                value = r.payload.decode("ascii", errors="replace").rstrip("\0 ")
                if r.index == 0 and not value.startswith("TM"):
                    continue  # CPS save can replace radio identity with a binary stub
                out[fields[r.index]] = value
        return out

    def version(self) -> str:
        records = self.sections.get(0x27, [])
        if records and records[0].index == 0 and len(records[0].payload) >= 2:
            return f"{int.from_bytes(records[0].payload[:2], 'little') & 0xFFF:04d}"
        return self.header.get("DBVer", "")

    def items(self) -> dict[int, Item]:
        data = self.payload(1)
        require(bool(data) and len(data) % 7 == 0, "Invalid item index (block 01)")
        items = {}
        for offset in range(0, len(data), 7):
            b = data[offset:offset + 7]
            require(b[0] not in items, f"Duplicate item descriptor {b[0]:02X}")
            items[b[0]] = Item(*(int.from_bytes(b[i:i+2], "little") for i in (1, 3, 5)))
        return items

    def table(self, section: int, width: int, *, optional: bool = False) -> list[int]:
        item = self.items().get(section)
        data = self.payload(section)
        if not item and optional and not data:
            return []
        require(item is not None, f"No descriptor for item {section:02X}")
        require(item.width == width,
                f"Item {section:02X} is {item.width} bits, expected {width}")
        expected = (item.count * width + 7) // 8
        require(len(data) == expected,
                f"Item {section:02X} has {len(data)} bytes, expected {expected} for {item.count} rows")
        value = int.from_bytes(data, "little")
        return [(value >> (n * width)) & ((1 << width) - 1) for n in range(item.count)]

    def save(self, path: Path) -> None:
        model = self.identity().get("model", "")
        tier = "TM8200" if len(model) > 4 and model[4] == "2" else "TM8100"
        header = {"Radio": "TM8000", "Date": datetime.now().strftime("%d/%m/%Y %H:%M:%S"),
                  "Tier": tier, "DBVer": self.version(), "Build": "3.09.00.0004"}
        with new_private_file(path) as f:
            f.write("***\r\n")
            for key, value in header.items():
                f.write(f"{key}={value}\r\n")
            f.write("###\r\n\r\n---\r\n")
            for r in self.records:
                f.write(r.line() + "\r\n")

    @classmethod
    def load(cls, path: Path) -> Image:
        header = {}
        records = []
        in_records = False
        for line in path.read_bytes().splitlines():
            line = line.strip()
            if line == b"---":
                in_records = True
            elif in_records and line:
                records.append(Record.parse(line))
            elif b"=" in line:
                k, v = line.decode("ascii").split("=", 1)
                header[k] = v
        require(in_records and bool(records), "Not a populated TM8100 .m8p image")
        return cls(records, header)


class LinuxSerial:
    """Raw 8N1 serial I/O with deadline-based transfers and no dependencies."""

    def __init__(self, device: str, log: TextIO, baud: int):
        self.log = log
        self.fd = os.open(device, os.O_RDWR | os.O_NOCTTY | os.O_NONBLOCK)
        try:
            # Prevent a new open while this session is running. This cannot
            # revoke a descriptor already held by another process.
            fcntl.ioctl(self.fd, termios.TIOCEXCL)
            self.original = termios.tcgetattr(self.fd)
            self.set_baud(baud)
            termios.tcflush(self.fd, termios.TCIFLUSH)
        except BaseException:
            os.close(self.fd)
            raise

    def set_baud(self, baud: int) -> None:
        attrs = termios.tcgetattr(self.fd)
        attrs[0] = 0
        attrs[1] = 0
        attrs[2] = termios.CLOCAL | termios.CREAD | termios.CS8
        attrs[3] = 0
        attrs[4] = attrs[5] = BAUD[baud]
        attrs[6][termios.VMIN] = 0
        attrs[6][termios.VTIME] = 0
        termios.tcsetattr(self.fd, termios.TCSANOW, attrs)
        self.trace(f"BAUD {baud}")

    def trace(self, line: str) -> None:
        self.log.write(f"{datetime.now().isoformat(timespec='milliseconds')} {line}\n")
        self.log.flush()

    def send(self, command: bytes) -> None:
        # Allow-list the read session commands. No write/init/commit/RF commands.
        require(command in (b"^", b"#", b"ld\r", b"d00\r") or
                re.fullmatch(rb"r[0-9A-F]{2}\r", command) is not None,
                f"Command is outside read-only protocol: {command!r}")
        self._send(command)

    def _send(self, command: bytes) -> None:
        """Transport primitive; callers must enforce their protocol allow-list."""
        self.trace(f"TX {command!r}")
        data = memoryview(command)
        deadline = time.monotonic() + 2
        while data:
            remaining = deadline - time.monotonic()
            if remaining <= 0 or not select.select([], [self.fd], [], remaining)[1]:
                raise TimeoutError("Serial write timeout")
            try:
                n = os.write(self.fd, data)
            except BlockingIOError:
                continue
            data = data[n:]

    def receive(self, deadline: float) -> bytes:
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0 or not select.select([self.fd], [], [], remaining)[0]:
                raise TimeoutError("No serial response before deadline")
            try:
                data = os.read(self.fd, 4096)
            except BlockingIOError:
                continue
            if data:
                self.trace(f"RX {data!r}")
                return data
            raise ProbeError("Serial connection closed")

    def close(self) -> None:
        try:
            termios.tcsetattr(self.fd, termios.TCSANOW, self.original)
            fcntl.ioctl(self.fd, termios.TIOCNXCL)
        except OSError:
            pass
        finally:
            os.close(self.fd)


class Reader:
    def __init__(self, line: LinuxSerial, boot_wait: float, timeout: float,
                 entry: str):
        self.line = line
        self.boot_wait = boot_wait
        self.timeout = timeout
        self.entry = entry
        self.buffer = bytearray()
        self.latched = False

    def until(self, terminator: bytes, deadline: float) -> bytes:
        while True:
            pos = self.buffer.find(terminator)
            if pos >= 0:
                result = bytes(self.buffer[:pos])
                del self.buffer[:pos + len(terminator)]
                return result
            require(len(self.buffer) <= 2 * 1024 * 1024, "Excess data without terminator")
            self.buffer.extend(self.line.receive(deadline))

    def request(self, command: str) -> bytes:
        self.line.send(command.encode("ascii") + b"\r")
        return self.until(b">", time.monotonic() + self.timeout)

    def boot_marker(self, deadline: float) -> bytes:
        """Wait for a boot banner or programming prompt without transmitting."""
        while True:
            positions = [(self.buffer.find(mark), mark) for mark in (b"v", b">")]
            matches = [(pos, mark) for pos, mark in positions if pos >= 0]
            if matches:
                pos, mark = min(matches)
                del self.buffer[:pos + 1]
                return mark
            require(len(self.buffer) <= 2 * 1024 * 1024, "Excess data without boot marker")
            self.buffer.extend(self.line.receive(deadline))

    def catch_prompt(self) -> bytes:
        """Probe with # only while the radio is being powered on.

        The startup entry window is an experiment: do not repeat ^ to hunt
        for a banner. Stop immediately on a programming prompt or normal
        CCDI prompt/restart notification. The deadline bounds the experiment.
        """
        deadline = time.monotonic() + self.boot_wait
        notice(f"Start with the radio OFF; power it ON now. Sending '#' at 100 ms "
               f"intervals for up to {self.boot_wait:g}s, without any reset.")
        while time.monotonic() < deadline:
            self.line.send(b"#")
            interval_end = min(deadline, time.monotonic() + 0.1)
            while True:
                # Check all accumulated bytes, including fragmented responses.
                # A period is the CCDI prompt, not the programming prompt.
                normal = self.buffer.find(b".")
                restart = self.buffer.find(b"p031F086")
                candidates = [pos for pos in (normal, restart) if pos >= 0]
                normal = min(candidates) if candidates else -1
                prompt = self.buffer.find(b">")
                if normal >= 0 and (prompt < 0 or normal < prompt):
                    raise ProbeError("Normal CCDI startup detected; boot-entry probe stopped. No reset sent.")
                if prompt >= 0:
                    del self.buffer[:prompt + 1]
                    return b">"
                require(len(self.buffer) <= 2 * 1024 * 1024, "Excess data without programming prompt")
                try:
                    self.buffer.extend(self.line.receive(interval_end))
                except TimeoutError:
                    break
        raise ProbeError("No programming prompt in the bounded boot-entry window. No reset sent.")

    def connect(self) -> None:
        if self.entry == "direct":
            # Only one programming-entry byte, not a reset. The radio should
            # already be powered on and running for this diagnostic.
            notice("Radio should be ON and stable. Sending one programming-entry '#'.")
            marker = None  # no programming prompt has been received
        elif self.entry == "catch":
            marker = self.catch_prompt()
        elif self.entry == "reset":
            notice("Sending one reset '^' to the powered-on radio; waiting for boot banner.")
            self.line.send(b"^")
            try:
                marker = self.boot_marker(time.monotonic() + self.boot_wait)
            except TimeoutError as e:
                raise ProbeError("No boot banner/prompt after the single reset; not retrying.") from e
        else:
            notice(f"Listening for up to {self.boot_wait:g}s. Power the radio ON now; no reset will be sent.")
            try:
                marker = self.boot_marker(time.monotonic() + self.boot_wait)
            except TimeoutError as e:
                raise ProbeError("No boot banner/prompt during passive power-on; no reset was sent.") from e
        if marker != b">":
            # A banner authorises one attempt to latch programming mode.
            # Do not mistake a banner (or echoed command) for a confirmed latch.
            self.line.send(b"#")
            try:
                self.until(b">", time.monotonic() + self.timeout)
            except TimeoutError as e:
                raise ProbeError("No programming prompt after one '#'; not resetting or retrying.") from e
        notice("Programming prompt received; checking login and database selection.")
        # Require the observed programming acknowledgements before reading any
        # blocks. A stray '>' from normal traffic alone must not authorise reset.
        reply = self.request("ld")
        require(b"{C05}" in reply.upper(), f"Unexpected login response: {reply[:96]!r}")
        self.latched = True
        reply = self.request("d00")
        require(b"{C01}" in reply.upper(), f"Unexpected database response: {reply[:96]!r}")
        notice("Programming handshake succeeded.")

    def section(self, section: int) -> list[Record]:
        body = self.request(f"r{section:02X}")
        records = []
        for line in body.splitlines():
            line = line.strip()
            if not line or ACK.fullmatch(line) or line.upper() == f"R{section:02X}".encode():
                continue
            require(bool(HEX.fullmatch(line)),
                    f"Unexpected response to r{section:02X}: {line[:96]!r}")
            record = Record.parse(line)
            require(record.section == section,
                    f"r{section:02X} returned section {record.section:02X}")
            records.append(record)
        require(len({r.index for r in records}) == len(records),
                f"Duplicate records in section {section:02X}")
        return records

    def read_image(self, standard_only: bool = False) -> Image:
        self.connect()
        identity = self.section(0)
        index = self.section(1)
        require(bool(identity) and bool(index), "Radio did not return identity and item index")
        records = identity + index
        notice("Identity: " + json.dumps(Image(records).identity()))
        plan = list(STANDARD[2:])
        items = {}
        try:
            items = Image(records).items()
            extras = sorted(k for k, v in items.items()
                            if k not in STANDARD and v.count and v.width)
            if not standard_only:
                plan.extend(extras)
            if extras:
                notice("Additional populated items: " + " ".join(f"{k:02X}" for k in extras)
                       + (" (skipped by --standard-only)" if standard_only else ""))
        except ProbeError as e:
            notice(f"Warning: {e}; reading observed standard sections.")
        for n, section in enumerate(plan, 1):
            received = self.section(section)
            records.extend(received)
            notice(f"[{n:02d}/{len(plan):02d}] item {section:02X}: {len(received)} records, "
                   f"{sum(len(r.payload) for r in received)} bytes")
        complete = Image(records)
        missing = [k for k in plan if k in items and items[k].count and items[k].width
                   and not complete.sections.get(k)]
        if missing:
            notice("Warning: populated descriptors with no returned records: "
                   + " ".join(f"{k:02X}" for k in missing))
        return complete

    def leave(self) -> None:
        if not self.latched:
            return
        self.latched = False
        try:
            notice("Sending one exit/reset after confirmed programming login.")
            self.line.send(b"^")
            self.until(b"v", time.monotonic() + min(self.timeout, 3))
            notice("Programming session closed.")
        except (OSError, ProbeError, TimeoutError) as e:
            notice(f"Exit handshake not confirmed ({e}); power-cycle the radio before restarting CCDI.")


def field(row: int, offset: int, width: int) -> int:
    return row >> offset & ((1 << width) - 1)


def enum(value: int, names: tuple[str, ...]) -> str:
    return names[value] if value < len(names) else f"Unknown({value})"


def decode_single_group(image: Image, channels: list[dict]) -> list[dict]:
    """Recognise the captured single-group shape, not arbitrary group layouts.

    Item 12 looks like 19-bit records: 4 flags, 7-bit channel record
    reference, 8-bit next link. This hypothesis must form one complete
    ring and resolve to conventional channels. The 9-bit item 11 value 0x101 is CPS-verified as selector 0;
    other encodings and the scan/vote type field are not yet mapped.
    """
    items = image.items()
    defs = items.get(0x10, Item(0, 0, 0))
    selector = items.get(0x11, Item(0, 0, 0))
    members = items.get(0x12, Item(0, 0, 0))
    if not defs.count:
        return []
    if (defs.width, defs.count, selector.width, selector.count, members.width) != (184, 1, 9, 1, 19):
        notice("Scan/group descriptors do not match the known single-group capture; not decoding groups.")
        return []
    try:
        index_rows = image.table(0x11, 9)
        links = image.table(0x12, 19)
        # The conventional record indexes in this sample correspond one-to-one
        # to channel IDs. Do not guess when that condition is not met.
        by_record = {r["record"]: r["id"] for r in channels if r["type"] in ("Channel", "Empty")}
        require(len(by_record) == sum(r["type"] in ("Channel", "Empty") for r in channels),
                "Ambiguous conventional record references")
        require(bool(links), "Empty member table")
        require(members.count <= 256, "Member pointers exceed 8-bit range")
        ordered, visited, slot = [], set(), 0
        while slot not in visited:
            require(0 <= slot < len(links), "Member link outside table")
            visited.add(slot)
            row = links[slot]
            require(field(row, 0, 4) == 0, "Unknown membership flags")
            target = field(row, 4, 7)
            require(target in by_record, "Membership does not resolve to a conventional record")
            ordered.append(by_record[target])
            slot = field(row, 11, 8)
        require(slot == 0 and len(visited) == len(links), "Member links are not one complete ring")
        require(len(set(ordered)) == len(ordered), "Duplicate membership")
    except ProbeError as e:
        notice(f"Scan-group hypothesis rejected: {e}")
        return []
    raw = index_rows[0]
    candidate_id = field(raw, 1, 7)
    if candidate_id in {r["id"] for r in channels}:
        candidate_id = None
    # Confirmed against the same 0089 radio and 0094 CPS save, not a
    # general decoding of the 9-bit selector format.
    confirmed_id = 0 if raw == 0x101 and candidate_id == 0 else None
    notice("Single-group membership ring decoded; scan/vote subtype is not yet mapped.")
    empty_ids = {r["id"] for r in channels if r["type"] == "Empty"}
    if empty_ids.intersection(ordered):
        notice("Group includes empty channel slots: " + ", ".join(map(str, sorted(empty_ids.intersection(ordered)))))
    if confirmed_id is None:
        notice("This group selector encoding is not independently verified.")
    return [{"id": confirmed_id, "candidate_id": candidate_id, "type": "Scan/vote",
             "bank": None, "record": 0, "index_raw": f"0x{raw:03X}",
             "rx_hz": None, "tx_hz": None, "members": ordered,
             "layout_status": ("single_group_selector_confirmed" if confirmed_id is not None else "provisional_group")}]


def decode(image: Image, try_layout: bool = False) -> list[dict]:
    version = image.version()
    if version not in SUPPORTED:
        require(try_layout, f"DBVer {version or 'unknown'} is not mapped (0089/0094/0095 only). "
                "The saved image can be inspected with --schema; use --try-layout only to test "
                "whether the same widths and offsets appear to work.")
        notice(f"Warning: DBVer {version or 'unknown'} is unvalidated; all decoded fields are provisional.")
    identity_model = image.identity().get("model", "")
    require(not (len(identity_model) > 4 and identity_model[4] == "2")
            and image.header.get("Tier") != "TM8200",
            "TM8200 field layout differs; use the TM8200 editor")
    older = version == "0089"
    if older:
        notice("DBVer 0089: 169-bit RF records; CPS comparison confirms the mapped channel fields.")
        notice("0089/0094 comparison: 12 zero bits inserted at offset 166 in all 9 captured channels.")
        notice("Power Off confirmed in CPS; other 0089 power settings and TX inhibit not independently tested.")
    rf = image.table(5, 169 if older else 181)
    directory = image.table(7, 15)
    tones = []
    dcs = []
    for section, width, target in ((0x32, 12, tones), (0x3D, 9, dcs)):
        try:
            target.extend(image.table(section, width, optional=True))
        except ProbeError as e:
            notice(f"Warning: {e}; tone indexes will be retained.")

    def tone(row: int, type_at: int, index_at: int) -> str:
        kind = field(row, type_at, 2)
        index = field(row, index_at, 8)
        if kind == 0:
            return "-"
        if kind == 1:
            return f"C{tones[index] / 10:.1f}" if index < len(tones) else f"CTCSS#{index}"
        if kind == 2:
            return f"D{dcs[index]:03o}" if index < len(dcs) else f"DCS#{index}"
        return f"Unknown({kind}:{index})"

    rows = []
    for row in directory:
        bank, ref, selector = field(row, 0, 1), field(row, 1, 7), field(row, 8, 7)
        entry = {"id": selector, "bank": bank, "record": ref, "index_raw": f"0x{row:04X}"}
        if bank == 0 and ref < len(rf):
            ch = rf[ref]
            entry.update(type="Channel", rx_hz=field(ch, 48, 32), tx_hz=field(ch, 16, 32),
                         bandwidth_khz=enum(field(ch, 80, 2), ("12.5", "20", "25")),
                         rx_tone=tone(ch, 88, 98), tx_tone=tone(ch, 86, 90),
                         power=enum(field(ch, 109, 3), ("Off", "VeryLow", "Low", "Medium", "High")),
                         tx_inhibit_code=(None if older else field(ch, 82, 2)))
            if entry["rx_hz"] == 0 and entry["tx_hz"] == 0:
                entry["type"] = "Empty"
            if older:
                entry["layout_status"] = "0089_fields_cross_version_checked"
        elif bank == 1:
            # The alternative block selector is a candidate scan/vote reference.
            # Do not interpret the group record as a frequency record.
            entry.update(type="Scan/vote?", rx_hz=None, tx_hz=None)
        else:
            entry.update(type="Unresolved", rx_hz=None, tx_hz=None)
        rows.append(entry)

    if len({r["id"] for r in rows}) != len(rows):
        notice("Warning: duplicate selector IDs in directory; all rows retained.")
    referenced = {r["record"] for r in rows if r["type"] in ("Channel", "Empty")}
    if len(referenced) != len(rf):
        notice(f"Note: {len(rf)} RF records, {len(referenced)} referenced by conventional directory rows.")
    items = image.items()
    # Related TM8200 tables 10/12 were independently mapped; their TM8100
    # semantics are not yet proven, so report their shape for follow-up.
    for section in (0x10, 0x11, 0x12):
        if section in items:
            desc = items[section]
            notice(f"Group research item {section:02X}: {desc.count} rows x {desc.width} bits, "
                   f"{len(image.payload(section))} bytes read")
    if any(r["bank"] == 1 for r in rows):
        notice("Scan/vote? is an inferred classification of directory bank 1; verify IDs against CPS/known groups.")
    elif version in ("0089", "0094"):
        rows.extend(decode_single_group(image, rows))
    elif items.get(0x10, Item(0, 0, 0)).count:
        notice("Possible group definitions exist but no bank-1 selectors were found; mapping needs a sample.")
    return sorted(rows, key=lambda r: (r["id"] if r["id"] is not None else 1000))


def show(image: Image, json_output: bool, schema: bool, try_layout: bool = False) -> None:
    notice("DBVer: " + (image.version() or "unknown"))
    notice("Identity: " + json.dumps(image.identity()))
    if schema:
        try:
            items = image.items()
        except ProbeError as e:
            notice(f"Item index: {e}")
            items = {}
        notice("ITEM  WIDTH  COUNT  BYTES")
        for k in sorted(set(items) | image.sections.keys()):
            desc = items.get(k)
            notice(f"{k:02X}    {desc.width if desc else '-':>5}  "
                   f"{desc.count if desc else '-':>5}  "
                   f"{sum(len(r.payload) for r in image.sections.get(k, [])):>5}")
    rows = decode(image, try_layout)
    if json_output:
        print(json.dumps(rows, indent=2))
        return
    print(f"{'ID':>3}  {'Type':<12} {'RX MHz':>11} {'TX MHz':>11} "
          f"{'RX tone':<11} {'TX tone':<11} {'BW kHz':>6} {'Power':<8}  Index")
    for r in rows:
        rx = "-" if r["rx_hz"] is None else f"{r['rx_hz'] / 1e6:.6f}"
        tx = "-" if r["tx_hz"] is None else f"{r['tx_hz'] / 1e6:.6f}"
        display_id = r["id"] if r["id"] is not None else (
            f"{r['candidate_id']}?" if r.get("candidate_id") is not None else "?")
        print(f"{display_id:>3}  {r['type']:<12} {rx:>11} {tx:>11} "
              f"{r.get('rx_tone', '-'):11} {r.get('tx_tone', '-'):11} "
              f"{r.get('bandwidth_khz', '-'):>6} {r.get('power', '-'):8}  "
              f"{r['bank'] if r['bank'] is not None else 'group'}:{r['record']} ({r['index_raw']})")
        if "members" in r:
            print("     Members: " + ", ".join(map(str, r["members"])))


def pack_table(rows: list[int], width: int) -> bytes:
    require(all(0 <= r < 1 << width for r in rows), f"Invalid {width}-bit record")
    value = sum(row << (i * width) for i, row in enumerate(rows))
    return value.to_bytes((len(rows) * width + 7) // 8, "little")


def edit_layout(image: Image) -> None:
    require(image.version() == "0094" and image.header.get("Tier") == "TM8100",
            "Offline editing is currently restricted to TM8100 PA saves with DBVer 0094")
    image.table(5, 181)
    image.table(7, 15)


def set_scan_members(image: Image, members: list[int]) -> dict[int, bytes]:
    """Offline single-group editor; only the channel-9 tail removal is CPS-diff verified."""
    edit_layout(image)
    rows = decode(image)
    groups = [r for r in rows if r["type"] == "Scan/vote" and r["id"] == 0 and "members" in r]
    require(len(groups) == 1, "Expected the verified single-group selector 0")
    current = groups[0]["members"]
    require(1 <= len(members) <= 9 and len(set(members)) == len(members),
            "Use 1–9 unique members")
    require(members[0] == current[0], "First member must stay unchanged until group defaults are mapped")
    available = {r["id"]: r["record"] for r in rows if r["type"] in ("Channel", "Empty")}
    require(all(m in available for m in members), "Unknown channel ID")
    if any(r["type"] == "Empty" and r["id"] in members for r in rows):
        notice("Warning: requested list includes an empty channel slot (permitted by CPS).")
    if members != current[:len(members)]:
        notice("Non-tail membership change is experimental; verify the generated file in PA.")
    links = [(available[m] << 4) | (((i + 1) % len(members)) << 11)
             for i, m in enumerate(members)]
    meta = bytearray(image.payload(1))
    matches = [i for i in range(0, len(meta), 7) if meta[i] == 0x12]
    require(len(matches) == 1, "Expected one membership descriptor")
    offset = matches[0]
    meta[offset+3:offset+5] = len(members).to_bytes(2, "little")
    return {1: bytes(meta), 0x12: pack_table(links, 19)}


def mhz(value: str) -> int:
    try:
        hz = Decimal(value) * 1_000_000
        if not hz.is_finite() or hz != hz.to_integral_value() or not 0 <= hz <= 0xFFFFFFFF:
            raise ValueError
        return int(hz)
    except (InvalidOperation, ValueError):
        raise argparse.ArgumentTypeError("Expected an exact nonnegative MHz value")


def set_channel_frequencies(image: Image, selector: int, rx_hz: int, tx_hz: int) -> dict[int, bytes]:
    """Change just the two mapped frequency fields in an existing receive-only slot."""
    edit_layout(image)
    data = image.table(5, 181)
    directory = image.table(7, 15)
    matching = [row for row in directory if field(row, 8, 7) == selector]
    require(len(matching) == 1 and field(matching[0], 0, 1) == 0, "Unknown conventional channel ID")
    index = field(matching[0], 1, 7)
    require(index < len(data), "Bad RF record reference")
    row = data[index]
    require(field(row, 109, 3) == 0, "Only Power Off receive-only channels are supported")
    require((rx_hz == 0) == (tx_hz == 0), "Clear both frequencies or supply both explicitly")
    mask = ((1 << 64) - 1) << 16
    data[index] = (row & ~mask) | (tx_hz << 16) | (rx_hz << 48)
    if rx_hz == 0:
        notice(f"Channel {selector} will be empty. Its directory ID and scan membership are preserved.")
    else:
        notice("Only frequencies are changed; power remains Off and signalling is unchanged.")
    return {5: pack_table(data, 181)}


def update_item_counts(image: Image, counts: dict[int, int]) -> bytes:
    meta = bytearray(image.payload(1))
    for section, count in counts.items():
        offsets = [i for i in range(0, len(meta), 7) if meta[i] == section]
        require(len(offsets) == 1, f"Missing or duplicate descriptor {section:02X}")
        meta[offsets[0]+3:offsets[0]+5] = count.to_bytes(2, "little")
    return bytes(meta)


def get_compact_layout(image: Image) -> tuple[list[int], list[int], list[int]]:
    """Conservative captured 0094 layout: one group 0 and sorted IDs 1–9."""
    edit_layout(image)
    rf = image.table(5, 181)
    directory = image.table(7, 15)
    ids = [field(row, 8, 7) for row in directory]
    require(len(ids) == len(rf) and 1 <= len(ids) <= 9 and
            sorted(set(ids)) == ids and all(1 <= n <= 9 for n in ids) and
            all(field(row, 0, 1) == 0 and field(row, 1, 7) == i
                for i, row in enumerate(directory)),
            "Structural edits require the compact TM8110 directory of IDs 1–9")
    groups = decode_single_group(image, [{"id": n, "record": i, "type": "Channel"}
                                         for i, n in enumerate(ids)])
    require(len(groups) == 1 and groups[0]["id"] == 0,
            "Structural edits require the verified single-group 0 layout")
    members = groups[0]["members"]
    return ids, rf, members


def structural_changes(image: Image, ids: list[int], rf: list[int],
                       members: list[int]) -> dict[int, bytes]:
    require(1 <= len(ids) <= 9 and len(ids) == len(rf), "Invalid RF record count")
    require(len(members) > 0 and len(set(members)) == len(members)
            and all(n in ids for n in members), "Invalid scan membership")
    refs = {n: i for i, n in enumerate(ids)}
    directory = [(n << 8) | (i << 1) for i, n in enumerate(ids)]
    links = [(refs[n] << 4) | (((i+1) % len(members)) << 11)
             for i, n in enumerate(members)]
    return {1: update_item_counts(image, {5: len(rf), 7: len(ids), 0x12: len(members)}),
            5: pack_table(rf, 181), 7: pack_table(directory, 15),
            0x12: pack_table(links, 19)}


def delete_channel(image: Image, selector: int) -> dict[int, bytes]:
    ids, rf, members = get_compact_layout(image)
    require(selector in ids, "Unknown channel ID")
    require(selector != members[0], "Cannot delete first scan member until group defaults are mapped")
    index = ids.index(selector)
    row = rf[index]
    require(field(row, 109, 3) == 0 and field(row, 86, 2) == 0 and field(row, 88, 2) == 0,
            "Structural deletion supports only Power Off channels without signalling tones")
    ids.pop(index)
    rf.pop(index)
    if selector in members:
        members.remove(selector)
    notice(f"Deleting ID {selector}; subsequent record references shift, displayed IDs stay unchanged.")
    notice("Only the captured single-group layout is tested; inspect any startup/priority/channel references in PA.")
    return structural_changes(image, ids, rf, members)


def add_channel(image: Image, selector: int, template_id: int, rx_hz: int, tx_hz: int,
                scan: bool) -> dict[int, bytes]:
    ids, rf, members = get_compact_layout(image)
    require(1 <= selector <= 9 and selector not in ids, "Use an unused ID from 1–9")
    require(template_id in ids, "Unknown template channel ID")
    template = rf[ids.index(template_id)]
    require(field(template, 109, 3) == 0 and field(template, 86, 2) == 0
            and field(template, 88, 2) == 0,
            "Template must be a Power Off channel with no signalling tones")
    require(rx_hz > 0 and tx_hz > 0, "Provide both frequencies explicitly")
    row = (template & ~(((1 << 64) - 1) << 16)) | (tx_hz << 16) | (rx_hz << 48)
    index = sum(n < selector for n in ids)
    ids.insert(index, selector)
    rf.insert(index, row)
    if scan:
        require(members == sorted(members) and selector > members[0],
                "Automatic scan insertion requires ascending members and an unchanged first member")
        members.insert(sum(n < selector for n in members), selector)
    notice(f"Added ID {selector} from receive-only template {template_id}; power remains Off.")
    notice("Insertion is verified as the inverse of the captured deletion sample; verify generated file in PA.")
    return structural_changes(image, ids, rf, members)


def render_edits(path: Path, image: Image, changes: dict[int, bytes]) -> bytes:
    """Preserve the original PA header and every unaffected record verbatim."""
    changes = {k: v for k, v in changes.items() if image.payload(k) != v}
    require(changes.keys() <= image.sections.keys(), "Cannot create an unknown section")
    source = path.read_bytes()
    require(source.count(b"\r\n") == source.count(b"\n") == source.count(b"\r"),
            "Expected the original PA CRLF format")
    lines = source.splitlines(keepends=True)
    out, seen, in_records = [], set(), False
    for line in lines:
        if not in_records:
            out.append(line)
            in_records = line.rstrip(b"\r\n") == b"---"
            continue
        record = Record.parse(line.rstrip(b"\r\n"))
        section = record.section
        if section not in changes:
            out.append(line)
            continue
        if section in seen:
            continue
        seen.add(section)
        data = changes[section]
        chunks = [data[i:i+32] for i in range(0, len(data), 32)] or [b""]
        require(len(chunks) <= 256, "Too many records in changed block")
        out.extend(Record(section, i, chunk).line().encode("ascii") + b"\r\n"
                   for i, chunk in enumerate(chunks))
    require(seen == set(changes), "Failed to render all changed blocks")
    return b"".join(out)


def save_edits(source: Path, output: Path, image: Image, changes: dict[int, bytes]) -> None:
    require(source.resolve() != output.resolve(), "Output must not overwrite the source")
    data = render_edits(source, image, changes)
    with new_private_file(output) as f:
        f.write(data.decode("ascii"))
    try:
        result = Image.load(output)
        require(all(result.payload(k) == changes.get(k, image.payload(k))
                    for k in set(image.sections) | set(result.sections)), "Readback verification failed")
    except BaseException:
        output.unlink()
        raise
    notice(f"Saved offline-only edited file {output}; verify in Tait PA before programming.")


def port_for(args: argparse.Namespace) -> str:
    if args.port:
        return args.port
    with args.config.open("rb") as f:
        config = tomllib.load(f)
    device = config[args.radio]["device"]
    require(isinstance(device, str) and bool(device), "Invalid device in radio configuration")
    return device


def positive(value: str) -> float:
    n = float(value)
    if not 0 < n < 3600:
        raise argparse.ArgumentTypeError("Expected a positive timeout under 3600 seconds")
    return n


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="mode", required=True)
    read = sub.add_parser("read", help="Capture and save a live personality")
    read.add_argument("--radio", default="radio4", help="Radio entry in TOML (default radio4)")
    read.add_argument("--config", type=Path, default=Path("/etc/tait/radios.toml"))
    read.add_argument("--port", help="Explicit serial device instead of TOML lookup")
    read.add_argument("--output", type=Path, default=Path("radio4.m8p"))
    read.add_argument("--log", type=Path, help="Wire transcript (default OUTPUT.wire.log)")
    read.add_argument("--entry", choices=("direct", "boot", "reset", "catch"), default="direct",
                      help="direct: send one # to powered-on radio (default); "
                           "boot: listen during manual power-on; reset: send one ^ then listen; "
                           "catch: bounded # pulses during manual power-on (experimental)")
    read.add_argument("--boot-wait", type=positive, default=90,
                      help="Seconds to listen for boot banner in boot/reset/catch mode")
    read.add_argument("--timeout", type=positive, default=10)
    read.add_argument("--baud", type=int, choices=BAUD, default=19200)
    read.add_argument("--standard-only", action="store_true", help="Skip extra descriptor-discovered sections")
    inspect = sub.add_parser("inspect", help="Decode an existing .m8p without opening a serial port")
    inspect.add_argument("file", type=Path)
    scan = sub.add_parser("scan-set", help="Offline 0094 edit: replace members of group 0; keep first member")
    scan.add_argument("source", type=Path)
    scan.add_argument("output", type=Path)
    scan.add_argument("members", nargs="+", type=int)
    freqs = sub.add_parser("channel-frequencies", help="Offline 0094 edit: set or clear a receive-only channel slot")
    freqs.add_argument("source", type=Path)
    freqs.add_argument("output", type=Path)
    freqs.add_argument("--id", type=int, required=True)
    freqs.add_argument("--rx", type=mhz, required=True, help="RX frequency in MHz")
    freqs.add_argument("--tx", type=mhz, required=True, help="TX frequency in MHz (power remains Off)")
    delete = sub.add_parser("channel-delete", help="Offline 0094 edit: delete a receive-only slot, compact references")
    delete.add_argument("source", type=Path)
    delete.add_argument("output", type=Path)
    delete.add_argument("--id", type=int, required=True)
    add = sub.add_parser("channel-add", help="Offline 0094 edit: insert a receive-only channel using a template")
    add.add_argument("source", type=Path)
    add.add_argument("output", type=Path)
    add.add_argument("--id", type=int, required=True)
    add.add_argument("--template-id", type=int, required=True)
    add.add_argument("--rx", type=mhz, required=True, help="RX MHz")
    add.add_argument("--tx", type=mhz, required=True, help="TX MHz (power remains Off)")
    add.add_argument("--scan", action="store_true", help="Insert into ascending group 0 members")
    for p in (read, inspect):
        p.add_argument("--json", action="store_true", help="Print rows as JSON instead of table")
        p.add_argument("--schema", action="store_true", help="Report item index to stderr")
        p.add_argument("--try-layout", action="store_true",
                       help="Try the 0094/0095 field map on another DB version; results are provisional")
    args = parser.parse_args()
    try:
        if args.mode in ("scan-set", "channel-frequencies", "channel-delete", "channel-add"):
            image = Image.load(args.source)
            if args.mode == "scan-set":
                changes = set_scan_members(image, args.members)
            elif args.mode == "channel-frequencies":
                changes = set_channel_frequencies(image, args.id, args.rx, args.tx)
            elif args.mode == "channel-delete":
                changes = delete_channel(image, args.id)
            else:
                changes = add_channel(image, args.id, args.template_id, args.rx, args.tx, args.scan)
            save_edits(args.source, args.output, image, changes)
            show(Image.load(args.output), False, False)
            return 0
        if args.mode == "read":
            port = port_for(args)
            log_path = args.log or args.output.with_suffix(".wire.log")
            require(not args.output.exists(), f"Output already exists: {args.output}")
            require(args.output.resolve() != log_path.resolve(), "Output and log must be separate")
            with new_private_file(log_path) as log:
                notice(f"Device: {port} | output: {args.output} | transcript: {log_path}")
                line = LinuxSerial(port, log, args.baud)
                reader = Reader(line, args.boot_wait, args.timeout, args.entry)
                try:
                    image = reader.read_image(args.standard_only)
                    image.save(args.output)
                    notice(f"Saved {len(image.records)} checksummed records to {args.output}")
                finally:
                    try:
                        reader.leave()
                    finally:
                        line.close()
            # Capture remains available even if a newer DB layout is unsupported.
        else:
            image = Image.load(args.file)
        show(image, args.json, args.schema, args.try_layout)
        return 0
    except KeyboardInterrupt:
        notice("Interrupted.")
        return 130
    except (ProbeError, OSError, ValueError, KeyError) as e:
        notice(f"Error: {e}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
