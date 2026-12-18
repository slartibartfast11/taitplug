# TM8100 serial protocol research

## Hardware results as of 18 December 2026

The Linux probe read all three radios through their programming ports.
Only the UHF profile has undergone a native unchanged rewrite. The operator
reported an exact match after reset and full readback. No native test has
yet established that a deliberate configuration change persists.

| Model | Firmware (QMA1F_std_) | DB versions | Identity + configuration | Payload bytes¹ | Round-trip tool |
| --- | --- | --- | --- | ---: | --- |
| UHF `TMAB12-H600_0102` | 02.09.00.03 | 0089,0084 | 5 + 175 = 180 | 4,748 | Preflight and unchanged rewrite passed |
| VHF `TMAB12-B100_0201` | 02.18.00.00 | 0094,0086 | 7 + 174 = 181 | 4,646 | Read-only preflight passed |
| Midband `TMAB12-A400_0201` | 02.16.00.11 | 0094,0086 | 7 + 233 = 240 | 6,545 | Probe only, no round-trip profile |

¹ Sum of configuration payload lengths, excluding item 00, framing and
checksums. Counts describe the sampled personalities. A radio's channel
capacity can exceed its populated row count.

The operator supplied the native test results. The three probe images and
UHF OEM capture were analysed separately. No raw captures are distributed.

## UHF reference setup

- Radio configuration DBVer: 0089 (the TM8100 PA saved a file in DBVer 0094)
- Physical connection: front microphone/programming connector, not the rear
  CCDI control connection used on some installations.
- Capture: OEM TM8100 Programming Application on Windows, FTDI USB serial
  adapter (VID 0403, PID 6001), USBPcap.
- Linux probe: Python 3.11+, standard library only, 19200 baud, 8N1.

This is a single tested model/firmware/profile, not evidence that all TM8100
or TM8000 models accept the same commands or initialisation value.

## Reading and offline inspection

Stop any serial controller/CCDI daemon that owns the programming port.
Keep an independent known-good file saved in the official programming app.
Use the correct programming cable and stable power. The read command resets
the radio when `--entry reset` is specified.

```sh
python3 tm8100_probe.py read --port /dev/ttyUSB0 --entry reset \
    --baud 19200 --output radio-backup.m8p
python3 tm8100_probe.py inspect radio-backup.m8p --schema
python3 tm8100_probe.py inspect radio-backup.m8p --json
```

A checksummed raw personality image and a private wire log are saved.
The read probe does not issue configuration write commands. Unknown
database layouts can still be captured; field decoding may be incomplete.
The saved probe container is not a guarantee that PA will load it directly
or support restoring it; retain a genuine PA backup.

### Channel and group layout across 0089 and 0094

LSB-first packed fields, independently compared against an OEM PA read/save:

| Item | Layout |
| --- | --- |
| 01 | Seven-byte item descriptors: ID, width, count, auxiliary (16-bit little endian fields) |
| 05 | 169-bit RF channel rows (181 bits in the compared 0094 save) |
| 07 | 15-bit channel directory: bank bit 0, row reference bits 1–7, selector bits 8–14 |
| 10 | 184-bit group definition, one group in the capture |
| 11 | 9-bit row of uncertain purpose. See the cross-radio comparison below |
| 12 | 19-bit membership rows: low 4 flags, 7-bit RF row reference, 8-bit next link |
| 27 | Configuration database version |
| 32 | 12-bit CTCSS table, values in tenths of Hz |

The compared 0094 save inserts 12 zero bits at offset 166 of each of the
nine captured RF channel rows. RX and TX frequencies, CTCSS, bandwidth,
and Power Off matched the PA channel summary. Other 0089 power settings,
TX inhibit, DCS, group subtype and multi-group selector semantics need
independent verification. Group membership is a circular link chain; the
UHF group was selectable inline with conventional channels.

### Group interpretation and current decoder limits

The operator confirmed the displayed group IDs and modes. Following the
item 12 next links and resolving RF row references through item 07 gives
the following rings. All offsets are zero-based, LSB first within each row.

| Radio | RF rows | Displayed group | Mode | Member slots | Low nibble | Item 11 (whole table) |
| --- | ---: | ---: | --- | --- | --- | --- |
| UHF | 9 | 0 | Scan | 0–8 | 0 | 0x101 |
| VHF | 5 | 0 | Vote | 0–1 | 0 | 0x009 |
| Midband | 52 | 2 | Scan | 0–15 | 1 | 0x000 |
| Midband | 52 | 0 | Scan | 16–24 | 0 | 0x000 |

Midband has two group definitions and only one item 11 row. The low
nibble differs between two scan groups. Neither field alone identifies
the group mode. The two rings close independently and share nine RF rows.

The following expressions fit all four definitions in item 10. They are
hypotheses, with only one nonzero ID and one vote group observed.

- `(row >> 167) & 0x7f` yields the displayed IDs when paired by group
  membership. The field width and linkage to the first member need confirmation.
