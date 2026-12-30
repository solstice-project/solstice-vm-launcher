# Solstice VM Manager
## Feature list & user guide
**Desktop GUI and text launcher | December 2026**

A practical companion to the Solstice AS/400 emulator, for preservation, experimentation and managing multiple OS/400 systems. The manager is a standalone launcher, not an emulator or a replacement for OS/400 administration. It works with existing Solstice builds and machine directories, and does not require emulator modifications.

**Edition:** baseline management workflows. See [What's new](WHATS_NEW.md) for later capabilities and validation status.

### At a glance
| Area | Capabilities on main |
|---|---|
| VM inventory | Search, sort, filter, configurable columns, console preview, hardware and session details |
| Creation & preservation | Blank CISC/RISC VMs, import local or SSH source, clone, rename, protected templates, archive/restore, lineage and notes |
| IPL & consoles | A/B/C/D IPL locally; N/M keyswitch; build selection; repeat last IPL; external TN5250 client |
| Hardware | Staged local and remote hardware and disk editors; native validation and backups |
| Removable media | Integrated tape and optical library; live local and remote mount/change/eject; ordered local media sets and local blank tape creation |
| Diagnostics | Health checks, live logs, SRC reference lookup, launch exit diagnostics and optional Linux/macOS performance monitoring |
| Printer output | Live local and remote print-job viewer, history, search, page breaks, reversible Clear jobs |
| Networking | Linux TAP creation, persistent NetworkManager TAPs, existing bridge selection, LAN checks |
| Remote administration | SSH host profiles, verified deployment, systemd installation and lifecycle, remote logs and consoles, one-time A/B/C IPL |
| QA & customization | QA pack library and execution, retained VM import, managed upstream builds, custom builds, seven visual themes |

### Where to start
- Sections 1–2: installation and everyday operation.
- Sections 3–4: creating and preserving VMs, hardware, media and printing.
- Section 5: builds, diagnostics, QA and networking.
- Sections 6–7: remote deployment and operation.
- Section 8: roadmap and troubleshooting.

**Project:** https://github.com/solstice-project/solstice-vm-launcher

<!-- PAGE -->
# 1. Install and configure
### Requirements
Use Python 3.11 or newer and a compatible Solstice executable, or Git/Cargo and upstream access for managed builds on Linux and macOS. The desktop interface uses PySide6; the portable text launcher uses Python's standard library. Ubuntu/Linux is the primary documented desktop and remote-management environment. Linux-only features include host TAP provisioning, certain process checks, emergency Force Stop and QA execution. Other operating systems have not been verified for all features.

See the [macOS compatibility matrix](MACOS_COMPATIBILITY.md) for Intel and Apple silicon validation targets and upstream requirements.

### Install on Ubuntu / Linux
```bash
git clone https://github.com/solstice-project/solstice-vm-launcher.git
cd solstice-vm-launcher
./install.sh
```
The installer checks Python 3.11+ and its setup support, offers to install missing Ubuntu/Debian packages with sudo only after confirmation, then manages private Python dependencies and registers a desktop application entry and user command. Run it as your normal user. Initial package downloads require Internet access. The desktop installer sets up the manager; managed emulator builds are handled separately by the manager.

Open **Solstice VM Manager** from the application menu, or use:
```bash
solstice-vm-manager
```
If the command is not on PATH, use `~/.local/bin/solstice-vm-manager` or `python3 launch.py` from the checkout. For a text-only environment (desktop installation not required):
```bash
python3 launch.py --text
```
### First-run setup wizard
1. **VM root:** select the directory containing VM subdirectories. Each VM has a `chassis.toml`; the default is `~/solstice-vms`.
2. **Media root:** select a shared installation/backup image directory, normally `~/src/solstice/media`. Approve creation of missing directories if necessary.
3. **Emulator:** follow the managed upstream build (the Linux default) or select a compatible compiled executable, for example `~/src/solstice/crates/target/release/solstice`. Keep IPL confirmation enabled initially.
4. **Terminal:** select managed em34xx, managed TTerm for Linux profiles, a custom TN5250 client, or no external terminal. Each client retains its configuration when inactive.
5. **Review:** verify the paths and options; select Save and open.

### External terminal integration
The GUI launches a separate TN5250 client rather than embedding one. Configure a command template in Settings using the syntax supported by your client. Placeholders include `{host}`, `{port}`, `{address}`, `{terminal_type}`, `{vm_name}` and `{target_os}`. IBM-3179-2 is the usual terminal type. For TTerm for Linux, begin with a working 3179-2 profile and keyboard map; the managed profile feature creates/reuses profiles per VM endpoint. Advanced TTerm setup is also available in the text launcher.

For em34xx, install the Qt application and required terminal ROMs separately, select managed em34xx profiles and enable automatic launch after IPL in Settings. See the [desktop guide](GUI_USER_GUIDE.md#managed-em34xx-consoles) for model mapping and limitations.

### Updates and settings
```bash
git switch main
git pull --ff-only
```
Restart the manager. Rerun the installer when dependencies change or the checkout moves. Both interfaces share settings, normally `~/.config/solstice-launcher/settings.json`; appearance and other UI preferences are separate. Closing the manager does not stop detached guests.

<!-- PAGE -->
# 2. Everyday VM operation
### Understand the main window
Select a VM row to see configuration, storage, lineage, sessions, notes, performance, media, live logs and printer output. Use the inventory search, sort headers, filters and Columns selector. State indicates an observed running/stopped/unknown condition, not successful guest startup. Last IPL records a launcher-observed process start. Target OS is intended release metadata, not a detected installed version.

### Toolbar reference
| Group | Actions |
|---|---|
| Create | New VM; Import VM |
| IPL | IPL dialog; Repeat last IPL |
| Console | Open configured TN5250 client |
| Power | Shutdown; Force Stop (emergency only) |
| VM | Hardware; Clone; Rename VM; Template; Archive / Restore; Target OS; Notes; Delete VM |
| Media | Integrated tape and optical workspace |
| Diagnostics | Log; Health |
| Remote | Remote VMs; Publish to Host; Remote Hosts |
| Tools | Host Network; Builds; QA Packs |
| Settings | Shared paths, executable and terminal settings |

IPL and Remote have a primary action on the main face and additional choices under the arrow. Other grouped buttons open their menus. Right-click a VM row for common VM-specific actions. Use View > Appearance to select one of seven themes: System, Solstice Dark/Light, IBM Classic and IBM 5250 Color/Green/Amber.

### IPL an installed machine
1. Select a stopped, unprotected VM and click IPL. For an ordinary boot, choose A and N (Normal), or the mode appropriate to your guest.
2. Select the emulator build and any required startup media. The dialog remembers prior selections; Default follows the current global selection, and a named custom build remains pinned for the VM.
3. Review native preflight checks and the displayed launch command. Resolve errors and consider warnings before confirming.
4. Follow Live Logs and open Console. Confirm the guest reaches its expected screen; a running process alone is not sufficient.

A/B/C/D and Normal/Manual keyswitch choices depend on the guest and emulator build. Local D IPL uses appropriate LIC installation tape or optical media. Repeat last IPL reviews a supported recorded command and repeats preflight; unsupported custom arguments require the ordinary IPL dialog.

### Shut down safely
Use the guest's normal OS/400 shutdown and verify the emulator has stopped and disk/tape activity has ceased. The local Shutdown action is experimental: it recognizes certain signed-on English 5250 command screens, previews the command field and requests `PWRDWNSYS OPTION(*IMMED) RESTART(*NO)` only after confirmation. Unsupported screens are refused; *IMMED ends jobs immediately. Use normal guest administration if uncertain. Force Stop is a last resort on supported Linux hosts and can corrupt guest data. Neither closing the console nor closing the manager powers off the guest.

<!-- PAGE -->
# 3. Create, preserve and edit VMs
### Create a blank machine
Choose Create > New. Select a target OS/400 release or Manual, machine model, memory, console port, disk types and count, tape device and optional printer/LAN. RISC machines can stage an LIC optical image. Review the chassis before creating. Creation produces blank hardware and private sparse disks; it does not install or IPL OS/400.

| Profiles | Scope |
|---|---|
| CISC | B10, A02, D02, F02 and F04; own-code B10 profiles for V1R1, V2R1 and V2R3 |
| RISC | 150 and 400; 810/820 presented VPD identities (not full machine emulations) |
| Release presets | V3R6 through V5R2 are starting points, not compatibility guarantees |

Use suitable LIC and OS media for the specific release and model. V5R2 full installation is not guaranteed; repository notes document partial installation progress and QA workflows. Existing B10/ZuluSCSI disk-image import via a template remains a text-launcher feature, not the GUI New wizard.

See the [AS/400 hardware guide](AS400_HARDWARE.md) for expanded memory, B10 disk layout, firmware, plain Telnet and panel operation.

### Import and clone
**Create > Import VM** copies a stopped machine directory, either from local storage or from a Linux SSH host. Review destination name and console/listener remapping. The original remains unchanged; invalid external/shared disk dependencies and unsafe links are refused. Remote import requires trusted SSH keys, rsync and Python on the source. Failed copies retain staging data for inspection; remote import can resume an unchanged transfer.

**VM > Clone** copies a stopped VM with its private disks and state, assigns a free console port and records its lineage. Before using copies on the same LAN, resolve duplicate guest identities, addresses and MACs. Rename an offline VM using the manager. Use Template protection for reusable baselines; clone before experimentation. Archive/Restore changes inventory visibility, not file placement or disk usage. Delete is permanent, restricted and separately confirmed.

### Hardware editor (local)
Open VM > Hardware on a stopped, unprotected machine. Guided pages cover system identity/memory, disks, tape, workstations, printers and LAN; Advanced exposes structured configuration fields. Review Change preview, Validate, then Apply. Native configuration validation is not an IPL test.

Disk operations create blank sparse raw 520-byte-sector images, attach compatible private images, detach without deleting, or select the load source. Geometry and duplicate image paths are checked; QCOW2 backing/external data and unsafe links are refused for new attachments. Existing disks are not resized. A dated chassis backup is created before saving. Review model and firmware changes carefully: they can prevent IPL. OS/400 ASP membership, disk initialization and safe removal are guest responsibilities.

### Preservation metadata
Use Target OS, Notes, Lineage, Sessions and build provenance to document a machine's origin, intended release and experiments. The manager cannot independently establish historical authenticity or installed OS version. Keep original archival disk and tape images separate and write-protected; work with copies.

<!-- PAGE -->
# 4. Media and printer output
### Integrated removable media
Open Media for the selected local VM. Both tape and optical drives are shown when configured; select a drive to filter the shared searchable image library. Folder and Recent filters help locate media. A larger modeless window is available.

For a running VM, inspect the live status and verify the actual running executable. Mount/change/eject only after guest I/O is complete. Writable tapes cannot be shared by multiple active guests; optical discs may be shared read-only. Compressed `.iso.gz` and `.iso.bz2` are supported when the selected build supports them. Unknown status blocks media changes. A failed tape exchange can leave the drive empty.

For a stopped VM, use Mount for IPL, Change for IPL or Clear IPL media to stage startup images. This changes remembered launch selections, not a live drive. The IPL dialog lets you choose the installation medium and D IPL when appropriate.

Use the ordered media set to arrange installation volumes explicitly and advance with Previous/Next; the manager does not guess the order or automatically swap volumes. Create blank writable `.tap` images and inspect tape contents from the workspace. The standalone text-mode Tape Media Manager is also available.

### Live Printer Output (local and remote)
1. In Hardware, configure a supported printer (for example 3812-1 at address 3.0) and an output folder such as `printers/3.0`. Apply while the VM is stopped.
2. Start the guest and use a correctly configured OS/400 printer/output queue. Select the VM's Printer Output tab (also available in Remote VMs).
3. Choose the printer. Follow latest job switches to new numbered output; Live refresh reads new pages about every 1.5 seconds locally or 3 seconds remotely while visible.
4. Select an earlier job to inspect it without automatic switching. Follow end controls scrolling; find text, copy the displayed report or copy the source file path.

Example OS/400 report (assuming printer routing is configured):
```text
DSPLIB LIB(QGPL) OUTPUT(*PRINT)
```
Solstice creates numbered `.txt` and `.scs` files per printer. It appends completed pages, rewrites the text at job end and saves raw SCS. The viewer handles those rewrites, preserves fixed-width columns and marks form feeds. SCS saved means the companion file exists, not proof that the guest report is complete. The preview is limited to the last 1 MiB and newest 2,000 visible jobs per printer.

**Clear jobs:** confirm to hide completed jobs for the selected printer. Unfinished and new output remains visible. The local preference persists across restarts; Show cleared jobs reveals older reports. Original files are retained to preserve numbering; clearing does not reclaim storage or alter guest spool queues. Physical printing and PDF export are future enhancements.

<!-- PAGE -->
# 5. Builds, diagnostics, networking and QA
### Manage emulator builds
Tools > Builds discovers or registers compiled Solstice executables. Maintain separate builds for stable operation and experimental hardware. On Linux the global default follows the latest validated upstream build by default. Named custom builds can be selected for an individual VM without changing the global default. Check for updates, inspect the build log or roll back from the desktop controls. The previous executable remains available after an unsuccessful update. Record the build fingerprint, session command and logs when reporting problems. A registered binary is not a guarantee of feature or release compatibility.

### Diagnose an IPL or runtime problem
- Diagnostics > Health checks the selected executable, chassis, VM state, protection, disk presence, console ports and host TAP. Preflight runs native configuration validation with the selected build.
- Live Logs selects operator logs and native session traces. Follow end, refresh, search, copy path and open folder are available. The preview is bounded (last 256 KiB); open the full file for complete investigation.
- SRC lookup supports a reference PDF and contextual lookup of source codes in the log. Use it as a diagnostic aid, not a substitute for the correct service documentation.
- Launcher-observed fast/nonzero exits produce diagnostic reports with actual command, build and recent operator output. Exit codes from unmonitored external processes may be unavailable.
- Performance provides optional Linux/macOS host process monitoring; it is not a measurement of guest ASP free space or OS/400 health.

### Host networking (Linux)
Tools > Host Network inspects interfaces and can provision a new TAP owned by the current user, optionally attaching it to an existing bridge. Review commands and authorize host changes. Temporary interfaces survive guest shutdown but not host reboot; persistent NetworkManager TAP provisioning is available on supported managed hosts. Do not use TAP creation to replace an existing physical bridge, routes or IP setup. Use distinct TAPs for concurrently running VMs.

For AS/400 SNA or TCP/IP communication over Ethernet, configure both host bridge/TAP connectivity and the guest's communications configuration. The launcher does not automatically configure OS/400 network settings.

### QA Packs workspace (Linux)
Tools > QA Packs discovers native packs from registered Solstice builds or user-selected folders. View and edit a private copy, validate with `solstice-qa check`, map installation media, review the command, and run the pack. Build the runner alongside the emulator if needed (from the Solstice project's `crates` directory):
```bash
cargo build --release -p solstice -p solstice-qa
```
Use Run setup to select the build/runner, map media, choose results directory and retain the VM. Live run shows phases and output. Run history opens reports and logs, compares outcomes, and imports a stopped retained machine even after failure. A failed pack remains a failed pack. Do not interpret a retained machine or a successful native config validation as a successful OS installation. The repository user guide includes a worked V5R2 model 810 QA example and media mapping.

<!-- PAGE -->
# 6. Deploy to a remote Linux host
The manager can operate from a desktop while the emulator runs independently on a Linux server. It uses ordinary SSH and systemd rather than a hypervisor-specific API. Remote deployment and service management are designed for the documented Linux-to-Linux workflow.

### Prepare the server
Install or build Solstice on the server, create a writable VM root, and arrange any required existing LAN bridge. Use an SSH server, Python 3 (with tomllib, Python 3.11+), rsync and the normal Linux system tools. Install OpenSSH client and rsync on the desktop. Establish the correct host key and SSH key/agent authentication in a terminal before using the manager. Do not disable strict host-key verification.

### Save a Remote Hosts profile
Open Remote > Remote Hosts > Add host. Enter a descriptive name, SSH destination (for example `user@solstice-server`), SSH port, VM root, emulator path, bridge if needed, console port range and systemd scope. The tested service installation workflow targets system services.

Select Inspect host to obtain a read-only report of architecture, memory, free space, emulator version/fingerprint, existing VMs, ports, interfaces, candidate console ports and service state. Apply saves the local profile only. No password is stored; inspect does not change server files.

### Publish an offline VM
1. Shut down the source VM normally and confirm it is stopped. Select Remote > Publish to Host and choose the saved profile.
2. Review remote name, proposed port mapping, dedicated TAP, remote build fingerprint and listener exposure. The default is loopback only. Enable direct LAN listeners only on a trusted, appropriately protected network.
3. Confirm the transfer. The publisher uses sparse-aware rsync, SHA-256 manifest checks, safe staging and a no-replace publication step. External/shared writable images and unsafe paths are refused.
4. Review the resulting deployment manifest and systemd unit drafts under `.launcher-deployment/` in the remote VM. Publication alone does not install or start a service.

The source is preserved, and the new copy receives a new lineage identity. Publication does not regenerate guest disk identities or network addresses. Never run a source and its published copy concurrently on the same network without resolving duplicate guest identities. An unsuccessful transfer retains a unique staging directory for inspection; automatic publish resume is not implemented.

### Install reviewed system services
Open Remote Hosts > Install services, select the publication and review the regenerated unit definitions. Install only by default; enabling at server boot and starting immediately are separate opt-ins. The reviewed terminal command uses interactive remote sudo. It refuses existing unit files and verifies the published configuration and executable. Dedicated TAP units verify owner/type/bridge before reuse and do not delete existing interfaces. Refresh/Inspect host afterward to confirm actual service state. No automatic emulator restart policy is installed.

<!-- PAGE -->
# 7. Manage remote VMs
### Remote VM Manager
Open Remote > Remote VMs, choose a host if several profiles exist, and select a VM. Inventory shows model, memory, VM lock, systemd state, boot-enable state, console and TAP. Automatic refresh is about every ten seconds when idle. Actions require a fresh inventory and a unique matching supported service for service operations; the manager matches effective boot commands and SSH account rather than guessing from names.

| Action | Purpose and limits |
|---|---|
| Console | Connect external TN5250 to the observed direct LAN listener; no automatic tunnel |
| Start | Start the installed service after stopped-state, port and TAP checks |
| IPL once | A/B/C and N/M, stopped VM; temporary override, normal service arguments restored |
| Stop / Restart | Host-level service operations; complete normal OS/400 shutdown first and confirm explicitly |
| Enable / Disable at boot | Change startup policy separately from running state |
| Recent logs / Follow logs | Accessible journal tail, or reviewed interactive sudo journal follow |
| Listener settings | Offline bind-address changes, native validation and backup |
| Hardware | Offline guided/advanced remote configuration and disk editor |
| Media | Live tape and optical mount/change/eject on the remote host |
| Printer Output | Live read-only printer file access via existing SSH; no sudo |

Direct LAN consoles use the saved hostname (or optional console host override) and the VM's console port. Loopback-only listeners require manual SSH forwarding. The direct-LAN preference affects future publication; it does not change existing VM listeners. Opening a service-operation terminal does not prove that the command succeeded. Refresh inventory after it completes and verify guest IPL via console/logs. Remote Stop/Restart is not a guest power-down command.

### Remote hardware editor
1. Shut down the guest normally, stop its service if needed, refresh and select the stopped, unprotected VM.
2. Click Hardware. Use the shared guided editor for model/feature, RAM, workstations, printers, tape and existing LAN adapter type; Advanced supports permitted optical and debug fields.
3. Review the diff, Validate against the actual remote Solstice executable, then Apply. The manager checks stale chassis hashes, remote port conflicts, service identity and protection, takes an exclusive VM lock, and writes a dated backup before atomic replacement.
4. Refresh inventory before starting the VM. Test IPL and keep the backup until satisfied.

Remote disk operations support creating blank sparse raw images, attaching private existing images, non-destructive detachment and explicit load-source selection. Existing TAP/service topology is preserved. Changing the model or firmware may render an installed guest unbootable. Live tape/optical changes are separate actions under Remote VMs > Media. Remote one-time D IPL is not offered yet. The supported one-time IPL workflow requires a simple non-root service without existing drop-ins or automatic restart policy.

<!-- PAGE -->
# 8. Roadmap and reference
### Remote media and disk operations
Use Hardware > Disk units > Disk operations for stopped, unprotected remote VMs. Review capacity, geometry, path ownership, load-source and native validation before Apply; detach preserves files, and no existing image is overwritten or resized. For a running managed VM, use Remote VMs > Media to browse server-side media paths, mount/exchange/eject and verify live drive status. Confirm guest I/O has completed. Remote ordered sets, blank tape creation and D IPL remain in development.

### Included on main vs. in development
| Feature | Status at documentation baseline |
|---|---|
| Grouped toolbar and right-click actions | Merged |
| Live printer viewer and Clear jobs | Merged |
| Guided remote hardware editor | Merged |
| Remote disk creation, attachment, detachment and load-source selection | Merged |
| Remote live tape / CD-ROM management | Merged |
| Managed upstream emulator builds and rollback | Merged |
| Remote ordered sets and blank tapes | Planned / experimental |
| Windows preview | Planned / experimental |
| Managed em34xx console integration | Included; additional guest compatibility testing needed |
| Remote D IPL; integrated offline disk exploration | In development / planned |
| Integrated remote guest shutdown | Planned |
| Remote backup and retrieval workflow | Planned; existing offline SSH directory import available |
| Printer PDF export / physical printing | Future enhancement |

### Troubleshooting quick reference
| Symptom | First checks |
|---|---|
| GUI will not open | Python 3.11+, run solstice-vm-manager --repair or rerun install-desktop.py; check terminal error output |
| VM not listed | VM root and chassis.toml, search and archive filters; refresh |
| IPL refused | Health report, stopped state, protection, exact build, ports, disk and TAP configuration |
| Console unavailable | Terminal template, actual port, listener address, remote firewall or SSH forwarding |
| Mount/eject unavailable | Verified running executable and live drive status; guest I/O; correct media path |
| Printer is empty | Configured printer folder, guest output routing, first completed page, correct selected printer/job |
| Remote action disabled | Fresh inventory, trusted SSH, unique managed service, stopped/protected state |
| Configuration rejected | Review native validator output; reopen on stale chassis; retain backup and avoid disk edits |

### Preservation rules
Use disposable clones for testing, keep original archival media unchanged, and make a separate backup before risky operations. Never force-stop a guest merely to change hardware. Avoid concurrent management edits and externally starting an emulator during offline editing. Treat every build's native config acceptance as a prerequisite, not proof of historical hardware compatibility or a successful IPL.

### Further reading and project links
- Repository and installation: https://github.com/solstice-project/solstice-vm-launcher
- Detailed GUI guide: https://github.com/solstice-project/solstice-vm-launcher/blob/main/docs/GUI_USER_GUIDE.md
- Roadmap: https://github.com/solstice-project/solstice-vm-launcher/blob/main/ROADMAP.md

Features depend on the selected Solstice build; this is not a certification of guest compatibility.
