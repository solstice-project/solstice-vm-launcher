# Development history

This is a capability history, not a release-version log. It summarizes development milestones preceding the initial public release.

- Initial launcher: portable text interface, live tape management, multiple emulator builds, archive/restore, lineage and templates.
- Shared hardware editor and desktop manager: staged configuration, PySide6 interface, desktop installation and user guide.
- Desktop refinements: themes, tape inventory, console profiles, emergency stop and guided creation/diagnostics.
- Installation and operation: target release preservation, VM import, experimental guest shutdown, previews, RISC/optical media and monitoring.
- Management expansion: QA packs, rename/provenance, persistent TAPs, remote host discovery, verified publishing, system service installation, remote lifecycle and grouped toolbar.
- Printer output, remote hardware/disks/live media and managed upstream builds.
- December 2026: repository transferred to the Solstice Project organization; community documentation and example cleanup.

- Managed em34xx profiles, optional automatic console launch and Linux port-reuse fixes.

- Optional 5250ng and tn5250 console modes for desktop and text launchers, with exact VM station models, automatic local launch and manual remote console launch.

- Compact desktop v2, with grouped workspaces, 4:3 console preview, raw hardware editing, expert validation options and per-VM IPL preference. The compact layout is now the sole desktop interface; previous v2 preferences and startup shortcuts remain compatible.

- AS/400 parity with earlier Solstice development builds covers expanded CISC memory, 6105-020 and explicit B10 disk positions, own-code V1R1/V2R1/V2R3 profiles, optional firmware, plain Telnet, native panel controls, and cable printers. The hardware editor also exposes clock and experimental 6152 SDLC settings. Native QA handles display automation and guest exit verdicts. Live guest verification is pending.

- The desktop AS/400 workspace embeds the native Solstice terminal panel with adjustable font size, independent attachment cleanup and external terminal and graphical options. Remote managed VMs can open the native panel over SSH.

- B10 MFIOP and 6140 workstation choices are independent. Conventional, fully native and hybrid layouts are available, and manual console launch selects a display by its resource address, device, port and protocol.

- Global Control Panel preferences control external graphical launch, embedded attachment and tab selection after IPL. The launcher honors native no-panel support for normal and repeat IPL and for resuming a compatible snapshot-prepared VM.

Remote ordered media, Windows preview work and offline disk exploration are not part of the supported release baseline. See [roadmap](ROADMAP.md) for current priorities.

## What's new

See [What's new](docs/WHATS_NEW.md) for recent changes and compatibility notes.

- December 26: B10 firmware and UDP SDLC, embedded Meridian/SNA, native CISC 2617 ROM acquisition, Model 200 and trace/snapshot guidance, hardware panel, and RISC hardware-mode 2617.

- Phase 5 adds native 2661 primary and hybrid layouts for A02/F02, guided
  TWX1 workstation configuration with manual connection details, and
  optional Text Assist for conventional TN5250 stations.
- Phase 6 adds guided diagnostic logging and stop-state controls, local
  Ethernet MAC and macOS vmnet configuration, and live guest LAN cable
  control for compatible local VMs.

- December 28: IPv6 TWX1 endpoint formatting, new upstream repository URL, explicit post-IPL local em34xx TWX1 profile launch, 3476-EA support, guided System/38 drives, simplified Linux installation and appearance selection. Combined main CI passed; live guest and macOS testing remain pending.
