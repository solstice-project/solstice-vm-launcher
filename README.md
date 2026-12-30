# Solstice VM Manager

Solstice VM Manager is a desktop and text-based management application for the Solstice emulator. It simplifies the creation, configuration, operation and preservation of emulated IBM midrange systems. It is a companion to the [Solstice emulator](https://github.com/solstice-project/solstice), not a replacement for Solstice's command-line interface or OS/400 administration.

The desktop uses PySide6; the portable text launcher uses Python's standard library. Both share VM directories, settings and management services.

> **[What's new in v0.2.0](docs/WHATS_NEW.md):** macOS management, guided emulator builds and native desktop integration.

## Platform support

See the [macOS compatibility matrix](docs/MACOS_COMPATIBILITY.md) for Intel and Apple silicon validation targets and upstream requirements.

> **Linux is the primary fully featured platform. macOS has expanded support in v0.2.0, with Intel MacBook acceptance testing and automated Intel and Apple silicon checks. Windows remains experimental.** Not every feature is available or validated on every host.

| Host platform | Current status |
| --- | --- |
| Linux (Ubuntu) | Primary development and validation platform; recommended for the full management workflow. |
| macOS | Guided builds, native app and console integration, VM management, live media, vmnet configuration and process monitoring. Intel MacBook acceptance testing completed; fresh setup, managed builds and live tape control explicitly verified. Apple silicon has automated host tests, not end-to-end guest validation. See the [macOS installation guide](docs/MACOS_INSTALL.md). |
| Windows | Experimental and under active development. Feature parity with Linux is not established; consult the roadmap and use the native Solstice tools for workflows not yet supported by the manager. |

Use private working copies of disk and tape images when evaluating experimental host support. Unsupported or unverified operations may be disabled deliberately to protect running guests and archival media.

## Features

| Area | Available on main |
| --- | --- |
| VM management | Searchable inventory, blank CISC and RISC VM creation, import from local storage or SSH, clone, rename, archive/restore, protected templates and lineage |
| IPL and consoles | A/B/C/D IPL, normal/manual keyswitch, preflight checks, detached operation, repeat last IPL, 5250ng, tn5250, custom clients, managed em34xx and TTerm profiles, optional automatic console launch, plain Telnet for own-code twinax and an embedded native Control Panel |
| Hardware | Guided and advanced offline configuration, native validation, expanded CISC memory, private disks including B10 6105-020, own-code 2507/6140 profiles, optional firmware, B10 panel and experimental 6152 SDLC |
| Media | Integrated tape and optical workspace, searchable library, tape contents inspection, blank tapes, ordered local media sets, live mount/change/eject and explicit optical or tape D IPL |
| Diagnostics | Live logs, session and build provenance, SRC lookup, offline AS/400 hardware reference, optional Linux/macOS host-process monitoring and console previews |
| Builds | Automatically maintained upstream Solstice on Linux and macOS, Linux QA runner, custom build registration, per-VM selection, update logs and rollback |
| Remote operation | SSH host discovery, verified offline publication, reviewed systemd installation and lifecycle controls, remote hardware/disk configuration, live tape and CD-ROM changes, direct LAN consoles and printer viewing |
| QA and networking | Native QA pack discovery, validation, execution and retained VM import; Linux TAP provisioning and existing bridge selection |
| Desktop customization | Seven appearance themes, customizable columns, grouped toolbar and right-click actions |

Features depend on the selected emulator build and guest release. Native configuration validation is not proof of a successful IPL. The manager does not supply licensed IBM operating systems, firmware or installation media.

## Quick start (Ubuntu / Linux and macOS)

Ensure Git is available (`sudo apt install git` on Ubuntu if needed). On macOS, install Python 3.11+ with venv support first (see the [macOS guide](docs/MACOS_INSTALL.md)). Install the manager once:

```bash
git clone https://github.com/solstice-project/solstice-vm-launcher.git
cd solstice-vm-launcher
./install.sh
```

The installer checks for Python 3.11+ and its setup support, offers to install missing Ubuntu/Debian packages with sudo (only after confirmation), and installs the manager as your normal user. Initial setup requires Internet access. On other Linux distributions, provide Python 3.11+ with venv support using your package manager. Do not run the entire installer with sudo.

On macOS, the installer uses the existing local environment, requires no Homebrew or sudo, and offers to configure PATH for zsh if needed. Open a new terminal after accepting that option. The installer also creates `~/Applications/Solstice VM Manager.app`. Keep the checkout in place.

Open **Solstice VM Manager** from the Linux application menu or the macOS Applications folder in your home directory. On either platform you can also type:

```bash
solstice-vm-manager
```

If the command is not on your PATH yet, use `~/.local/bin/solstice-vm-manager` or `python3 launch.py` from the checkout. The installer handles Python dependencies privately; no activation or system-wide Python packages are needed.

For a headless or SSH session, no desktop install is required. From the checkout:

```bash
python3 launch.py --text
```

Alternatively, use `solstice-vm-manager --text` if the desktop installer has run. If GUI dependencies need repair after an update, close the manager and run `solstice-vm-manager --repair` (or rerun `./install.sh` from the checkout). Normal launch does not download GUI packages.

To run a VM, select a compatible Solstice executable or use managed builds (Git, Cargo/Rust, upstream build prerequisites and repository access). Configure a client for the chosen console protocol (TN5250, TWX1 or plain Telnet), if needed. For optional QCOW2 inspection install `qemu-utils` on Ubuntu.

Application settings use General, Emulator, Console / Terminal, Monitoring and Preferences tabs. Select one terminal client; inactive client settings are retained for later use.

### First run

1. Choose your VM root (default `~/solstice-vms`) and media library (default `~/src/solstice/media`).
2. On Linux or macOS, if no executable is found, choose **Yes — install and build Solstice (recommended)**. After saving setup, the manager checks Git, Rust/Cargo and the C compiler/linker, offers to install missing Ubuntu/Debian packages with your explicit approval on Linux or explains missing Apple tools/Rust on macOS, then downloads and compiles Solstice with a live log. If automatic package installation is unavailable, it provides a terminal command and a recheck option. Choose an existing executable or defer instead if preferred. Managed builds require network access and a compatible Rust toolchain. The upstream source is public; the manager does not store Git credentials.
3. Configure an external TN5250 client (including [5250ng or tn5250](docs/GUI_USER_GUIDE.md#5250ng-and-tn5250), managed em34xx or TTerm profiles) and optionally enable automatic console launch after IPL, or skip console setup until later.
4. Import a stopped VM, or use **Create** to configure a blank machine and select your own authorized installation media.
5. Review the hardware and preflight checks before IPL. Use an unused console port and unique guest network identity.

Host TAP provisioning, emergency Force Stop, managed QA execution and remote publishing require Linux. macOS vmnet connectivity requires upstream support and authorization. See the [Homebrew-free guide](docs/MACOS_INSTALL.md).

## Documentation

- [What's new](docs/WHATS_NEW.md) — recent merged updates and compatibility guidance.

- [Native macOS installation without Homebrew](docs/MACOS_INSTALL.md) — native installation walkthrough and known limitations.
- [Feature list and user guide](docs/VM_MANAGER_GUIDE.md) — overview and everyday workflows.
- [Desktop GUI user guide](docs/GUI_USER_GUIDE.md) — detailed controls, hardware, media, networking, QA and remote workflows.
- [Text launcher reference](docs/TEXT_USER_GUIDE.md) — portable menu-based workflows and configuration.
- [AS/400 hardware configuration](docs/AS400_HARDWARE.md) — CISC memory, B10 storage, own-code profiles and operation.
- [QA Pack integration](docs/QA_PACKS.md) — native runner, media mappings and retained state.
- [SNA over Ethernet lab](docs/sna-over-ethernet-v2r3-v3r1-2026-11-14.md) — anonymized technical walkthrough.
- [SRC catalog](docs/SRC_CATALOG.md) and [tape product catalog](docs/TAPE_PRODUCT_CATALOG.md).
- [Roadmap](ROADMAP.md) and [development history](CHANGELOG.md).

## Safety and preservation

- Keep original archival media unchanged; use private working copies and independent backups.
- Shut down the guest normally before stopping its emulator, cloning, or editing hardware. Force Stop is an emergency action only.
- Never share writable guest disk or tape images between running VMs.
- Treat template protection as a manager-level safeguard, not filesystem immutability.
- Keep listeners on loopback unless a trusted, appropriately protected network requires direct access. Use trusted SSH host keys for remote operation.
- Confirm guest I/O is complete before ejecting or exchanging media. Native status and process checks do not guarantee guest-level success.

## Development

The text and graphical launchers share Python management services. New features should preserve existing VM layouts, metadata, settings, user-selected builds and safety checks. Use synthetic fixtures rather than real guest data or private configuration.

Run both test discovery suites from the checkout, with the desktop dependencies installed for GUI coverage:

```bash
QT_QPA_PLATFORM=offscreen .venv/bin/python -m unittest discover -v
QT_QPA_PLATFORM=offscreen .venv/bin/python -m unittest discover -s tests -v
```

See [Contributing](CONTRIBUTING.md) for development and documentation guidance.

## License

Solstice VM Manager is available under the [MIT License](LICENSE). The separate Solstice emulator and optional terminal clients retain their own licenses. See their respective projects for terms; PySide6 and pyte are installed separately through their Python distributions. IBM operating systems, firmware and installation media are not included or licensed by this project.

## Development status

The project is maintained in the [Solstice Project organization](https://github.com/solstice-project). The feature list above describes merged functionality at the documentation review baseline, not unmerged experiments. Windows support, further macOS validation, remote ordered media sets/blank tapes and integrated offline disk exploration are in development. See the roadmap for scope and limitations.
