#!/usr/bin/env python3
"""Experimental TM8100 read preflight and DBVer 0089 unchanged-personality round trip.

Default: read and back up only (the radio is reset). --apply enables a full
rewrite of the fresh live configuration and independent post-reset readback.
No external image input, frequency modification or firmware commands.
"""
from __future__ import annotations

import argparse
import os
from pathlib import Path
from dataclasses import dataclass
import sys
import time

from tm8100_probe import (
    Image, LinuxSerial, ProbeError, Reader, Record, new_private_file,
    notice, positive, require,
)

MODEL = "TMAB12-H600_0102"
FIRMWARE = "QMA1F_std_02.09.00.03"
VERSIONS = "0089,0084"
INIT = b"i51350125\r"
# Payload byte counts, not a dump or RF settings. First hardware test is
# intentionally limited to the shape of the successful OEM transaction.
LENGTHS = {int(k, 16): int(v) for k, v in (
    entry.split(":") for entry in (
        "01:371 02:2051 03:109 04:63 05:191 07:17 09:21 0A:63 0F:10 "
        "10:23 11:2 12:22 14:2 15:25 16:1 18:11 19:12 1D:14 1E:117 "
        "1F:10 22:12 24:6 26:2 27:2 2C:7 30:85 31:56 32:3 33:15 "
        "34:5 35:15 37:219 38:60 39:4 3A:1 3B:19 3C:241 41:2 43:1 "
        "44:15 45:21 48:8 4A:758 4B:14 4C:8 4D:4 4E:30"
    ).split()
)}
EMPTY = set(bytes.fromhex("20 25 3D 3F 40 42 50 51"))
READ_ORDER = sorted(LENGTHS.keys() | EMPTY)
IDENTITY = {"model": MODEL, "firmware": FIRMWARE, "versions": VERSIONS}


# The VHF DBVer 0094 image was independently read using the native probe.
# These are only identity fields and observed lengths, not RF payloads.
VHF_IDENTITY = {
    "model": "TMAB12-B100_0201",
    "firmware": "QMA1F_std_02.18.00.00",
    "versions": "0094,0086",
}
VHF_LENGTHS = {int(k, 16): int(v) for k, v in (
    entry.split(":") for entry in (
        "01:392 02:2282 03:114 04:63 05:114 07:10 09:37 0A:63 0F:10 "
        "10:23 11:2 12:5 14:2 15:25 16:1 18:6 19:12 1E:3 22:13 "
        "24:6 26:3 27:2 2C:7 32:8 33:15 34:5 35:15 37:216 38:56 39:8 "
        "3A:1 3B:20 3C:241 41:2 43:1 44:15 45:21 48:9 4A:758 4B:14 "
        "4C:8 4D:4 4E:31 52:1 53:2"
    ).split()
)}
VHF_EMPTY = set(bytes.fromhex("1D 1F 20 25 30 31 3D 3F 40 42 4F 50 51"))


@dataclass(frozen=True)
class ReadProfile:
    identity: dict[str, str]
    lengths: dict[int, int]
    empty: set[int]
    record_count: int
    writable: bool

    @property
    def versions(self) -> tuple[str, str]:
        primary, secondary = self.identity["versions"].split(",")
        return primary, secondary


UHF = ReadProfile(IDENTITY, LENGTHS, EMPTY, 175, True)
VHF = ReadProfile(VHF_IDENTITY, VHF_LENGTHS, VHF_EMPTY, 174, False)
READ_PROFILES = (UHF, VHF)


def select_profile(actual: dict[str, str]) -> ReadProfile:
    for profile in READ_PROFILES:
        if all(actual.get(k) == value for k, value in profile.identity.items()):
            return profile
    raise ProbeError(f"Unsupported identity: {actual!r}")


def version_record(section: int, version: str) -> Record:
    return Record(section, 0, int(version).to_bytes(2, "little"))


