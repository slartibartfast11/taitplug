#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2026 taitplug contributors
# Original MIT copyright and permission notice: see LICENSE-MIT.
"""Experimental Tait TM8200 DBVer 0062 scan group editor (Python 3.11+).

Read-only inspection and copy-on-write creation/editing of scan groups.
No serial/radio access. No channel or RF configuration changes.
"""
from __future__ import annotations

import argparse
from dataclasses import dataclass
import json
from pathlib import Path
import re
import sys
import tomllib


def require(condition, message):
    if not condition:
        raise ValueError(message)


def bits(value, offset, width):
    return (value >> offset) & ((1 << width) - 1)


def unpack_records(data, width, count):
    require(len(data) == (width * count + 7) // 8, f"Bad {width}-bit table length")
    value = int.from_bytes(data, "little")
    require(value >> (width * count) == 0, f"Unexpected padding in {width}-bit table")
    return [bits(value, i * width, width) for i in range(count)]


def pack_records(records, width):
    value = 0
    for i, record in enumerate(records):
        require(0 <= record < 1 << width, "Record overflow")
        value |= record << (i * width)
    return value.to_bytes((len(records) * width + 7) // 8, "little")


class Personality:
    def __init__(self, data):
        self.data = data
        self.lines = data.splitlines(keepends=True)
        self.blocks = {}
        self.positions = {}
        part = None
        for i, line in enumerate(self.lines):
            s = line.rstrip(b"\r\n")
            match = re.fullmatch(rb"Partition Type = ([0-9A-Fa-f]{2})", s)
            if match:
                part = int(match[1], 16)
            elif re.fullmatch(rb"[0-9A-Fa-f]+", s):
                r = bytes.fromhex(s.decode("ascii"))
                require(part is not None and len(r) >= 4, f"Malformed line {i+1}")
                require(len(r) == r[2] + 4 and sum(r) % 256 == 0,
                        f"Invalid length/checksum on line {i+1}")
                key = (part, r[0])
                positions = self.positions.setdefault(key, [])
                require(r[1] == len(positions), f"Unexpected segment number at line {i+1}")
                require(not positions or positions[-1] == i - 1, "Non-contiguous block")
                positions.append(i)
                self.blocks[key] = self.blocks.get(key, b"") + r[3:-1]
        require(b"Radio=TM8000" in data.splitlines()
                and b"Tier=TM8200" in data.splitlines()
                and b"DBVer=0062" in data.splitlines(),
                "Only TM8200 DBVer 0062 is supported")
        require((1, 1) in self.blocks, "Missing partition 1 metadata")

    def block(self, number):
        return self.blocks.get((1, number), b"")

    def render(self, changes):
        """Replace only selected blocks, preserving every other input line."""
        changes = {k: v for k, v in changes.items() if self.blocks.get(k) != v}
        require(not (changes.keys() - self.blocks.keys()), "Cannot create a new block")
        replacement = {}
        skip = set()
        for key, data in changes.items():
            pos = self.positions[key]
            line = self.lines[pos[0]]
            ending = line[len(line.rstrip(b"\r\n")):]
            require(bool(ending), "Unterminated record")
            lines = []
            chunks = [data[i:i+255] for i in range(0, len(data), 255)] or [b""]
            require(len(chunks) <= 256, "Block too large")
            for index, payload in enumerate(chunks):
                record = bytes([key[1], index, len(payload)]) + payload
                record += bytes([(-sum(record)) & 255])
                lines.append(record.hex().upper().encode("ascii") + ending)
            replacement[pos[0]] = b"".join(lines)
            skip.update(pos[1:])
        return b"".join(replacement.get(i, line) for i, line in enumerate(self.lines) if i not in skip)


@dataclass(frozen=True)
class Channel:
    zone: int
    number: int
    label: str
    index: int


@dataclass(frozen=True)
class Group:
    id: int
    name: str
    slots: tuple[int, ...]
    unused: tuple[int, ...]


class ScanEditor:
    MAX_MEMBERS = 50  # Conservative limit demonstrated by supplied samples.

    def __init__(self, personality):
        self.personality = personality
        meta = personality.block(1)
        require(len(meta) % 7 == 0, "Unexpected metadata table size")
        self.meta = bytearray(meta)
        self.schema = {}
        for offset in range(0, len(meta), 7):
            key = meta[offset]
            require(key not in self.schema, "Duplicate metadata descriptor")
            self.schema[key] = (int.from_bytes(meta[offset+1:offset+3], "little"),
                                int.from_bytes(meta[offset+3:offset+5], "little"), offset)
        for key, width in [(7, 57), (16, 266), (18, 45)]:
            require(key in self.schema and self.schema[key][0] == width,
                    f"Unexpected block {key:02X} schema")
        self.labels, self.label_meta = self._labels()
        self.channels = []
        self.by_address = {}
        self.zone_names = {}
        for i, row in enumerate(self._table(7)):
            zone, num, label = bits(row, 0, 11), bits(row, 46, 11), bits(row, 34, 11)
            require(zone < len(self.labels) and label < len(self.labels), "Invalid channel label reference")
            require(bits(self.label_meta[zone], 0, 6) == 1, "Unexpected zone label type")
            require(bits(self.label_meta[label], 0, 6) == 2, "Unexpected channel label type")
            channel = Channel(zone, num, self.labels[label], i)
            require((zone, num) not in self.by_address, "Duplicate zone/channel number")
            self.channels.append(channel)
            self.by_address[zone, num] = i
            self.zone_names[zone] = self.labels[zone]
        self.defs = self._table(16)
        self.records = self._table(18)
        require(self.records and self.records[0] == 0, "Missing scan-list sentinel")
        self.groups = []
        for group_id, definition in enumerate(self.defs):
            head = bits(definition, 174, 12)
            require(head == bits(definition, 241, 12), f"Group {group_id}: head references differ")
            label = bits(definition, 196, 11)
            require(label < len(self.labels) and bits(self.label_meta[label], 0, 6) == 9,
                    "Unexpected group label reference")
            allocated = {i for i, r in enumerate(self.records) if i and bits(r, 0, 9) == group_id}
            slots = []
            here = head
            if head:
                while here not in slots:
                    require(here in allocated, f"Group {group_id}: invalid link")
                    row = self.records[here]
                    require(bits(row, 44, 1) == 1, "Unexpected membership flags")
                    require(bits(row, 9, 11) < len(self.channels), "Invalid scan channel index")
                    slots.append(here)
                    following = bits(row, 20, 12)
                    require(following in allocated and bits(self.records[following], 32, 12) == here,
                            f"Group {group_id}: broken next/previous link")
                    here = following
                require(here == head, f"Group {group_id}: ring does not return to head")
            unused = sorted(allocated - set(slots))
            for i in unused:
                require(self.records[i] == self.empty_row(group_id),
                        f"Group {group_id}: unrecognised detached record {i}")
            self.groups.append(Group(group_id, self.labels[label], tuple(slots), tuple(unused)))
        require(all(bits(r, 0, 9) < len(self.defs) for r in self.records[1:]),
                "Unknown membership group")

    def _table(self, key):
        width, count, _ = self.schema[key]
        return unpack_records(self.personality.block(key), width, count)

    def _labels(self):
        _, count, _ = self.schema[73]
        data = self.personality.block(73)
        value = int.from_bytes(data, "little")
        p = 0
        names, metadata = [], []
        for _ in range(count):
            size = bits(value, p, 8)
            require(p + 50 + size * 16 <= len(data) * 8, "Truncated label table")
            names.append(bits(value, p+8, size*16).to_bytes(size*2, "little").decode("utf-16le"))
            metadata.append(bits(value, p+8+size*16, 42))
            p += 50 + size*16
        require((p+7)//8 == len(data) and value >> p == 0, "Unexpected label padding")
        return names, metadata

    @staticmethod
    def empty_row(group):
        return group | (1 << 44)

    def members(self, group):
        return [self.channels[bits(self.records[i], 9, 11)] for i in group.slots]

    def address(self, channel):
        return f"{self.zone_names[channel.zone]}:{channel.number}"

    def lookup(self, address):
        require(isinstance(address, str) and ":" in address,
                "Member must be a string of the form 'Zone:channel'")
        zone, number = address.rsplit(":", 1)
        zones = [i for i, name in self.zone_names.items() if name == zone or str(i) == zone]
        require(len(zones) == 1, f"Unknown/ambiguous zone {zone!r}")
        number = int(number)
        require((zones[0], number) in self.by_address, f"Unknown channel {address!r}")
        return self.by_address[zones[0], number]

    def build(self, config, allow_growth=False):
        """Apply existing-group edits first, then insert new groups in TOML order.

        Existing IDs refer to the input file, even when insertion shifts indexes.
        """
        require(set(config) <= {"scan_groups", "new_scan_groups"},
                "Expected [[scan_groups]] and/or [[new_scan_groups]]")
        new_groups = config.get("new_scan_groups", [])
        require(isinstance(new_groups, list), "Expected [[new_scan_groups]] tables")
        data = self._build_memberships({"scan_groups": config.get("scan_groups", [])},
                                       allow_growth)
        for entry in new_groups:
            require(isinstance(entry, dict) and set(entry) == {"name", "zone", "number", "members"},
                    "New group requires name, zone, number and members")
            current = ScanEditor(Personality(data))
            zone = current.resolve_zone(entry["zone"])
            require(isinstance(entry["members"], list), "Members must be an array")
            addresses = [f"{zone}:{m}" if type(m) is int else m
                         for m in entry["members"]]
            data = create_scan_group(current, entry["name"], zone, entry["number"], addresses)
            print(f"Created {entry['name']} in {current.zone_names[zone]} "
                  f"at number {entry['number']}", file=sys.stderr)
        return data

    def resolve_zone(self, zone):
        require(type(zone) in (str, int), "Zone must be a name or numeric zone ID")
        zones = [i for i, name in self.zone_names.items() if name == zone or str(i) == str(zone)]
        require(len(zones) == 1, f"Unknown/ambiguous zone {zone!r}")
        return zones[0]

    def _build_memberships(self, config, allow_growth=False):
        require(set(config) <= {"scan_groups"} and isinstance(config.get("scan_groups", []), list),
                "Expected [[scan_groups]] tables only")
        seen = set()
        records = self.records.copy()
        labels = self.labels.copy()
        for entry in config.get("scan_groups", []):
            require(isinstance(entry, dict) and {"id", "name", "members"} <= set(entry) <=
                    {"id", "name", "members", "new_name"},
                    "Each scan group needs id, name, members; new_name is optional")
            group_id = entry["id"]
            require(type(group_id) is int and 0 <= group_id < len(self.groups), "Unknown group ID")
            require(group_id not in seen, "Duplicate group ID in config")
            seen.add(group_id)
            group = self.groups[group_id]
            require(entry["name"] == group.name, f"Group {group_id}: template name mismatch")
            if "new_name" in entry:
                check_group_label(entry["new_name"])
                labels[bits(self.defs[group_id], 196, 11)] = entry["new_name"]
            require(isinstance(entry["members"], list), "Members must be an array")
            members = [self.lookup(a) for a in entry["members"]]
            if members == [c.index for c in self.members(group)]:
                continue
            require(1 <= len(members) <= self.MAX_MEMBERS, "Use 1–50 members per group")
            require(len(set(members)) == len(members), "Duplicate scan member")
            require(bool(group.slots), "Populating an empty group is not yet supported")
            slots = list(group.slots) + list(group.unused)
            add = max(0, len(members) - len(slots))
            if add:
                require(allow_growth, f"{group.name}: need {add} additional slots; use --allow-growth (experimental)")
                require(len(records) + add <= 4096, "Scan record index overflow")
                slots += list(range(len(records), len(records)+add))
                records.extend([self.empty_row(group_id)] * add)
            active = slots[:len(members)]
            for j, (slot, channel) in enumerate(zip(active, members)):
                following, previous = active[(j+1)%len(active)], active[j-1]
                records[slot] = self.empty_row(group_id) | channel<<9 | following<<20 | previous<<32
            for slot in slots[len(members):]:
                records[slot] = self.empty_row(group_id)
            print(f"{group.name}: {len(group.slots)} -> {len(members)} members"
                  + (f" (allocated {add} extra slots)" if add else ""), file=sys.stderr)
        meta = self.meta.copy()
        _, _, offset = self.schema[18]
        meta[offset+3:offset+5] = len(records).to_bytes(2, "little")
        changes = {(1, 1): bytes(meta), (1, 18): pack_records(records, 45)}
        if labels != self.labels:
            changes[1, 73] = pack_labels(labels, self.label_meta)
        updated = self.personality.render(changes)
        check = ScanEditor(Personality(updated))
        for entry in config.get("scan_groups", []):
            group = check.groups[entry["id"]]
            require(group.name == entry.get("new_name", entry["name"]), "Group name failed readback")
            require([c.index for c in check.members(group)] == [self.lookup(x) for x in entry["members"]],
                    "Generated membership failed readback")
        for group in self.groups:
            if group.id not in seen:
                require(check.groups[group.id] == group and
                        check.members(check.groups[group.id]) == self.members(group), "Unedited group changed")
        require(all(check.personality.blocks[k] == v for k,v in self.personality.blocks.items()
                    if k not in changes), "Unrelated block changed")
        return updated

    def export(self):
        lines = ["# Edit existing groups. Use zone name or numeric zone ID.",
                 "# ID and name must match the template. Order is significant. Optional new_name renames a group.",
                 "# Omit groups you do not want to edit; RF and priority settings are untouched.", ""]
        for g in self.groups:
            lines.extend(["[[scan_groups]]", f"id = {g.id}", f"name = {json.dumps(g.name, ensure_ascii=False)}", "members = ["])
            lines.extend(f"    {json.dumps(self.address(c), ensure_ascii=False)},  # {c.label.replace(chr(10), ' ').replace(chr(13), ' ')}" for c in self.members(g))
            lines.extend(["]", ""])
        return "\n".join(lines)


def set_bits(value, offset, width, field):
    require(0 <= field < (1 << width), "Field overflow")
    mask = ((1 << width) - 1) << offset
    return (value & ~mask) | (field << offset)


def pack_labels(names, metadata):
    require(len(names) == len(metadata), "Label metadata count mismatch")
    position = value = 0
    for name, record in zip(names, metadata):
        raw = name.encode("utf-16le")
        size = len(raw) // 2
        require(size <= 255, "Label length overflow")
        value |= (size | (int.from_bytes(raw, "little") << 8)
                  | (record << (8 + 16 * size))) << position
        position += 50 + 16 * size
    return value.to_bytes((position + 7) // 8, "little")


# Fields shared by both independently CPS-created ordinary scan groups.
# Preserve the observed defaults; priority/revert/policy options are not exposed.
DEFAULT_SCAN_DEFINITION = 0x258000ab000000000d48000000000000003c068bb8bb81771a0027107d03000030


def check_group_label(name):
    require(isinstance(name, str) and 1 <= len(name.encode("utf-16le")) // 2 <= 14
            and all(c.isprintable() for c in name), "Use a printable 1–14 UTF-16 unit label")


def create_scan_group(editor, name, zone, number, addresses):
    """Insert an ordinary scan group into an existing DBVer 0062 personality."""
    e = editor
    check_group_label(name)
    require(type(number) is int and 0 <= number < 2048, "Invalid group number")
    require(zone in e.zone_names, "Unknown zone")
    require(e.defs, "Create the first scan group in CPS before using group creation")
    members = [e.lookup(a) for a in addresses]
    require(1 <= len(members) <= e.MAX_MEMBERS and len(set(members)) == len(members),
            "Use 1–50 unique members")
    require(len(e.defs) < 512 and len(e.records) + len(members) <= 4096,
            "Scan record capacity exceeded")
    require(len(e.labels) < 2048, "Label reference capacity exceeded")
    for key, width in [(78, 12), (79, 12), (106, 50), (136, 18), (145, 22)]:
        require(key in e.schema and e.schema[key][0] == width,
                f"Unexpected block {key:02X} schema")

    # The definition table is ordered by zone and displayed group number.
    keys = [(bits(d, 219, 11), bits(d, 208, 11)) for d in e.defs]
    require(keys == sorted(set(keys)), "Unexpected group ordering")
    require((zone, number) not in keys, "Group number in use")
    group_index = sum(k < (zone, number) for k in keys)

    # The zone label points to a circular list of its channel and group labels.
    start = bits(e.label_meta[zone], 30, 12)
    ring = []
    here = start
    while here not in ring:
        require(0 < here < len(e.labels), "Invalid zone label pointer")
        ring.append(here)
        following = bits(e.label_meta[here], 6, 12)
        require(0 < following < len(e.labels) and
                bits(e.label_meta[following], 18, 12) == here,
                "Broken zone label links")
        here = following
    require(here == start and ring == sorted(ring), "Unexpected zone label ring")

    numbers = {}
    for i, row in enumerate(e._table(7)):
        if e.channels[i].zone == zone:
            numbers[bits(row, 34, 11)] = e.channels[i].number
    for i, definition in enumerate(e.defs):
        if keys[i][0] == zone:
            numbers[bits(definition, 196, 11)] = keys[i][1]
    require(set(ring) == numbers.keys() and
            [numbers[i] for i in ring] == sorted(numbers.values()),
            "Unexpected zone label numbering")
    require(number not in numbers.values(), "Channel or group number in use")

    index = sum(numbers[i] < number for i in ring)
    location = ring[index] if index < len(ring) else ring[-1] + 1
    following, previous = ring[index % len(ring)], ring[index - 1]

    def shift_label(i):
        return i + (i >= location)

    def shift_group(i):
        return i + (i >= group_index)

    names = e.labels.copy()
    names.insert(location, name)
    label_meta = []
    for i, record in enumerate(e.label_meta):
        kind = bits(record, 0, 6)
        value = set_bits(record, 6, 12, shift_label(bits(record, 6, 12)))
        value = set_bits(value, 18, 12, shift_label(bits(record, 18, 12)))
        owner = bits(record, 30, 12)
        if kind == 1:
            value = set_bits(value, 30, 12, location if i == zone and index == 0
                             else shift_label(owner))
        elif kind == 9:
            require(owner < len(e.defs) and bits(e.defs[owner], 196, 11) == i,
                    "Unexpected group label owner")
            value = set_bits(value, 30, 12, shift_group(owner))
        label_meta.append(value)
    label_meta.insert(location, 9 | shift_label(following) << 6 |
                      shift_label(previous) << 18 | group_index << 30)
    previous, following = shift_label(previous), shift_label(following)
    label_meta[previous] = set_bits(label_meta[previous], 6, 12, location)
    label_meta[following] = set_bits(label_meta[following], 18, 12, location)

    directory = [set_bits(row, 34, 11, shift_label(bits(row, 34, 11)))
                 for row in e._table(7)]
    definitions = [set_bits(d, 196, 11, shift_label(bits(d, 196, 11)))
                   for d in e.defs]
    records = [0] + [set_bits(r, 0, 9, shift_group(bits(r, 0, 9))) for r in e.records[1:]]
    head = len(records)
    uids = [bits(d, 14, 9) for d in definitions]
    require(len(set(uids)) == len(uids) and
            all(bits(d, 7, 7) == 48 + uid for d, uid in zip(definitions, uids)),
            "Unexpected persistent group IDs")
    uid = max(uids) + 1
    require(uid <= 79, "Persistent group ID exceeds observed encoding")

    # The three default channel references all point to the first member.
    new_definition = DEFAULT_SCAN_DEFINITION
    for offset, width, value in [
        (7, 7, 48 + uid), (14, 9, uid),
        (129, 11, members[0]), (140, 11, members[0]), (151, 11, members[0]),
        (174, 12, head), (196, 11, location), (208, 11, number),
        (219, 11, zone), (241, 12, head),
    ]:
        new_definition = set_bits(new_definition, offset, width, value)
    definitions.insert(group_index, new_definition)
    for j, channel in enumerate(members):
        next_slot = head + (j + 1) % len(members)
        prev_slot = head + (j - 1) % len(members)
        records.append(e.empty_row(group_index) | channel << 9 |
                       next_slot << 20 | prev_slot << 32)

    meta = e.meta.copy()
    for key, count in [(16, len(definitions)), (18, len(records)), (73, len(names))]:
        offset = e.schema[key][2]
        meta[offset+3:offset+5] = count.to_bytes(2, "little")
    changes = {
        (1, 1): bytes(meta), (1, 7): pack_records(directory, 57),
        (1, 16): pack_records(definitions, 266), (1, 18): pack_records(records, 45),
        (1, 73): pack_labels(names, label_meta),
    }

    # Other observed label references: shift IDs, preserve every other bit.
    for key in (78, 79, 106, 136):
        width, _, _ = e.schema[key]
        offset = 4 if key == 136 else 0
        rows = [set_bits(r, offset, 12, shift_label(bits(r, offset, 12)))
                for r in e._table(key)]
        changes[1, key] = pack_records(rows, width)

    # Observed current scan group selection. Only translate a matching zone/group.
    selection = e._table(145)
    require(len(selection) == 1, "Unexpected selection table")
    row = selection[0]
    selected = bits(row, 13, 9)
    if selected < len(keys) and keys[selected][0] == bits(row, 0, 11):
        row = set_bits(row, 13, 9, shift_group(selected))
    changes[1, 145] = pack_records([row], 22)

    updated = e.personality.render(changes)
    check = ScanEditor(Personality(updated))
    require(check.channels == e.channels, "Channel directory changed")
    require(check.zone_names == e.zone_names, "Zone names changed")
    require(check.groups[group_index].name == name and
            [c.index for c in check.members(check.groups[group_index])] == members,
            "New group failed readback")
    for g in e.groups:
        new_id = shift_group(g.id)
        current = check.groups[new_id]
        require(current.name == g.name and current.slots == g.slots and
                current.unused == g.unused and check.members(current) == e.members(g),
                "Existing group changed")
        require(check.defs[new_id] == set_bits(e.defs[g.id], 196, 11,
                                              shift_label(bits(e.defs[g.id], 196, 11))),
                "Existing group definition changed")
    require(all(check.personality.blocks[k] == v for k, v in e.personality.blocks.items()
                if k not in changes), "Unrelated block changed")
    return updated


def write_new(path, data):
    with Path(path).open("xb") as f:
        f.write(data)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    subs = parser.add_subparsers(dest="command", required=True)
    for cmd in ("validate", "scan-list", "channel-list", "scan-export", "scan-build"):
        sub = subs.add_parser(cmd)
        sub.add_argument("template", type=Path)
        if cmd == "scan-build":
            sub.add_argument("config", type=Path)
            sub.add_argument("output", type=Path)
            sub.add_argument("--allow-growth", action="store_true",
                             help="Allow allocation of new membership slots (experimental)")
        elif cmd == "scan-export":
            sub.add_argument("output", type=Path)
    args = parser.parse_args()
    try:
        editor = ScanEditor(Personality(args.template.read_bytes()))
        if args.command == "validate":
            print(f"OK: {len(editor.channels)} channels, {len(editor.groups)} scan groups; checksums and scan links valid")
        elif args.command == "scan-list":
            for g in editor.groups:
                definition = editor.defs[g.id]
                zone, number = bits(definition, 219, 11), bits(definition, 208, 11)
                print(f"{g.id}: {editor.zone_names.get(zone, zone)}:{number} {g.name} "
                      f"({len(g.slots)} members, {len(g.slots)+len(g.unused)} allocated slots)")
                print("  " + ", ".join(editor.address(c) for c in editor.members(g)))
        elif args.command == "channel-list":
            for c in editor.channels:
                print(f"{editor.address(c)}\t{c.label}")
        elif args.command == "scan-export":
            write_new(args.output, editor.export().encode("utf-8"))
        else:
            with args.config.open("rb") as f:
                config = tomllib.load(f)
            data = editor.build(config, args.allow_growth)
            write_new(args.output, data)
            print(f"Wrote {args.output}. Open in Tait CPS and verify settings before programming.")
    except (ValueError, OSError, KeyError, TypeError) as e:
        parser.exit(1, f"Error: {e}\n")


if __name__ == "__main__":
    main()
