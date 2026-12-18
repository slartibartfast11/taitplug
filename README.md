# taitplug

A command-line utility for inspecting and editing scan groups in Tait TM8200
personality files (`.m82p`).

taitplug is designed for operators who maintain radio channel configurations in
Tait's Customer Programming Software (CPS) but want to manage scan lists
programmatically. Export the existing scan groups, edit a straightforward TOML
configuration, generate a new personality file, and open it in CPS to review
and program the radio.

The TM8200 utility (`taitplug.py`) works offline on saved personality files.
It does not connect to a radio, change firmware, or perform radio programming.

## TM8100 research (experimental)

The Linux tools require Python 3.11 or later. The table covers the three
tested personalities. See [protocol notes and test instructions](docs/tm8100-protocol.md)
for exact models, firmware, record counts and the captured OEM command sequences.

| Radio | DBVer | Probe read | Guarded preflight | Native rewrite |
| --- | --- | --- | --- | --- |
| UHF H600 | 0089 | Passed | Passed | Unchanged, 175/175 records matched after reset |
| VHF B100 | 0094 | Passed | Passed | Disabled |
| Midband A400 | 0094 | Passed | Unsupported | Disabled |

Use `tm8100_probe.py` to read or inspect a personality. The current
decoder can report an incorrect VHF vote group ID and omit both midband
scan groups. The saved records retain the membership data. Restricted
offline edits are available for some 0094 files.

`tm8100_roundtrip.py` resets the radio and backs up its configuration by
default. Only the tested UHF profile accepts `--apply`. This rewrites the
live configuration unchanged and checks a fresh readback. Uploading edited
files is unsupported. Keep a known-good PA backup and stop other serial
clients before accessing the programming port.

The remaining README describes the established **TM8200** offline editor.

## Features

- List channels and scan groups, including their zone, number and label.
- Export existing scan groups and ordered members to TOML.
- Replace, add, remove and reorder members of existing scan groups.
- Rename existing scan groups.
- Expand an existing scan group beyond its allocated membership slots.
- Create multiple new scan groups across existing zones in one operation.
- Include channels from different zones in a single scan group.
- Validate record lengths, checksums and scan membership links.
- Preserve RF channel settings and unrelated personality data.

## Compatibility

| Requirement | Supported |
|---|---|
| Radio family | Tait TM8200 |
| Personality format | `.m82p` |
| Database version | `DBVer=0062` |
| CPS build tested | 6.20.0.0 |
| Python | 3.11 or later |

No third-party Python packages are required. Other radio models, database
versions and personality formats have not been validated.

## Getting started

Clone the repository and check that Python is available.

```bash
git clone https://github.com/slartibartfast11/taitplug.git
cd taitplug
python3 --version
```

On Windows, use `python` or `py -3` in place of `python3` if appropriate.

### 1. Save and inspect a personality

Use Tait CPS to read or open your radio configuration and save a copy as
`radio.m82p`. Keep the original as a backup.

```bash
python3 taitplug.py validate radio.m82p
python3 taitplug.py channel-list radio.m82p
python3 taitplug.py scan-list radio.m82p
```

The scan list shows the internal group ID followed by the displayed zone and
group number. For example, a fictional personality might contain:

```text
0: North:10 Local (3 members, 3 allocated slots)
  North:101, North:102, North:103
1: South:10 Regional (2 members, 2 allocated slots)
  South:201, South:202
```

The internal ID is a zero-based index. It is separate from the group number
displayed on the radio.

### 2. Export and edit the configuration

```bash
python3 taitplug.py scan-export radio.m82p scans.toml
```

Open `scans.toml` in a text editor. The examples below use fictional zones
called **North** and **South**, with illustrative channel numbers. Replace
them with the actual zones, numbers and group IDs from your personality.

#### Edit or rename an existing scan group

```toml
[[scan_groups]]
id = 0
name = "Local"
new_name = "Local Day"
members = [
    "North:103",
    "North:101",
    "South:201",
]
```

- `id` identifies the existing group in the input personality.
- `name` must match its current label exactly.
- `new_name` is optional and specifies a replacement label.
- `members` contains the complete desired membership, in scan-list order.
- Every member of an existing group must use a qualified address, such as
  `"North:101"`. Numeric zone IDs may also be used in the address.

Omit any group you do not wish to edit. Unlisted groups retain their
membership, labels and policies.

#### Create a new scan group

Add a `[[new_scan_groups]]` entry to the same TOML file.

```toml
[[new_scan_groups]]
zone = "North"
number = 11
name = "Local Night"
members = [101, 102, 104]

[[new_scan_groups]]
zone = "South"
number = 12
name = "Wide Area"
members = [201, 202, "North:103"]
```

- `zone` is the name or numeric ID of an existing zone.
- `number` is the desired displayed group number. It must be unused by both
  channels and scan groups in that zone.
- `name` is the displayed group label.
- `members` defines the ordered channel list. For new groups, plain integers
  refer to channels in that group's zone. Qualified addresses can refer to
  channels in any zone.

New groups do not take an `id` field. The utility creates their internal
records automatically.

