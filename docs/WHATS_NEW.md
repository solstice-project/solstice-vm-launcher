# What's new in Solstice VM Manager

## December 30, 2026 — v0.2.0 macOS parity

- Guided macOS Solstice download, build, update, provenance and rollback using native Apple tools and Rust, without mandatory Homebrew.
- Native Finder/Dock application in your home Applications folder; CLI and repair remain available.
- Cocoa em34xx discovery, managed profiles and verified existing-session focus.
- Safe offline rename/delete and APFS copy-on-write cloning with a normal-copy fallback.
- vmnet shared/host-only/bridged validation and live LAN cable reattachment.
- Native per-VM CPU, memory, disk I/O and uptime.
- Verified running executable and session for live tape/optical media, including ordered sets.
- Dedicated Printer Output workspace remains available.

The maintainer completed Intel MacBook acceptance testing, explicitly confirming fresh installation, guided builds and live tape mount/eject. Combined CI passed on Ubuntu, Intel macOS and Apple silicon. Apple silicon end-to-end guest operation is not yet established. Emergency Force Stop, managed QA execution and remote VM publishing remain Linux-only; the app bundle references its checkout and is not notarized.

See the [macOS compatibility matrix](MACOS_COMPATIBILITY.md) for limitations and [installation guide](MACOS_INSTALL.md) for setup.

## December 26, 2026 — Solstice 0.6.1 integration

This update brings a substantial set of AS/400 hardware, networking and
diagnostic improvements to the **desktop VM Manager**. These are launcher
changes merged into `main`, not a new emulator release or a claim of complete
feature parity with Solstice 0.6.1.

Linux is the primary supported host. Several features depend on the associated
Solstice build; older and custom builds may not accept the new declarations.
The launcher does not distribute IBM operating systems or firmware.

### Highlights

| Feature | Where to find it |
| --- | --- |
| B10 2507 and panel firmware status, UDP SDLC | Hardware → System → B10 MFIOP |
| Embedded Meridian/SNA routes | Hardware → Meridian / SNA |
| Native 2617 Ethernet and ROM management | Hardware → LAN adapter → Configure LAN… |
| RISC 2617 Ethernet (stand-in) | Create native AS/400 or Hardware → LAN adapter |
| 9404 Model 200 | Create native AS/400 → V3R2 (Model 200) |
| Automatic suggested VM name | Create native AS/400 |
| Instructions trace logging | Hardware → System → Tracing… |
| Graphical hardware-specific control panel | Control Panel → Open Hardware Panel |
| System/38 saved-state compatibility advisory | VM preflight/health check |
| Native A02/F02 2661 layouts and hybrid workstations | Create native AS/400 / Hardware |
| Native TWX1 connection details and TN5250 Text Assist | Hardware → Workstations |
| Diagnostic controls, Ethernet MAC, macOS vmnet and live LAN cable | Hardware / Power |

### B10 communications and firmware

The B10 MFIOP editor shows whether the 2507 ROM and the control panel firmware
are installed, staged, missing, invalid or not required. Reopening the editor
does not require importing existing firmware again.

Modern UDP SDLC pseudowires are supported for the native B10 6152 communications
adapter, alongside existing legacy TCP and embedded Meridian declarations.
Local and optional peer endpoints are configured separately; a UDP port is
checked independently of TCP. The emulator build determines which transports
it supports.

### Meridian / SNA

Meridian is a communications converter/router integrated into Solstice. It lets
native SDLC lines reach other SNA systems through Ethernet/TAP, DLSw or a Snusnu
concentrator, without needing a separate physical SDLC network.

On a stopped local VM, use **Hardware → Meridian / SNA → Add route…**.
A B10 must have explicit native MFIOP own-code enabled. A System/38 can select
transmit OUs 20–27. Enter the SDLC station address, converter role and
destination. The converter's primary/secondary role is opposite the guest's.

The Ethernet destination now has an editable **Existing host TAP** dropdown
populated from the host; existing custom names are retained even if not
currently detected. Multiple stations can share one supported machine line.
Route settings are staged and reviewed before saving.

The launcher does not configure guest SNA lines, create those routes' host
interfaces automatically or verify connectivity. Advanced shared router
settings and remote network changes require separate review. Snusnu routing
is available for existing manually provisioned connections; a dedicated
account/gateway onboarding wizard is planned separately.

### Ethernet adapter choices

| Machine | Guided adapters | Native adapter firmware |
| --- | --- | --- |
| CISC AS/400 | 2617-001, 2625-001 | Optional 2617 own-code |
| RISC AS/400, hardware environment | 2723-001 (default), 2617-001 | Stand-in only |
| RISC AS/400, simulator environment | 2723-001 | Stand-in only |

The native 2617 option runs the adapter's firmware rather than Solstice's
stand-in implementation. In the hardware editor, select **own** code and either
extract the ROM using a user-owned V3R2 installation tape or import an existing
ROM. For a new VM, specify the V3R2 ROM source tape separately from the guest
installation tape.

Both raw 65,536-byte ROMs and 65,600-byte ROMs with a 64-byte media header are
accepted. Existing ROMs are reused or replaced only with confirmation.
The private image is stored in `storage/lan-2617.rom`.

