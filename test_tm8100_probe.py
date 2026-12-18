"""Local protocol and decoder tests; no radio hardware required."""
from __future__ import annotations

import json
from pathlib import Path
import os
import pty
import select
import subprocess
import sys
import tempfile
import termios
import threading
import unittest

from tm8100_probe import Image, Item, ProbeError, Reader, Record, decode, field, set_scan_members, set_channel_frequencies, save_edits, delete_channel, add_channel

SCRIPT = Path(__file__).with_name("tm8100_probe.py")


def pack(rows, width):
    return sum(row << (n * width) for n, row in enumerate(rows)).to_bytes(
        (len(rows) * width + 7) // 8, "little"
    )


def blocks(section, payload):
    return [Record(section, n // 32, payload[n:n+32]) for n in range(0, len(payload), 32)]


def fixture():
    # Synthetic channel IDs 3 and 27 with non-identity record ordering;
    # group candidate at ID 85. This tests the derived layout, not RF hardware.
    ch_a = (456_125_000 << 16) | (456_125_000 << 48) | (1 << 88) | (2 << 109)
    ch_b = (457_150_000 << 16) | (458_175_000 << 48) | (2 << 80) | (2 << 86) | (4 << 109)
    cib = [(1 << 1) | (3 << 8), (0 << 1) | (27 << 8), 1 | (85 << 8)]
    definitions = [
        (5, 181, 2), (7, 15, 3), (0x10, 40, 1), (0x12, 16, 2),
        (0x27, 12, 1), (0x32, 12, 1), (0x3D, 9, 1),
    ]
    meta = b"".join(bytes([section]) + width.to_bytes(2, "little")
                    + count.to_bytes(2, "little") + b"\0\0"
                    for section, width, count in definitions)
    records = [
        Record(0, 0, b"TMAB11-TEST"),
        Record(0, 1, b"TEST_FIRMWARE"),
        Record(0, 2, b"0094,0086"),
        Record(0, 5, b"00000000"),
    ]
    for section, data in [(1, meta), (5, pack([ch_a, ch_b], 181)),
                          (7, pack(cib, 15)), (0x10, b"\0"*5),
                          (0x12, b"\0"*4), (0x27, b"\x5e\0"),
                          (0x32, pack([1230], 12)), (0x3D, pack([0o23], 9))]:
        records.extend(blocks(section, data))
    return Image(records)


class FakeRadio:
    def __init__(self, fd, image, *, corrupt=False):
        self.fd = fd
        self.image = image
        self.corrupt = corrupt
        self.commands = []
        self.stop = threading.Event()
        self.error = None
        self.worker = threading.Thread(target=self.run, daemon=True)

    def run(self):
        buf = bytearray()
        try:
            while not self.stop.is_set():
                if not select.select([self.fd], [], [], 0.05)[0]:
                    continue
                data = os.read(self.fd, 4096)
                if not data:
                    break
                buf.extend(data)
                while buf:
                    if buf[0] in (ord("^"), ord("#")):
                        cmd = bytes(buf[:1]); del buf[:1]
                    elif b"\r" in buf:
                        n = buf.index(ord("\r")) + 1
                        cmd = bytes(buf[:n]); del buf[:n]
                    else:
                        break
                    self.commands.append(cmd)
                    if cmd == b"^":
                        response = b"v"
                    elif cmd == b"#":
                        response = b">"
                    elif cmd == b"ld\r":
                        response = b"{C05}\r>"
                    elif cmd == b"d00\r":
                        response = b"{C01}\r>"
                    elif cmd.startswith(b"r"):
                        section = int(cmd[1:3], 16)
                        lines = [r.line().encode() for r in self.image.sections.get(section, [])]
                        if section == 5 and self.corrupt:
                            lines[0] = lines[0][:-2] + b"00"
                        response = b"".join(line + b"\r" for line in lines) + b">"
                    else:
                        raise AssertionError(f"Non-read command: {cmd!r}")
                    # Fragment the response across multiple serial writes.
                    for i in range(0, len(response), 13):
                        os.write(self.fd, response[i:i+13])
        except OSError:
            pass
        except BaseException as e:
            self.error = e


class ProbeTests(unittest.TestCase):
    def test_meta_and_bit_layout(self):
        image = fixture()
        self.assertEqual(image.items()[5], Item(181, 2, 0))
        rows = decode(image)
        self.assertEqual([r["id"] for r in rows], [3, 27, 85])
        self.assertEqual(rows[0]["record"], 1)
        self.assertEqual(rows[0]["rx_hz"], 458_175_000)
        self.assertEqual(rows[0]["tx_tone"], "D023")
        self.assertEqual(rows[1]["rx_tone"], "C123.0")
        self.assertEqual(rows[2]["type"], "Scan/vote?")
        self.assertIsNone(rows[2]["rx_hz"])

    def test_record_checksum(self):
        line = Record(0x27, 0, b"\x5e\0").line().encode()
        self.assertEqual(Record.parse(line).payload, b"\x5e\0")
        with self.assertRaises(ProbeError):
            Record.parse(line[:-2] + b"00")

    def test_unknown_db_refused(self):
        image = fixture()
        records = [r for r in image.records if r.section != 0x27]
        records.append(Record(0x27, 0, b"\x56\0"))
        with self.assertRaisesRegex(ProbeError, "not mapped"):
            decode(Image(records))

    def test_missing_index_does_not_guess(self):
        image = fixture()
        records = [r for r in image.records if r.section != 7]
        with self.assertRaisesRegex(ProbeError, "expected"):
            decode(Image(records))

    def capture(self, corrupt=False, entry="direct"):
        master, slave = pty.openpty()
        radio = FakeRadio(master, fixture(), corrupt=corrupt)
        radio.worker.start()
        try:
            with tempfile.TemporaryDirectory() as tmp:
                path = Path(tmp) / "test.m8p"
                config = Path(tmp) / "radios.toml"
                config.write_text(f'[radio4]\ndevice = "{os.ttyname(slave)}"\n')
                commands = [sys.executable, str(SCRIPT), "read", "--config", str(config),
                            "--output", str(path), "--entry", entry, "--boot-wait", "3", "--timeout", "2", "--json"]
                run = subprocess.run(commands, capture_output=True, text=True, timeout=12)
                self.assertTrue(path.with_suffix(".wire.log").exists())
                if corrupt:
                    self.assertNotEqual(run.returncode, 0)
                    self.assertIn("bad checksum", run.stderr)
                    self.assertFalse(path.exists())
                else:
                    self.assertEqual(run.returncode, 0, run.stderr)
                    self.assertEqual(Image.load(path).records, fixture().records)
                    self.assertEqual([r["id"] for r in json.loads(run.stdout)], [3, 27, 85])
                    self.assertIn(b"r10\r", radio.commands)
                    self.assertIn(b"r12\r", radio.commands)
                    self.assertIn(b"r3D\r", radio.commands)
                    read = subprocess.run([sys.executable, str(SCRIPT), "inspect", str(path), "--json"],
                                          capture_output=True, text=True, timeout=3)
                    self.assertEqual(read.returncode, 0, read.stderr)
                    self.assertEqual(json.loads(read.stdout), json.loads(run.stdout))
                expected = ([b"^"] if entry == "reset" else []) + [b"#", b"ld\r", b"d00\r"]
                self.assertEqual(radio.commands[:len(expected)], expected)
                self.assertEqual(radio.commands.count(b"^"), 2 if entry == "reset" else 1)
                self.assertEqual(radio.commands[-1], b"^")
                self.assertIsNone(radio.error)
        finally:
            radio.stop.set()
            radio.worker.join(timeout=1)
            os.close(slave)
            os.close(master)

    def test_capture_and_decode_over_real_pty(self):
        self.capture()

    def test_single_reset_entry_over_pty(self):
        self.capture(entry="reset")

    def test_no_response_never_repeats_reset(self):
        class SilentLine:
            def __init__(self):
                self.commands = []
            def send(self, cmd):
                self.commands.append(cmd)
            def receive(self, deadline):
                raise TimeoutError("silent")
        for entry, expected in (("direct", [b"#"]), ("reset", [b"^"]), ("boot", [])):
            with self.subTest(entry=entry):
                line = SilentLine()
                reader = Reader(line, 0.01, 0.01, entry)
                with self.assertRaises(ProbeError):
                    reader.connect()
                reader.leave()
                self.assertEqual(line.commands, expected)

    def test_passive_boot_and_login(self):
        class BootLine:
            def __init__(self, replies):
                self.commands = []
                self.replies = iter(replies)
            def send(self, cmd):
                self.commands.append(cmd)
            def receive(self, deadline):
                return next(self.replies)
        for initial, expected in ((b"v", [b"#"]), (b">", [])):
            with self.subTest(initial=initial):
                replies = [initial] + ([b">"] if initial == b"v" else []) + [b"{C05}\r>", b"{C01}\r>", b"v"]
                line = BootLine(replies)
                reader = Reader(line, 0.01, 0.01, "boot")
                reader.connect()
                reader.leave()
                self.assertEqual(line.commands, expected + [b"ld\r", b"d00\r", b"^"])

    def test_unconfirmed_login_does_not_reset(self):
        class WrongMode:
            def __init__(self):
                self.commands = []
                self.replies = iter((b">", b"unexpected>"))
            def send(self, cmd):
                self.commands.append(cmd)
            def receive(self, deadline):
                return next(self.replies)
        line = WrongMode()
        reader = Reader(line, 0.01, 0.01, "direct")
        with self.assertRaisesRegex(ProbeError, "Unexpected login"):
            reader.connect()
        reader.leave()
        self.assertEqual(line.commands, [b"#", b"ld\r"])

    def test_catch_stops_when_ccdi_returns(self):
        class NormalLine:
            def __init__(self):
                self.commands = []
                self.replies = iter([b"\r", b"p031", b"F086", b"\r."])
            def send(self, cmd):
                self.commands.append(cmd)
            def receive(self, deadline):
                return next(self.replies)
        line = NormalLine()
        reader = Reader(line, 0.2, 0.1, "catch")
        with self.assertRaisesRegex(ProbeError, "Normal CCDI"):
            reader.connect()
        reader.leave()
        self.assertEqual(line.commands, [b"#"])

    def test_catch_reaches_prompt_and_exits_once(self):
        class BootLine:
            def __init__(self):
                self.commands = []
                self.replies = iter([TimeoutError("no answer"), b">", b"{C05}\r>", b"{C01}\r>", b"v"])
            def send(self, cmd):
                self.commands.append(cmd)
            def receive(self, deadline):
                value = next(self.replies)
                if isinstance(value, Exception):
                    raise value
                return value
        line = BootLine()
        reader = Reader(line, 0.2, 0.1, "catch")
        reader.connect()
        reader.leave()
        self.assertEqual(line.commands, [b"#", b"#", b"ld\r", b"d00\r", b"^"])

    def test_catch_does_not_reset_when_silent(self):
        import time
        class SilentLine:
            def __init__(self):
                self.commands = []
            def send(self, cmd):
                self.commands.append(cmd)
            def receive(self, deadline):
                time.sleep(max(0, deadline - time.monotonic()))
                raise TimeoutError("silent")
        line = SilentLine()
        reader = Reader(line, 0.23, 0.1, "catch")
        with self.assertRaisesRegex(ProbeError, "bounded boot-entry"):
            reader.connect()
        reader.leave()
        self.assertEqual(line.commands, [b"#"] * 3)

    def test_0089_old_record_width_and_group(self):
        old_rf = [(456_125_000 << 16) | (456_125_000 << 48),
                  (457_150_000 << 16) | (458_175_000 << 48)]
        directory = [(3 << 8), (1 << 1) | (7 << 8)]
        defs = [(5, 169, 2), (7, 15, 2), (0x10, 184, 1), (0x11, 9, 1),
                (0x12, 19, 2), (0x27, 12, 1)]
        meta = b"".join(bytes([section]) + width.to_bytes(2, "little")
                        + count.to_bytes(2, "little") + b"\0\0"
                        for section, width, count in defs)
        records = [Record(0, 0, b"TMAB11-TEST")]
        for section, data in [(1, meta), (5, pack(old_rf, 169)),
                              (7, pack(directory, 15)), (0x10, bytes(23)),
                              (0x11, pack([0x101], 9)),
                              (0x12, pack([0x800, 0x10], 19)),
                              (0x27, pack([89], 12))]:
            records.extend(blocks(section, data))
        rows = decode(Image(records))
        self.assertEqual([row["id"] for row in rows], [0, 3, 7])
        self.assertEqual(rows[2]["rx_hz"], 458_175_000)
        self.assertEqual(rows[2]["power"], "Off")
        self.assertEqual(rows[0]["members"], [3, 7])
        self.assertEqual(rows[0]["candidate_id"], 0)
        # A broken ring must never produce a believable group.
        bad = [r for r in records if r.section != 0x12] + blocks(0x12, pack([0, 0x10], 19))
        self.assertEqual(len(decode(Image(bad))), 2)

    def test_offline_edits_do_not_resize_channel_slots(self):
        ch1 = (456_125_000 << 16) | (456_125_000 << 48) | 0xee00
        ch2 = (457_150_000 << 16) | (458_175_000 << 48) | 0xee00
        descriptors = [(5, 181, 2), (7, 15, 2), (0x10, 184, 1),
                       (0x11, 9, 1), (0x12, 19, 2), (0x27, 12, 1)]
        meta = b"".join(bytes([section]) + width.to_bytes(2, "little")
                        + count.to_bytes(2, "little") + b"\0\0"
                        for section, width, count in descriptors)
        records = [Record(0, 0, b"TMAB11-TEST")]
        for section, data in [(1, meta), (5, pack([ch1, ch2], 181)),
                              (7, pack([0x100, 0x202], 15)),
                              (0x10, bytes(23)), (0x11, pack([0x101], 9)),
                              (0x12, pack([0x800, 0x10], 19)),
                              (0x27, pack([94], 12))]:
            records.extend(blocks(section, data))
        image = Image(records)
        with tempfile.TemporaryDirectory() as d:
            source = Path(d) / "source.m8p"
            image.save(source)
            image = Image.load(source)
            with self.assertRaisesRegex(ProbeError, "First member"):
                set_scan_members(image, [2])
            edits = set_scan_members(image, [1])
            self.assertEqual(set(edits), {1, 0x12})
            trimmed = Path(d) / "trimmed.m8p"
            save_edits(source, trimmed, image, edits)
            a = Image.load(trimmed)
            self.assertEqual(decode(a)[0]["members"], [1])
            self.assertEqual(a.payload(5), image.payload(5))
            edits = set_channel_frequencies(image, 2, 0, 0)
            cleared = Path(d) / "cleared.m8p"
            save_edits(source, cleared, image, edits)
            b = Image.load(cleared)
            self.assertEqual(b.payload(7), image.payload(7))
            self.assertEqual(b.payload(0x12), image.payload(0x12))
            self.assertEqual(b.table(5, 181), [ch1, 0xee00])
            self.assertEqual(decode(b)[2]["type"], "Empty")
            restored = set_channel_frequencies(b, 2, 458_175_000, 457_150_000)
            self.assertEqual(restored[5], image.payload(5))

    def test_offline_delete_and_inverse_add(self):
        rows = [(456_125_000 << 16) | (456_125_000 << 48) | 0xee00,
                (457_150_000 << 16) | (458_175_000 << 48) | 0xee00,
                (459_000_000 << 16) | (459_000_000 << 48) | 0xee00]
        descriptors = [(5, 181, 3), (7, 15, 3), (0x10, 184, 1),
                       (0x11, 9, 1), (0x12, 19, 3), (0x27, 12, 1)]
        meta = b"".join(bytes([section]) + width.to_bytes(2, "little")
                        + count.to_bytes(2, "little") + b"\0\0"
                        for section, width, count in descriptors)
        records = [Record(0, 0, b"TMAB11-TEST")]
        for section, data in [(1, meta), (5, pack(rows, 181)), (7, pack([0x100, 0x202, 0x304], 15)),
                              (0x10, bytes(23)), (0x11, pack([0x101], 9)),
                              (0x12, pack([0x800, 0x1010, 0x20], 19)), (0x27, pack([94], 12))]:
            records.extend(blocks(section, data))
        with tempfile.TemporaryDirectory() as d:
            source = Path(d) / "source.m8p"
            Image(records).save(source)
            original = Image.load(source)
            with self.assertRaisesRegex(ProbeError, "first scan member"):
                delete_channel(original, 1)
            deleted = Path(d) / "deleted.m8p"
            save_edits(source, deleted, original, delete_channel(original, 2))
            result = Image.load(deleted)
            self.assertEqual(result.table(5, 181), [rows[0], rows[2]])
            self.assertEqual(result.table(7, 15), [0x100, 0x302])
            self.assertEqual(decode(result)[0]["members"], [1, 3])
            restored = Path(d) / "restored.m8p"
            edits = add_channel(result, 2, 3, 458_175_000, 457_150_000, True)
            save_edits(deleted, restored, result, edits)
            self.assertEqual(restored.read_bytes(), source.read_bytes())

    def test_checksum_failure_exits_session(self):
        self.capture(corrupt=True)


if __name__ == "__main__":
    unittest.main()