class RoundtripSerial(LinuxSerial):
    """Explicitly allow only observed programming commands for this test."""
    armed = False

    def send(self, command: bytes) -> None:
        if command in (b"p00\r", b"p01\r"):
            self._send(command)
        elif command in (b"b\r", INIT, b"e\r") or command.startswith(b"w"):
            require(self.armed, "Write command attempted without --apply and preflight")
            if command.startswith(b"w"):
                require(command.endswith(b"\r"), "Missing record terminator")
                record = Record.parse(command[1:-1])
                require(record.section in LENGTHS and 0 < len(record.payload) <= 32,
                        "Record is outside the captured configuration profile")
            self._send(command)
        else:
            super().send(command)


class CPSReader(Reader):
    """Read the exact OEM page and section list, including empty sections."""
    def request(self, command: str) -> bytes:
        answer = super().request(command)
        time.sleep(0.2)  # OEM capture waited about 200 ms after each reply.
        return answer

    def expect_prompt(self, command: str) -> None:
        answer = self.request(command)
        require(answer == b"", f"{command[:1]}: expected bare prompt, got {answer[:100]!r}")

    def section(self, section: int) -> list[Record]:
        body = self.request(f"r{section:02X}")
        if not body:
            return []
        require(body.endswith(b"\r"), f"r{section:02X}: incomplete record")
        result = [Record.parse(row) for row in body[:-1].split(b"\r")]
        require(all(r.section == section and r.index == i for i, r in enumerate(result)),
                f"r{section:02X}: wrong section or non-contiguous records")
        return result

    def read_oem_image(self, *, write_requested: bool = False) -> Image:
        self.connect()
        ident = self.section(0)
        actual = Image(ident).identity()
        profile = select_profile(actual)
        require(not write_requested or profile.writable,
                "This model/firmware is read-only; no write is authorised")
        primary, secondary_version = profile.versions
        notice(f"Matched DBVer {primary} profile ({'rewrite-capable' if profile.writable else 'read-only'}).")
        self.expect_prompt("p01")
        version = self.section(0x27)
        require(version == [version_record(0x27, primary)], "Wrong page 01 version")
        self.expect_prompt("p00")
        secondary = self.section(0x2F)
        require(secondary == [version_record(0x2F, secondary_version)], "Wrong page 00 version")
        self.expect_prompt("p01")
        records = list(ident)
        read_order = sorted(profile.lengths.keys() | profile.empty)
        for i, section in enumerate(read_order, 1):
            block = self.section(section)
            require(sum(len(r.payload) for r in block) == profile.lengths.get(section, 0),
                    f"r{section:02X}: unexpected length; unsupported configuration shape")
            records.extend(block)
            notice(f"[{i:02d}/{len(read_order):02d}] item {section:02X}: {len(block)} records")
        image = Image(records)
        require(image.sections[0x27] == version, "Version changed during read")
        validate_read_profile(image, profile)
        return image

    def finish(self) -> None:
        require(self.latched, "No confirmed programming session")
        self.latched = False  # no automatic second reset if acknowledgement is lost
        self.line.send(b"^")
        self.until(b"v", time.monotonic() + self.timeout)
        notice("Reset acknowledged.")


def validate_read_profile(image: Image, profile: ReadProfile) -> list[Record]:
    actual = image.identity()
    require(all(actual.get(k) == v for k, v in profile.identity.items()),
            "Unsupported model/firmware/version")
    require(set(image.sections) == {0} | profile.lengths.keys(), "Unexpected populated sections")
    require(set(image.items()) == (profile.lengths.keys() | profile.empty) - {1, 2},
            "Unexpected item descriptor set")
    primary, _ = profile.versions
    require(image.version() == primary, "Wrong database version")
    require(image.sections[0x27] == [version_record(0x27, primary)],
            "Wrong configuration version record")
    for section, expected in profile.lengths.items():
        payload = image.payload(section)
        require(len(payload) == expected, f"Item {section:02X}: wrong byte count")
        require([len(r.payload) for r in image.sections[section]] ==
                [min(32, expected - offset) for offset in range(0, expected, 32)],
                f"Item {section:02X}: unexpected record segmentation")
    records = [r for r in image.records if r.section != 0]
    require(len(records) == profile.record_count, "Unexpected number of records")
    return records