Existing-group edits are applied first, followed by new groups in TOML order.
Internal indexes can change when a new group is inserted. Export the new
personality again before making further ID-based edits.

### 3. Generate a new personality

```bash
python3 taitplug.py scan-build radio.m82p scans.toml updated.m82p
```

If an existing group needs more membership slots than it currently has,
explicitly enable growth.

```bash
python3 taitplug.py scan-build radio.m82p scans.toml updated.m82p --allow-growth
```

New groups allocate their own membership slots automatically.
`--allow-growth` is only needed when expanding existing groups beyond their
allocated slots.

The output file must not already exist. The utility never overwrites the
source personality or an existing output file.

### 4. Review in CPS

```bash
python3 taitplug.py validate updated.m82p
python3 taitplug.py scan-list updated.m82p
```

Open the generated `.m82p` in Tait CPS. Confirm the group numbers, labels,
members, priority settings, transmit-revert settings and relevant RF
configuration. Save and program using CPS when satisfied.

The validation command checks the file structure and membership links. It
does not establish that a configuration is suitable for a particular radio,
network or operating licence.

## Command reference

| Command | Arguments | Purpose |
|---|---|---|
| `validate` | `FILE` | Check supported format, record checksums and scan links |
| `channel-list` | `FILE` | List channel addresses and labels |
| `scan-list` | `FILE` | List groups, member addresses and allocated slots |
| `scan-export` | `FILE CONFIG` | Write the existing groups to TOML |
| `scan-build` | `FILE CONFIG OUTPUT [--allow-growth]` | Apply configuration and write a new personality |

Use `python3 taitplug.py --help` or
`python3 taitplug.py scan-build --help` for command-line help.

## Current limitations

- Supported group size is 1–50 unique members. This is the experimentally
  supported range.
- New and renamed labels must be printable and contain 1–14 UTF-16 code units
  (14 characters for typical ASCII labels).
- A personality must contain at least one existing scan group before new
  groups can be created by taitplug. Create the first group in CPS if needed.
- Existing empty groups cannot yet be populated.
- Deleting or renumbering an existing group is not currently implemented.
- RF configuration, scan priority, transmit revert, voting and other advanced
  scan policies cannot be configured through taitplug.
- Existing group policies are preserved during membership changes. New groups
  use ordinary scan defaults observed in CPS-created references, with initial
  channel references set to the first member. Review these settings in CPS.

## Validation status

**Hardware validated on a TM8200, with experimental format support.** Differential tests against
CPS-generated reference files have reproduced membership replacement,
reordering, shrinking, renaming and group creation. Generated personalities
containing expanded memberships and multiple new groups across zones have
also been opened and checked successfully in CPS.

CPS sometimes rearranges internal membership records on save while
preserving the intended group settings and channel order. Byte-for-byte
identity with a CPS resave is therefore not always expected.

An end-to-end hardware test confirmed that a generated personality could be
opened in Tait CPS and programmed into a physical TM8200. The radio accepted
the modified and newly created scan groups, displayed their labels on its LCD,
and successfully selected scan groups through the existing external control
interface. Scan groups were selectable through normal channel selection without
requiring a separate operating mode.

This confirms the tested workflow on the supported radio and database version.
Always keep a known-good personality and verify generated files in genuine Tait CPS.

## Format research

The implementation is based on reverse engineering the DBVer 0062 personality
format. The ASCII-hex container stores a block ID, segment index, payload
length, payload and additive checksum.

Relevant blocks in partition 01 include:

| Block (hex) | Observed purpose |
|---|---|
| `01` | Seven-byte table descriptors containing record widths and counts |
| `07` | Channel directory, 57-bit records |
| `10` | Scan group definitions, 266-bit records |
| `12` | Scan membership, 45-bit records |
| `49` | Variable-length labels and associated metadata |
| `4E`, `4F`, `6A`, `88`, `91` | Additional observed references updated during creation |

Scan membership records form circular doubly linked lists. Scan group
definitions contain two membership-head references at bits 174–185 and
241–252, a label reference at bits 196–206, a displayed number at bits 208–218
and a zone reference at bits 219–229 (LSB-first).

New group creation inserts definitions and labels and updates affected
references while retaining existing membership slots and persistent
group identifiers. See [the source code](taitplug.py) for the implementation
and validation checks.

## Development and tests

```bash
python3 -m unittest -v test_taitplug.py
# Linux: additional TM8100 synthetic / pseudo-terminal tests
python3 -m unittest -v test_tm8100_probe.py test_tm8100_roundtrip.py
```

The regression suite includes differential comparisons against privately
held CPS-created personalities. Sample codeplugs and channel inventories are
intentionally excluded from the repository. Tests that need unavailable
fixtures are skipped.

Contributions and independently generated test cases are welcome. When
reporting an issue, include the radio model, database version, CPS version
and a description of the operation. Please avoid uploading production
personality files or confidential channel data.

## Licence

[MIT](LICENSE).

This is an independent reverse-engineering project. It is not affiliated with
or endorsed by Tait Communications.
