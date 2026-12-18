# Notices and related work

## taitplug

Copyright (c) 2026 taitplug contributors.

The project as a whole is distributed under the GNU Affero General Public
License, version 3 or (at your option) any later version (AGPL-3.0-or-later).
See [LICENSE](LICENSE).

The original MIT copyright and permission notice is preserved verbatim in
[LICENSE-MIT](LICENSE-MIT) for the material previously distributed under MIT.
This change does not revoke rights granted under the MIT licence for earlier
revisions (including [the last pre-transition commit](https://github.com/slartibartfast11/taitplug/tree/d21a0b99a4f3462f0d577b075927f610ccc95ae6)).

## Related reverse engineering

- [M0LTE/tait-codeplug](https://github.com/M0LTE/tait-codeplug), by Tom Fanning
  (M0LTE), Copyright (C) 2026 Tom Fanning. Licensed AGPL-3.0-or-later;
  see [upstream licence](https://github.com/M0LTE/tait-codeplug/blob/1b77d9bb07feb30348768f42f99461dad5d8d068/LICENSE)
  and [upstream package metadata](https://github.com/M0LTE/tait-codeplug/blob/1b77d9bb07feb30348768f42f99461dad5d8d068/Directory.Build.props).
  This related project investigates Tait TM8100/TM8200 codeplug fields and
  serial programming. It is acknowledged as a reference for future research
  and collaboration; this licensing change does not import its implementation,
  fixtures or dependencies.

For any future adaptation of upstream implementation material, document the
source file and revision, preserve applicable copyright and licence notices,
identify modifications and comply with the AGPL. Validate field mappings
against the target radio and database version rather than assuming compatibility.

## Dependencies

taitplug uses Python 3.11+ and its standard library only; no third-party Python
packages or .NET components are bundled or required. Python is separately
licensed; see [Python's licence and acknowledgements](https://docs.python.org/3/license.html).
Upstream's .NET runtime and library dependencies are not dependencies of
this project. Review their applicable licences and notices separately if
they are ever incorporated or redistributed.

Tait Communications is not affiliated with or endorsing this project.