- `(row >> 115) & 3` yields 1 for all three scan groups and 2 for the vote
  group. Other settings may covary with mode.

The current probe recognises a single ring with zero low flags. It can
print the incorrect candidate ID **4?** for the VHF vote group (actual ID
**0**) and omit both midband groups. Neither result implies missing data
in the saved image. Do not use provisional selector output to target edits.

### Offline editing

The probe also includes experimental offline editing of the narrow 0094
single-group/receive-only layout. It refuses live 0089 input for those
edits. Always review edited files with PA; channel deletion and insertion
may require additional references outside the identified tables on other
configurations. These offline files are not accepted by the round-trip tool.

## Serial framing

Programming commands are ASCII. Commands below end in CR (0x0D) except
the single-byte `^` and `#`. The radio returns a bare `>` prompt or a
response terminated by `>`. The boot banner observed is `v`.

A record is ASCII hexadecimal encoding of:

```text
item_id | segment_index | payload_length | payload | checksum
  1 B          1 B             1 B          N B        1 B
```

The checksum is the unsigned two's complement of the sum of the preceding
binary bytes; the complete record sums to zero modulo 256. In the captured
configuration, record payloads were split into 32-byte segments, with a
potentially shorter final segment. Record indices start at zero for each
configuration item. Item 01 describes the items; do not assume that every
item's payload byte count is simply ceil(width × row_count / 8), because
several configuration items deviate from that formula.

Example synthetic record (not a radio configuration):

```text
A0000301020357
```

## Captured OEM sequence

The capture contained an interrogate, a full read, and a programming
operation of the same unchanged configuration. The initial connection
settings were changed by the PA; it sent CR and reset at 9600 baud before
switching to 19200 baud for the programming handshake. Subsequent
programming commands were at 19200. The native probe has also successfully
entered the same radio using a single reset at 19200 without a baud change.

| Command | Response | Observation / working interpretation |
| --- | --- | --- |
| CR, `^` | `v` | reset and boot prompt |
| `#` | `>` | enter programming |
| `ld` | `{C05}\r>` | programming login |
| `d00` | `{C01}\r>` | database selection |
| `r00` | hex records, `>` | radio identity |
| `p01` | `>` | select configuration page |
| `r27` | `27000259007E\r>` | configuration version 0089 |
| `p00` | `>` | select other page |
| `r2F` | `2F000254007B\r>` | secondary version 0084 |

Each OEM operation starts with the sequence above through `r2F`.
The PA then follows exactly one of these paths. Spaces separate commands
for readability. Each `rXX` returns zero or more CR-terminated records
followed by a prompt. The final reset returns the boot banner.

| Operation | Remaining commands in order |
| --- | --- |
| Interrogate | `^` |
| Read | `p01`, one `rXX` per item below, `^` |
| Program | `p01 r22 b i51350125`, 175 separate `w<record>` commands, `e ^` |

UHF read order in hexadecimal, including empty items:

```text
01 02 03 04 05 07 09 0A 0F 10 11 12 14 15 16 18 19 1D 1E 1F
20 22 24 25 26 27 2C 30 31 32 33 34 35 37 38 39 3A 3B 3C 3D
3F 40 41 42 43 44 45 48 4A 4B 4C 4D 4E 50 51
```

During Program, `r22` returned one record. The radio returned a bare
`>` after each of `b`, `i51350125`, every write and `e`. Begin,
initialise and commit are working interpretations of these commands.
The PA sent configuration records in ascending item and segment order.
The capture ends after reset and banner. It contains no OEM post-write readback.

The native probe uses a shorter path after `d00`. It reads identity,
the descriptor table and a standard list extended with additional populated
items. The guarded tool explicitly selects pages and checks versions,
then reads a fixed profile. Its preflight reopens the saved file locally.
Only a successful `--apply` run includes a fresh post-reset radio read.

Read queries for items 20, 25, 3D, 3F, 40, 42, 50, 51 were empty
on this personality. There were 47 populated configuration items,
175 records and 4,748 binary payload bytes. The five item-00 identity
records were read, but **not** included in the write. Every written
configuration record exactly matched a preceding read record, all additive
checksums passed, and each write had a bare prompt acknowledgement.
The write took approximately 46 seconds. Per-record prompt delays were
approximately 16–78 ms in the USB capture; PA waited roughly another
200 ms before sending the next command. The end command took around 1 s.

The semantics and calculation of the four argument bytes in `i51350125`
and the reason for the pre-write r22 are not yet established. The different
initialisation argument published for newer DBVer 0095,
`i53380146`, is not assumed to apply to 0089.

## VHF DBVer 0094 read-only preflight

A second native probe dump, from model `TMAB12-B100_0201` with firmware
`QMA1F_std_02.18.00.00` and reported versions `0094,0086`, contains 174
configuration records plus seven identity records. Its observed section
lengths and item descriptors are now recognised by the round-trip tool
**for reading only**. The native read-only preflight subsequently succeeded on this hardware
on 2026-12-18, including the OEM-style page-selection and secondary
version (0086) check. The operator reported 181 records saved and re-read,
a reset acknowledgement, and no configuration write sent. The tool refuses `--apply` before any write command for this
profile. Its actual initialisation argument must first be captured from
an OEM programming operation. The original UHF write guard is unchanged.

