# taitplug

Experimental Tait TM8200 **scan membership editor** for personality files (`.m82p`).

Supports `DBVer=0062` personalities saved by Tait CPS build 6.20.0.0.
Python 3.11+; no third-party dependencies.

## What it does

- Inspects the codeplug container and checks record lengths/checksums.
- Resolves channel numbers and names across zones.
- Lists existing scan groups and their ordered members.
- Exports scan memberships to TOML.
- Updates the membership of **existing, populated** scan groups.
- Preserves RF programming, other groups, and unrelated personality blocks.
- Can allocate additional membership records (experimental `--allow-growth`).

This is **not** a replacement for the genuine Tait CPS. New scan groups, names, policies, and RF configuration still have to be created in CPS.

## Quick start

```bash
python3 taitplug.py validate radio.m82p
python3 taitplug.py channel-list radio.m82p
python3 taitplug.py scan-list radio.m82p
python3 taitplug.py scan-export radio.m82p scans.toml

# Edit scans.toml and keep the existing group IDs and names.
python3 taitplug.py scan-build radio.m82p scans.toml updated.m82p

# Allow expansion beyond the existing allocated slots.
python3 taitplug.py scan-build radio.m82p scans.toml expanded.m82p --allow-growth
```

Output files must not already exist. Keep an untouched backup of the source personality.

Example excerpt (group ID and name must match your own export):

```toml
[[scan_groups]]
id = 5
name = "WARSUG"
members = ["WAERN:110", "WAERN:329", "WAERN:139", "WAERN:101"]
```

Group IDs are **zero-based internal indexes**, not necessarily the displayed scan group number. Channel addresses are `ZoneName:DisplayedNumber` (or `ZoneID:Number`). Member order is significant. Omitted groups remain untouched.

## Validation

Original reference experiments demonstrated that replacing, reordering, and removing WARSUG members reproduce Tait-generated database blocks. A combined edit was opened and resaved in CPS without database changes.

Further tests in CPS verified that two generated files had the expected scan memberships:

- **Test C:** WARSUG reduced from 50 to 8 members.
- **Test D:** TESTSCAN expanded from 3 to 8 members.

**Important:** When CPS resaved expanded Test D, it preserved the eight desired channels but rewrote some scan membership and scan-definition bytes (partition 01, blocks `12` and `10`). The result is therefore **semantically accepted**, not byte-identical. This normalization is still under investigation. Do not assume that the editor duplicates every internal CPS allocation convention.

No physical radio programming has been validated.

## Limits and precautions

- Only TM8200 personalities with database version 0062 are supported.
- An existing scan group must already contain at least one member; the editor cannot populate an empty group.
- 1–50 members per group is a conservative, experimentally supported range.
- Creating or renaming groups and changing priority channels, transmit revert or scan policies is **not supported**.
- The editor retains existing group policies, which may need reassessment after membership changes.
- `--allow-growth` appends membership records; CPS may normalize their layout when saving.
- Carefully inspect all resulting scan groups, priorities and relevant RF settings in genuine CPS before programming a radio.
- Do not publish production codeplugs or frequency/channel lists unless you have checked that their contents are appropriate for publication.

## Format notes (DBVer 0062)

The textual container stores block ID, segment index, payload length, payload and one-byte additive checksum.

Relevant partition 01 blocks:

| Block | Meaning |
|---|---|
| `01` | Seven-byte table descriptors, including record width/count |
| `07` | Channel directory (57-bit records) |
| `10` | Scan group definitions (266-bit records) |
| `12` | Scan membership (45-bit records) |
| `49` | Labels / metadata (variable-length records) |

Membership records form **circular doubly linked lists** with 12-bit next/previous indexes. The editor modifies only membership data (block `12`), plus the membership record count in block `01` on growth.

See source code for field definitions and invariant checks.

## Tests

```bash
python3 -m unittest -v test_taitplug.py
```

The regression suite expects a local `samples/` directory with the original and differential reference personalities and the WAERN TSV export. These private test fixtures are deliberately excluded from the public repository by `.gitignore`.

## Scope

Unofficial reverse-engineering project, not affiliated with or endorsed by Tait Communications.
