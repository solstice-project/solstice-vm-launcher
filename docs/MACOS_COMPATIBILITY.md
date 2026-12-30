# macOS compatibility matrix — v0.2.0

Linux remains the primary fully featured platform. The maintainer completed integrated Intel MacBook acceptance testing and explicitly confirmed fresh installation, a guided Solstice build and live tape mounting/ejecting. Automated regression checks passed on Ubuntu, Intel macOS and Apple silicon macOS. Individual live-guest results are not separately recorded for every workstream; automated host tests are not a substitute for live guest testing on Apple silicon.

| Feature | Ubuntu | macOS |
| --- | --- | --- |
| Managed emulator | Git/Cargo, optional apt repair | Apple tools and native Rust, guided build confirmed on Intel; update/provenance/rollback supported |
| Managed console | em34xx Qt, desktop focus helpers | Cocoa profile discovery, exact session identity; focus may require Automation and Accessibility permission and one identifiable window per process |
| Offline storage | Exclusive rename, guarded deletion, reflinks | Exclusive rename, guarded deletion, APFS copy-on-write clone or normal copy fallback |
| LAN | TAP and bridge | vmnet shared, host-only and eligible bridged interfaces; verified live cable control |
| Performance | procfs | libproc CPU, resident memory, disk rates and uptime |
| Tape/optical | Live control and ordered sets | Intel tape mount/eject verified; optical fixture and session tests pass; compatible guest hardware/build required |
| Desktop | Application menu and CLI | User Applications bundle and CLI; local checkout required, not a notarized standalone app |
| Force Stop | Confirmed pidfd signal | Disabled: numeric PID reuse could target another process |
| Managed QA and remote publishing | Existing Linux workflows | Deferred |

## Upstream requirements

Solstice must provide compatible locked Cargo packages, release provenance, machine locks, session directories and live media and LAN commands. Bridged mode depends on Apple vmnet eligibility and Solstice authorization. The manager does not grant entitlements or elevate the emulator. Cocoa em34xx must accept the generated profile and retain a uniquely identifiable console process. Users supply authorized ROMs and media.

See the [native macOS installation guide](MACOS_INSTALL.md) and [GUI user guide](GUI_USER_GUIDE.md). Use disposable VM copies for destructive or experimental operations.