```sh
python3 tm8100_roundtrip.py --port /dev/ttyS0 --backup vhf-preflight.m8p
```

## Guarded native round trip (unchanged rewrite hardware-validated)

`tm8100_roundtrip.py` is the first experimental writer, separate from
the read-only probe. Writing is limited to the UHF reference model, firmware,
versions and configuration *shape* (exact populated section lengths and
record segmentation, 175 records). It is deliberately not a general
codeplug uploader, does not accept a file to upload, and never writes
identity records, firmware or changed RF settings.

1. Stop the CCDI service or any other process using the port. Use a spare
   or receive-only test radio, keep the official PA and its known-good file
   available, and ensure the power supply is stable.
2. First do a read-only preflight (the radio will reset):

   ```sh
   python3 tm8100_roundtrip.py --port /dev/ttyS0 --backup preflight.m8p
   ```

3. Only if that succeeds, explicitly authorise the unchanged rewrite:

   ```sh
   python3 tm8100_roundtrip.py --port /dev/ttyS0 --backup roundtrip.m8p --apply
   ```

   The tool reads the complete live personality, creates and re-reads a
   durable backup, checks r22, sends begin/init/records/end with strict
   bare-prompt checks, and then resets and independently reads the radio
   again. It compares the identity and all 175 configuration records.
   It performs the first read and write in one programming session (unlike
   the separate OEM UI operations), a deliberate experimental difference.
   Reset entry at 19200 is based on the previously successful native read.

4. Retain `roundtrip.m8p`, `roundtrip.verified.m8p` and
   `roundtrip.wire.log`. If a write response fails, the tool stops without
   retrying or sending a reset/commit from an uncertain transaction state.
   Do not disconnect power or restart the external radio controller blindly.
   Inspect the log and use the official PA / appropriate recovery procedure.

The first native round trip on the captured radio succeeded on 2026-12-18.
The operator reported the utility's final success message:

```text
SUCCESS: all 175 configuration records match after reset and full readback.
```

This was an unchanged rewrite of the live personality, not a test of a
modified configuration or an arbitrary external file. The complete wire
log was not independently reviewed for this native run. The result is
limited to the tested radio/profile.

Passing software tests and a successful unchanged-write hardware test do
not establish that a native implementation is safe for every radio. A bare prompt is not
proof the configuration was persisted; post-reset readback is mandatory.

## Reproducing the USB capture

Use [USBPcap](https://github.com/desowin/usbpcap) on a machine where the
normal PA works. Identify the root hub containing the programming adapter,
capture the interrogate, read and unchanged program operations in pcap
format, and preferably reconnect the USB adapter after starting capture so
device descriptors are available. Stop capture after restart. Wireshark can
inspect the USB transfers offline. USBPcap 1.5.4.0 is compatible with
Windows 7, which was useful for the older PA.

The examined FTDI full-speed device used bulk OUT endpoint 0x02 and bulk
IN endpoint 0x81, with 64-byte USB packets. The payload in each IN USB
packet begins with two FTDI modem/line status bytes; strip those from
**each USB packet**, including status-only packets. OUT payloads carry the
sent serial bytes unchanged. For USBPcap records consider OUT submissions
and IN completions, not their duplicate empty counterparts. Reassemble
each serial stream in time order, split on CR and prompts, and compare
decoded checksummed records.

A Wine/socat PTY proxy captured a prompt but the legacy PA's COM timer
server appeared in RPC errors. The cause of the crash remains unknown. USBPcap worked without altering the serial
timing or virtualising the COM port. Captures may contain unrelated USB
traffic as well as private radio configurations; inspect locally and
never publish the raw capture, wire log, or production codeplug.

## Outstanding experiments

1. Capture separate OEM read and unchanged program sessions on each 0094
   radio. Compare page selection, item order, the pre-write read, the exact
   initialisation argument and end response. A shared DB version alone
   does not establish write compatibility.
2. In PA copies, vary only the group ID, then only the mode. Compare item
   10 and related fields. Use a second group with a different first member
   to establish the ring head and distinguish it from stored channel defaults.
3. For a future UHF modified-write test, plan a reversible reorder of two
   tail members, verify the intended diff offline and compare a fresh
   post-reset read with the intended image. The current writer has no
   modified-image input or automatic rollback.

## Related research

- [M0LTE/tait-codeplug](https://github.com/M0LTE/tait-codeplug)
- [packet.net Tait protocol research](https://github.com/packet-net/packet.net/blob/main/docs/research/tait-codeplug-protocol.md)

This project independently implemented the Python reader, offline editing
logic and initial round-trip experiment, informed by the prior published
protocol and newer database layout research. No OEM executables, captured
configuration payloads or channel inventories are distributed.
