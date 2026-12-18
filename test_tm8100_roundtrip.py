"""Synthetic fixtures only: no private personality files or real serial ports."""
from argparse import Namespace
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch, Mock

import tm8100_roundtrip as rt
from tm8100_probe import Image, Record, ProbeError


def synthetic_image(profile=rt.UHF):
    records = [
        Record(0, 0, profile.identity["model"].encode()),
        Record(0, 1, profile.identity["firmware"].encode()),
        Record(0, 2, profile.identity["versions"].encode()),
        Record(0, 3, b"TEST"),
        Record(0, 4, b"TEST"),
    ]
    descriptors = b"".join(
        bytes((k,)) + bytes(6)
        for k in sorted((profile.lengths.keys() | profile.empty) - {1, 2})
    )
    for section, size in profile.lengths.items():
        data = (descriptors if section == 1 else rt.version_record(0x27, profile.versions[0]).payload if section == 0x27
                else bytes([section]) * size)
        records.extend(Record(section, i // 32, data[i:i+32])
                       for i in range(0, len(data), 32))
    return Image(records)


class FakeSerial:
    def __init__(self, backup, *, fail=None, changed=False, image=None):
        self.image = image or synthetic_image()
        self.backup = backup
        self.fail = fail
        self.changed = changed
        self.commands = []
        self.pending = b""
        self.armed = False
        self.reads = 0
        self.page = None

    def send(self, cmd):
        self.commands.append(cmd)
        if cmd == b"^":
            self.pending = b"v"
        elif cmd == b"#":
            self.pending = b">"
        elif cmd == b"ld\r":
            self.pending = b"{C05}\r>"
        elif cmd == b"d00\r":
            self.pending = b"{C01}\r>"
        elif cmd in (b"p00\r", b"p01\r"):
            self.page = cmd[2]
            self.pending = b">"
        elif cmd.startswith(b"r"):
            section = int(cmd[1:3], 16)
            if section == 0:
                self.reads += 1
            if section == 0x2F:
                assert self.page == ord("0")
                records = [rt.version_record(0x2F, self.image.identity()["versions"].split(",")[1])]
            else:
                if section:
                    assert self.page == ord("1")
                records = self.image.sections.get(section, [])
            if self.changed and section == 5 and self.reads > 1:
                records = [Record(records[0].section, records[0].index,
                                  b"\x00" + records[0].payload[1:])] + records[1:]
            self.pending = b"".join(r.line().encode() + b"\r" for r in records) + b">"
        elif cmd in (b"b\r", rt.INIT, b"e\r") or cmd.startswith(b"w"):
            assert self.armed
            assert Image.load(self.backup).records == self.image.records
            self.pending = b"{CFF}\r>" if self.fail and cmd.startswith(self.fail) else b">"
        else:
            raise AssertionError(cmd)

    def receive(self, deadline):
        if not self.pending:
            raise TimeoutError("simulated silence")
        answer, self.pending = self.pending, b""
        return answer

    def close(self):
        pass


class RoundtripTests(unittest.TestCase):
    def execute(self, directory, *, apply=True, fail=None, changed=False, image=None):
        backup = Path(directory) / "test.m8p"
        line = FakeSerial(backup, fail=fail, changed=changed, image=image)
        args = Namespace(port="/dev/null", backup=backup, boot_wait=1, timeout=1, apply=apply)
        with patch.object(rt, "RoundtripSerial", return_value=line), \
             patch.object(rt.time, "sleep"), patch.object(rt, "notice"):
            try:
                rt.run(args)
            except ProbeError as exc:
                return line.commands, str(exc)
        return line.commands, None

    def test_read_only(self):
        with TemporaryDirectory() as tmp:
            commands, err = self.execute(tmp, apply=False)
            self.assertIsNone(err)
            self.assertFalse(any(c.startswith((b"w", b"b", b"i", b"e")) for c in commands))
            self.assertTrue((Path(tmp) / "test.m8p").exists())

    def test_apply_exact_oem_commands_and_readback(self):
        with TemporaryDirectory() as tmp:
            commands, err = self.execute(tmp)
            self.assertIsNone(err)
            index = commands.index(b"b\r")
            self.assertEqual(commands[index-1], b"r22\r")
            expected = [b"w" + r.line().encode() + b"\r"
                        for r in synthetic_image().records if r.section]
            self.assertEqual(len(expected), 175)
            self.assertEqual(commands[index:index+178], [b"b\r", rt.INIT]+expected+[b"e\r"])
            self.assertEqual(commands[index+178], b"^")
            self.assertEqual(commands.count(b"r00\r"), 2)
            self.assertTrue((Path(tmp) / "test.verified.m8p").exists())

    def test_bad_ack_stops_without_commit_or_reset(self):
        with TemporaryDirectory() as tmp:
            commands, err = self.execute(tmp, fail=b"w")
            self.assertIn("expected bare prompt", err)
            self.assertEqual(commands.count(b"^"), 1)
            self.assertEqual(len([c for c in commands if c.startswith(b"w")]), 1)
            self.assertNotIn(b"e\r", commands)

    def test_begin_failure_no_reset(self):
        with TemporaryDirectory() as tmp:
            commands, err = self.execute(tmp, fail=b"b")
            self.assertIsNotNone(err)
            self.assertEqual(commands.count(b"^"), 1)
            self.assertNotIn(rt.INIT, commands)

    def test_readback_diff_detected(self):
        with TemporaryDirectory() as tmp:
            commands, err = self.execute(tmp, changed=True)
            self.assertIn("Readback differs", err)
            self.assertTrue((Path(tmp) / "test.verified.m8p").exists())

    def test_unrecognised_identity_refused(self):
        records = synthetic_image().records
        records[0] = Record(0, 0, b"TMAB99-TEST")
        with TemporaryDirectory() as tmp:
            commands, err = self.execute(tmp, image=Image(records))
            self.assertIn("Unsupported identity", err)
            self.assertNotIn(b"b\r", commands)

    def test_vhf_read_only_profile(self):
        image = synthetic_image(rt.VHF)
        with TemporaryDirectory() as tmp:
            commands, err = self.execute(tmp, apply=False, image=image)
            self.assertIsNone(err)
            self.assertEqual(Image.load(Path(tmp) / "test.m8p").records, image.records)
            self.assertEqual(len(rt.validate_read_profile(image, rt.VHF)), 174)
            self.assertIn(b"r4F\r", commands)
            self.assertIn(b"r53\r", commands)
            self.assertFalse(any(c.startswith((b"w", b"b", b"i", b"e")) for c in commands))

    def test_vhf_apply_rejected_early(self):
        image = synthetic_image(rt.VHF)
        with TemporaryDirectory() as tmp:
            commands, err = self.execute(tmp, apply=True, image=image)
            self.assertIn("read-only", err)
            self.assertNotIn(b"p01\r", commands)
            self.assertFalse(any(c.startswith((b"w", b"b", b"i", b"e")) for c in commands))
            self.assertFalse((Path(tmp) / "test.m8p").exists())

    def test_vhf_writer_guard_cannot_be_bypassed_via_rewrite(self):
        reader = Mock()
        with self.assertRaises(ProbeError):
            rt.rewrite(reader, synthetic_image(rt.VHF))
        reader.section.assert_not_called()
        reader.expect_prompt.assert_not_called()

    def test_transport_write_allowlist(self):
        line = object.__new__(rt.RoundtripSerial)
        line._send = Mock()
        with self.assertRaises(ProbeError):
            line.send(b"b\r")
        line.armed = True
        with self.assertRaises(ProbeError):
            line.send(b"i00000000\r")
        with self.assertRaises(ProbeError):
            line.send(b"w" + Record(0, 0, b"identity").line().encode() + b"\r")
        line._send.assert_not_called()


if __name__ == "__main__":
    unittest.main()