def validate_profile(image: Image) -> list[Record]:
    """The writer stays restricted to the original hardware-tested profile."""
    return validate_read_profile(image, UHF)


def save_verified(image: Image, destination: Path) -> None:
    image.save(destination)  # exclusive create, mode 0600
    with destination.open("rb") as f:
        os.fsync(f.fileno())
    require(Image.load(destination).records == image.records, "Backup verification failed")
    fd = os.open(destination.parent, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)
    notice(f"Saved and re-read {len(image.records)} records: {destination}")


def rewrite(reader: CPSReader, image: Image) -> None:
    records = validate_profile(image)
    require(reader.section(0x22) == image.sections[0x22],
            "Preflight r22 changed; no write attempted")
    # Once begin is attempted, even a timeout can leave the radio in an
    # unknown transaction state. Never auto-reset or blindly retry there.
    reader.latched = False
    reader.line.armed = True
    try:
        reader.expect_prompt("b")
        reader.expect_prompt(INIT[:-1].decode("ascii"))
        for i, record in enumerate(records, 1):
            reader.expect_prompt("w" + record.line())
            notice(f"[{i:03d}/{len(records):03d}] acknowledged "
                   f"{record.section:02X}/{record.index:02X}")
        reader.expect_prompt("e")
    except BaseException:
        notice("Programming state uncertain. No automatic retry/reset. Keep power on; "
               "inspect the wire log and use the OEM PA/recovery procedure.")
        raise
    finally:
        reader.line.armed = False
    reader.latched = True
    notice("End command acknowledged; readback is still required.")


def run(args) -> None:
    backup = args.backup
    verified = backup.with_name(backup.stem + ".verified.m8p")
    log_path = backup.with_name(backup.stem + ".wire.log")
    paths = [backup, log_path] + ([verified] if args.apply else [])
    require(len({p.resolve() for p in paths}) == len(paths), "Output paths overlap")
    require(not any(p.exists() for p in paths), "Output already exists; choose a new backup name")
    with new_private_file(log_path) as log:
        line = RoundtripSerial(args.port, log, 19200)
        reader = CPSReader(line, args.boot_wait, args.timeout, "reset")
        try:
            before = reader.read_oem_image(write_requested=args.apply)
            save_verified(before, backup)
            if not args.apply:
                reader.finish()
                notice("Read-only preflight passed. No configuration write sent.")
                return
            notice("Explicit --apply: rewriting the live, unchanged configuration only.")
            rewrite(reader, before)
            reader.finish()
            time.sleep(3)
            reader = CPSReader(line, args.boot_wait, args.timeout, "reset")
            after = reader.read_oem_image(write_requested=True)
            save_verified(after, verified)
            require(before.sections[0] == after.sections[0], "Identity differs after restart")
            expected = validate_profile(before)
            actual = validate_profile(after)
            require(expected == actual, "Readback differs; preserve both images and wire log")
            reader.finish()
            notice("SUCCESS: all 175 configuration records match after reset and full readback.")
        finally:
            try:
                reader.leave()
            finally:
                line.close()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", required=True, help="Exclusive physical programming serial port")
    parser.add_argument("--backup", required=True, type=Path, help="New backup .m8p file")
    parser.add_argument("--boot-wait", type=positive, default=30)
    parser.add_argument("--timeout", type=positive, default=10)
    parser.add_argument("--apply", action="store_true", help="Actually rewrite the live personality")
    args = parser.parse_args()
    try:
        run(args)
    except KeyboardInterrupt:
        notice("Interrupted. Preserve backup and log; confirm radio state.")
        return 130
    except (ProbeError, OSError, ValueError, TimeoutError) as e:
        notice(f"Error: {e}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
