# taitplug

Experimental Tait TM8200 **scan group editor** for personality files (`.m82p`).

Supports `DBVer=0062` personalities saved by Tait CPS build 6.20.0.0.
Python 3.11+; no third-party dependencies.

## What it does

- Inspects the codeplug container and checks record lengths/checksums.
- Resolves channel numbers and names across zones.
- Lists existing scan groups and their ordered members.
- Exports scan memberships to TOML.
- Updates the membership of existing, populated scan groups.
- Renames existing groups.
- Creates new ordinary scan groups in existing zones, including multiple groups in one build.
- Preserves RF programming, other groups, and unrelated personality blocks.
- Can allocate additional membership records (experimental `--allow-growth`).

The genuine Tait CPS remains necessary for radio programming, editing RF configuration and advanced scan policies.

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

Group IDs are **zero-based internal indexes**, distinct from the displayed scan group number. Channel addresses are `ZoneName:DisplayedNumber` (or `ZoneID:Number`). Member order is significant. Omitted groups retain their names, members and policies. Add `new_name = "New label"` to an existing group's table to rename it.

### Create groups

Add one or more `[[new_scan_groups]]` tables to the same TOML file:

```toml
[[new_scan_groups]]
zone = "Example zone"
number = 46
name = "LOCAL"
members = [1, 25, 50]

[[new_scan_groups]]
zone = "Another zone"
number = 3
name = "REGIONAL"
members = [101, 102, "Example zone:1"]
```

Replace the example zones and numbers with entries from your personality.
The group number must be unused by both channels and scan groups in that zone.
For new groups, integer members denote channels in the group's zone.
Use a fully qualified channel address for a member from another zone.
New groups use the ordinary scan defaults observed in CPS-created reference
files, including initial channel references to the first member. Review
priority and transmit-revert behavior in CPS.

Existing-group edits are applied first, using the internal IDs of the input
personality. Each new group is then inserted in turn. Subsequent insertions
may shift internal IDs, so export the resulting file again before another
round of ID-based edits. New groups allocate their own slots automatically.
`--allow-growth` remains the switch for expanding existing groups.


## Validation

Original reference experiments demonstrated that replacing, reordering, and removing WARSUG members reproduce Tait-generated database blocks. A combined edit was opened and resaved in CPS without database changes.

Further tests in CPS verified that two generated files had the expected scan memberships:

- **Test C:** WARSUG reduced from 50 to 8 members.
- **Test D:** TESTSCAN expanded from 3 to 8 members.

**Important:** When CPS resaved expanded Test D, it preserved the eight desired channels but rewrote some scan membership and scan-definition bytes (partition 01, blocks `12` and `10`). The result is therefore **semantically accepted**, not byte-identical. This normalization is still under investigation. Do not assume that the editor duplicates every internal CPS allocation convention.

The group creation algorithm reproduces the first CPS-created reference
database exactly. The second reference (a new group inserted in a different
zone) matches all database blocks except scan membership allocation and the
corresponding pointers. Its ordered memberships and other definition fields
match. CPS accepted generated Test E (one inserted group) and Test F (two
inserted groups across zones). A rename reproduces the CPS-generated database.

No physical radio programming has been validated.

## Limits and precautions

- Only TM8200 personalities with database version 0062 are supported.
- An existing scan group must already contain at least one member; the editor cannot populate an empty group.
- 1–50 members per group is a conservative, experimentally supported range.
- Creating a group's initial template in a personality with no existing scan
  groups is not yet supported. Create the first group in CPS.
- New groups use a fixed observed default policy, printable 1–14 UTF-16-unit
  labels and an unused zone number in the 11-bit field. Creation validates
  the expected schema, label links and group identifiers before writing.
- Renumbering or deleting existing groups and changing priority channels,
  transmit revert or scan policies are not implemented.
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

Membership records form **circular doubly linked lists** with 12-bit next/previous indexes. Membership edits update block `12` and its count in block `01` on growth. Renames change the label payload in block `49`. Creation also inserts group and label records, remaps channel/group label indexes and updates observed references in blocks `4E`, `4F`, `6A`, `88` and `91`. Group definitions are sorted by zone and displayed number. Existing membership slots and persistent group identifiers are preserved.

Scan definition fields include the zone at bits 219–229, displayed number at
208–218, label reference at 196–206 and membership heads at 174–185 and
241–252 (LSB-first). Label metadata contains type (6 bits), next and previous
label references (12 bits each) and an owner/reference field (12 bits).
The CPS may arrange membership records differently on save.

See source code for field definitions and invariant checks.

## Tests

```bash
python3 -m unittest -v test_taitplug.py
```

The regression suite expects a local `samples/` directory with the original and differential reference personalities and the WAERN TSV export. These private test fixtures are deliberately excluded from the public repository by `.gitignore`. Optional additional fixtures `scannew2.m82p`, `scanrename.m82p` and `generated-scan-D resaved.m82p` enable further comparisons. Tests using unavailable optional fixtures are skipped.

## Scope

Unofficial reverse-engineering project, not affiliated with or endorsed by Tait Communications. MIT licensed.