Native adapter diagnostics can pause IPL for about two to three minutes, and
guest communication resources may change when switching between stand-in and
own-code. Review line descriptions against `WRKHDWRSC TYPE(*CMN)`. OS/400 V2R1
does not recognize the 2617; use the 2625 where needed. No guest Token Ring
adapter is included in this update.

### IBM 9404 Model 200

A separate **V3R2 (Model 200)** profile is available alongside the existing
V3R2 profiles. It uses processor feature 2030, the 917B-001 MFIOP and the
conventional 2661 workstation function.

- 8, 16 or 24 MB of main storage; 16 MB by default.
- 6602-030, 6606-030 or 6607-030 DASD; 6606-030 by default.
- 6378-001 tape drive. Disk position 7 is reserved for the tape and skipped.
- The automatically suggested VM name follows the selected model; a manually
  customized name is preserved.

Upstream demonstrates the V3R2 installation with temporary system-password
grace. A permanent authorized installation has not been verified.

### Hardware-specific control panel

**Open Hardware Panel** in the Control Panel workspace opens the separate
Solstice graphical hardware panel for a confirmed running, unprotected
AS/400. It is independent of the existing embedded terminal panel and generic
graphical window. Closing it does not stop the VM.

The panel must be the matching `solstice-as400-panel` executable beside the
registered Solstice binary. New Linux managed builds attempt the optional
package if it exists upstream. Existing builds are not modified automatically.

For a manually built installation, use a Solstice source checkout containing
the package (such as the tagged 0.6.1 source), and build it in the same Cargo
workspace and profile as the emulator:

```bash
cargo build --release --locked -p solstice-as400-panel
```

A missing package in an older checkout means that checkout does not contain
the panel; downloading Git refs alone does not update its working branch.

### Diagnostics and saved-state compatibility

Solstice 0.6.1 defaults to a stop-only `trace.log`. Enable full instruction
tracing in **Hardware → System → Tracing…** when investigating a problem;
choose **Build default** to remove the explicit setting. Full traces can
consume significant disk space. Operator logs and events remain available.

System/38 snapshots created with 0.6.0 cannot resume on 0.6.1. The manager warns
when it sees saved System/38 state, but does not inspect or convert the package.
Preserve the original build and snapshot; ordinary disk IPL is unaffected.
B10 own-code snapshot/resume remains unsupported.

### Native workstations and diagnostics (Phases 5 and 6)

The launcher adds native 2661 configurations for A02 and F02,
including primary and hybrid workstation layouts. Card position 3 is reserved
when Ethernet is declared. TWX1 endpoints provide manual connection
instructions; they are not TN5250 or plain Telnet ports. Conventional TN5250
stations can opt into Text Assist with a compatible client.

The diagnostic controls cover trace categories, stop-state controls and local
Ethernet adapter MAC and macOS vmnet settings. Live LAN cable control can
connect or disconnect the guest's simulated Ethernet link on compatible local
VMs; it does not modify the host bridge. Live guest and macOS testing is still
outstanding.

### December 28 follow-up (merged)

- This update corrects IPv6 address formatting in TWX1 instructions.
- This update migrates managed build retrieval to the new Solstice organization repository.
- This update adds explicit local em34xx TWX1 profile launch after IPL; no automatic
  launch or readiness probing. Remote and text-mode connections remain manual.

- This update adds the conventional IBM 3476-EA (24×80) display and terminal type. A compatible TN5250 client is required; this does not add an em34xx firmware model.
- This update adds guided blank 3370 model 1 and model 2 drives to existing stopped local System/38 VMs. Native Solstice creates the paired actuator images; guest MCR configuration is manual.
- IPL preflight reviews declared System/38 auxiliary disks and warns about conflicting 3370 declarations. Import/clone preserve filenames and snapshot companion files. System/38 snapshot resume in the launcher remains disabled; use the matching native Solstice build and a disposable copy for manual validation.

### Update an existing public checkout

After closing the manager, update the regular launcher checkout (rerun the installer once to register the new command and synchronize GUI dependencies):

```bash
git switch main
git pull --ff-only
./install.sh
solstice-vm-manager
```

If Git reports local changes or divergent history, review them before
proceeding; do not reset or discard existing work. For an older checkout with
unrelated Git history, clone the public repository into a new directory instead,
then reinstall. The manager's settings and VM directories are independent of the source checkout. Updating the manager is
separate from upgrading the registered Solstice emulator. Existing VM data,
settings and build registrations are retained. If the command is not on PATH, use `~/.local/bin/solstice-vm-manager` or `python3 launch.py` from the checkout.

### Validation and further reading

The integrated launcher passed GitHub CI on Linux. These checks do not prove successful guest
IPLs, hardware panel attachment or SNA connectivity for every configuration.
Use disposable VM copies for live validation and retain archival originals.

- [Desktop GUI user guide](GUI_USER_GUIDE.md)
- [AS/400 hardware configuration](AS400_HARDWARE.md)
- [Upstream Solstice 0.6.1 configuration](https://github.com/solstice-project/solstice/blob/v0.6.1/docs/configuration.md)
- [Development history](../CHANGELOG.md)
- [Roadmap — remaining parity and planned features](../ROADMAP.md)
