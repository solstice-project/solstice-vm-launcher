# Solstice VM Manager — text launcher reference

For installation and desktop workflows, see the [README](../README.md) and [desktop guide](GUI_USER_GUIDE.md). This reference covers the portable Python 3.11+ menu-based launcher and shared management services. Examples use illustrative names and paths; substitute your own configuration.

## What it does

- Discovers VMs inside `~/solstice-vms` (or a chosen parent directory).
- Displays VM name, IBM model, memory, and TN5250 console port.
- Boots with IPL type **A/B/C/D**, keyswitch **N/M**, and optional tape image.
- Finds `.tap` files in the configured media library (default `~/src/solstice/media`).
- Starts in the foreground (live operator log) or in the background (operator
  log saved to `VM/launcher-logs`; menu remains available for another VM).
- Launches a configurable **TN5250 terminal emulator** on the selected VM's
  actual console port, manually from its menu or automatically after boot.
- Keeps one terminal launch command for all VMs; substitutes each VM's hostname,
  port, terminal type, or name at launch time.
- Optionally creates a per-port **TTerm for Linux** connection profile directly
  in TTerm's SQLite configuration database, carrying forward a selected
  working IBM 5250/3179-2 profile's **custom keyboard mapping**.
- Clones a **powered-off** VM, including its disk images and service-processor
  NVRAM, preserving the source. A free, unreserved console port is assigned to
  the clone automatically.
- Creates **new CISC VMs** using an existing chassis as a hardware template:
  either sparse blank 520-byte-sector disks for a fresh OS/400 installation,
  or private, checksum-verified copies of B10/ZuluSCSI disk images.
- Remembers a selected installation/LIC tape for the new VM's first **D-mode
  manual IPL**, without automatically booting or running installation functions.
- Discovers tape and disk-image sources in a configurable shared media directory
  (default `~/src/solstice/media`).
- Opens a standalone **Tape Media Manager** (`M` from the main menu): discovers
  live VMs, displays their mounted cartridges, creates blank writable `.tap`
  images, and loads/ejects cartridges without a VM reboot.
- Changes console port, main memory, and TCP listening address while preserving
  other chassis settings and comments.
- Shows disk configuration, load-source designation, tape device, and machine
  image/environment; offers the raw chassis contents for advanced editing.
- Remembers the Solstice executable, VM root, and last IPL/tape choices locally.

## Automatic upstream builds

On Linux, both launchers check `solstice-project/solstice` main on startup by default, fetch and compile only when the compiled revision differs, and activate the validated release emulator and QA runner together. The desktop remains responsive and reports update stages; the text launcher prints progress before displaying its menu. Existing registered custom executables, developer checkouts, running guests and guest storage are not modified. Git and Cargo must be installed and the upstream repository accessible via existing Git credentials. The setup wizard accepts an empty executable when following upstream; a pre-existing executable can serve as a fallback. If authentication, networking, compilation or validation fails, the previous executable remains available.

The global Default follows the newest successfully built upstream revision; choose a named custom build for an individual GUI IPL or select a custom global default in Settings. Older remembered Default entries are treated as following upstream; explicitly named VM preferences remain pinned. Repeat last IPL reuses the recorded executable and IPL options with the current Control Panel launch preference. Session history retains exact executable fingerprints and embedded commit information. Text-mode IPL also honors the shared external graphical Control Panel preference when the selected executable advertises the native no-panel flag.

Desktop controls: **Check for updates**, **Rollback**, **View Live Build Log**. During a check or compilation the main window displays an animated indeterminate progress bar and elapsed time (Cargo does not report a reliable overall percentage). Open the non-modal live log to watch compiler output, copy text, or open the full on-disk log or log folder. The final status includes the installed commit or a failure message and elapsed time. The log viewer follows the current attempt and shows the latest 128 KiB; complete logs are preserved on disk. Settings controls whether to follow upstream and whether to update at startup. Text Build Manager: C to update, P to roll back, M to follow upstream; Settings 7 toggles startup checks. Rollback holds the previous build until main advances or a manual update is requested.

The upstream repository moved to the Solstice Project organization with a new history. Existing managed checkouts fetch the new main ref explicitly without merging histories; validated old binaries and rollback remain available. Custom developer checkouts are not migrated automatically.

The managed checkout, Git worktrees, shared Cargo cache, immutable executable copies, active pointer and logs live in `settings-managed-solstice` beside the settings JSON (alternate config names get separate directories). The updater can recover an already compiled revision after an interrupted activation by validating its source revision, emulator version and QA command interface. The native QA runner may report usage with exit status 2; this is accepted only when the expected interface is present. Previous builds remain on disk to protect running guests, recorded IPL commands and QA pack paths; only one previous revision is offered for rollback. Do not remove revision directories while they are in use. This initial implementation does not update remote hosts or manage custom branches.

## Build selection and VM archive

Use **B — Build Manager** to discover compiled Solstice builds under
`~/src` or register an executable manually. The global default applies to
every VM. In a VM menu, option **9** selects a temporary override; returning
to the VM list discards it.

Use **A — Archive this VM** in a VM menu, or **A — VM Archive** on the
main menu for bulk archiving. Enter comma-separated active VM numbers and
confirm with y (Enter defaults to No). Running VMs and VMs with unknown lock state are skipped.
Select an archived VM by number to restore it.

Archiving only changes visibility in the main launcher list. It records
the VM's resolved path in the launcher settings JSON; it does not move,
compress, delete or alter any VM files. It does not free disk space or
replace backups. The tape manager, chassis templates and port reservation
checks continue to see all VMs, including archived ones. Back up your
launcher settings to preserve archive membership.

## VM lineage

Use **L — VM Lineage** on the main menu to see the family tree, including archived
VMs. Use **L — View VM lineage and notes** inside a VM menu for its metadata.
New clones automatically receive a fresh UUID and a confirmed parent reference.
New installations and disk imports record their creation method, hardware
template and disk-import provenance (a template is not a clone parent).

Existing VMs can be registered with unknown ancestry using **I**. Use **P**
to record a historical clone parent with supporting evidence and confirmed or
inferred confidence. Existing recorded origins cannot be overwritten in this
workflow. Use **N** in an individual VM lineage menu to edit notes.
The family tree flags duplicate IDs, missing parents and cycles. Copies made
outside the launcher may retain duplicate IDs; they are not silently treated
as distinct clones.

For historical migration, select **M** in the lineage menu and enter a path to your own reviewed schema-1 JSON file. See the [synthetic example](../examples/lineage-migration.example.json). The manager previews entries before applying ready ones; do not apply example ancestry to real machines. Existing per-VM lineage metadata is unchanged.

Metadata lives in `vm-lineage.json` inside each VM directory. It travels with
backups and does not modify guest disks or chassis. No historical parent is
guessed automatically. Archived VMs remain visible in the family tree.

## Protected VM templates

Use **T — Protect as template** in a VM menu to mark an offline VM as a
reusable baseline. The main menu displays `[TEMPLATE]`. The launcher
blocks direct boot and console port, RAM and bind-address changes.
Cloning remains available; new clones do not inherit the protection marker.
Use T again and explicitly confirm to remove protection.

Protection is stored in the portable `.solstice-template` marker in the
VM directory. This is launcher-level protection, not filesystem immutability:
direct Solstice commands, other software and manual edits can bypass it.
No filesystem permissions or disk contents are changed. Keep independent
backups of important templates.

## Offline hardware configuration editor

Select a VM and choose **H — Hardware configuration editor**. Select the
Solstice build first with option 9 if the VM needs a custom executable.

The editor displays current model-specific hardware and stages changes in
memory. Edit memory, disk units, tape device, displays, printers, Ethernet,
listen addresses and diagnostics. Advanced TOML key editing allows custom
hardware fields and processor/model changes (which may prevent an existing
OS/400 installation from IPLing). Existing unrelated fields and comments are
preserved; unusual TOML layouts are refused rather than rewritten.

- **9** shows a unified diff and planned new disk files.
- **V** validates against the selected executable without changing the chassis.
- **S** displays the diff and asks for explicit confirmation before applying.
  The editor revalidates, checks the VM state and original chassis, creates a
  dated backup, and atomically replaces the declaration.
- **B** cancels without creating disks or saving the chassis.

Disk operations distinguish attachment of an existing private local image
(exact known geometry required; QCOW2 inspection requires qemu-img) from
explicit creation of a new sparse raw 520-byte-sector image. Detaching a
disk never deletes its file. The current load source cannot be detached
until another is designated. Unknown/custom geometry is not offered for
new disks. The existing model and guest LIC must support the selected
devices; native validation is not an IPL test.

Protected templates and running/unknown-state VMs are refused. Do not
start a VM using another program while editing it: the editor rechecks
state but is not a distributed transaction or an external filesystem lock.
No existing disk image is resized, reformatted or overwritten. If applying
fails after allocating a new blank image, that file is retained for review.
Back up important VMs before hardware changes.

The editor service in `solstice_editor.py` is independent of terminal
prompts and is shared with the desktop GUI. The text menu is in
`solstice_editor_menu.py`.

## Requirements

- Python **3.11 or later** on Linux, macOS or Windows.
- On Linux, Git, Cargo/Rust and upstream build prerequisites for managed updates, or an existing Solstice executable for manual use. GitHub access must already be configured (e.g. Git credential helper); the manager never stores credentials.
- Existing Solstice VMs with `chassis.toml` and their disk images.
- A TN5250 client that can identify itself as **IBM-3179-2**.
- For new VM creation, an existing working VM's chassis provides the emulated
  machine/feature/IOP/tape hardware template. The template's disk data is **not** copied.
- To inspect or import **QCOW2** images, install `qemu-img` (e.g. `qemu-utils`
  on Ubuntu). Raw B10/ZuluSCSI 520-byte images require no extra utility.

Python 3.11's built-in `tomllib` is used to **read** chassis files. Targeted
updates preserve the existing TOML format and comments. No additional TOML
writer or binary dependency is installed.

## Starting the text launcher on Linux

**GitHub checkout (recommended for ongoing development):**

```bash
git clone https://github.com/solstice-project/solstice-vm-launcher.git
cd solstice-vm-launcher
```

Alternatively, use a source archive of the repository. From the checkout or extracted directory, run:

```bash
python3 solstice_launcher.py \
  --vm-root "$HOME/solstice-vms" \
  --solstice "$HOME/src/solstice/crates/target/release/solstice"
```

The arguments above are optional after the first run; the default VM root is
`~/solstice-vms`, and the script automatically looks for the known Solstice
release binaries. The `S` (Settings) menu lets you adjust either path later.

To launch just with the defaults:

```bash
python3 solstice_launcher.py
```

### Live tape management (companion utility)

Select **M — Tape Media Manager** from the launcher's main menu, or run it
independently while your VMs are operating:

```bash
python3 solstice_media_manager.py
```

Both entry points use `~/.config/solstice-launcher/settings.json`, including
the Solstice executable, `~/solstice-vms` VM root, and shared media directory
(normally `~/src/solstice/media`). Standalone overrides are available:

```bash
python3 solstice_media_manager.py --help
```

The manager's actions:

- **M — Mount:** Select a running VM and an existing `.tap` image. It runs
  `solstice media VM --tape load PATH` and checks the result. An occupied tape
  drive must be ejected first. It refuses to mount a cartridge if a different
  running VM is already using that image.
- **E — Eject:** Select a running VM and confirm that OS/400 has finished its
  tape operation, then run `solstice media VM --tape eject` and confirm the
  drive is empty. **Do not eject during a save, restore, or tape read.**
- **N — New blank tape:** Create a zero-byte SIMH `.tap` image in the configured
  media directory, without replacing an existing name. Optionally mount it on
  a running VM immediately. A zero-byte image is an intentionally uninitialized
  cartridge; initialize and label it using OS/400's `INZTAP` command before
  commands such as `SAVLICPGM` that require a standard labeled tape.
- **L — List tapes:** Show names, sizes, and the internal EBCDIC `VOL1` label
  when present. The Linux filename and internal tape volume name are distinct.
- **R — Refresh:** Recheck running VMs and current tape status.

The shared tape browser looks in the media directory and its `tapes/` subfolder,
just as the launcher does. It does not rename, reformat, overwrite or delete
existing images. File creation is exclusive, and live media operations require
an emulator acknowledgement. On Linux/macOS, a VM is considered running only
when it holds Solstice's actual `.lock` file. A stale `sessions/current` pointer
or remembered launcher PID is never treated as proof of a running machine.
On Windows, reliable lock-based live detection is not yet implemented, so
mount/eject requests fail closed instead of guessing.

The manager does **not** automatically initialize a tape inside OS/400, force
an OS/400 tape file closed, or guarantee that the guest has finished I/O. Take
care to end each tape operation at the guest before changing cartridges. If
the emulator executable is from an older Solstice version without live media
commands, update that executable before using this utility.

For help with other paths or portable configurations:

```bash
python3 solstice_launcher.py --help
```

The launcher does not change `chassis.toml` unless you deliberately edit VM
settings or create a clone. Running a guest naturally writes to its disk images,
and launches create operator/terminal log files in the VM directory.
Launcher preferences are stored in `~/.config/solstice-launcher/settings.json`
on Linux (or the appropriate platform configuration directory).

## Configuring and launching a TN5250 terminal emulator

1. From the main launcher menu, press **S** (Settings), then **3**
   (Configure terminal emulator).
2. Enter a descriptive name for your installed terminal emulator.
3. Enter its launch **command template**. Use placeholders so the command
   follows the VM currently selected in the launcher.
4. Choose whether to launch the terminal automatically after Solstice starts.
5. From any VM's submenu, select **8** to launch the configured client
   manually, even when auto-launch is disabled.

Available placeholders:

| Placeholder | Example | Meaning |
|---|---|---|
| `{host}` | `127.0.0.1` | Local address that reaches this VM's console |
| `{port}` | `2326` | Console port from this VM's `chassis.toml` |
| `{address}` | `127.0.0.1:2326` | Host and port together; IPv6 uses `[::1]:2326` |
| `{terminal_type}` | `IBM-3179-2` | TN5250 terminal type |
| `{vm_name}` | `demo-v2r3-clone` | Name of selected VM |
| `{target_os}` | `V3R2M0` | VM catalog target OS release, or `Unknown` |

For clients that accept a window-title argument, include `{target_os}` in the existing title template, for example `--title "{vm_name} - {target_os}"`. Use the actual title option supported by your client. This is catalog metadata, not a detection of the installed guest OS. Existing launch commands remain compatible. TTerm uses the profile name rather than a separate window-title argument.

For example, if **your particular terminal program** accepts `--host` and
`--port` options, its command template would look like:

```text
path-to-your-tn5250-client --host {host} --port {port}
```

Or, if it accepts a combined host-and-port argument:

```text
path-to-your-tn5250-client {address}
```

These are template illustrations, **not commands guaranteed to work with a
specific terminal program**. Use the actual argument syntax supported by the
client installed on your computer. Paths containing spaces need quotes.

Commands are passed as individual arguments directly to the executable (no
implicit shell), so shell redirection, pipes, and aliases are not interpreted.
Environment-variable paths such as `$HOME` or `%USERPROFILE%` are expanded.
For a text-based terminal program that expects interactive keyboard input,
use a command that starts it in its own terminal window (e.g. through an
installed terminal application), not directly in the launcher's menu terminal.

The auto-launch option works with **both foreground and background** Solstice
boots. It waits up to 15 seconds for the configured TCP port to be bound,
without interrupting an existing TN5250 session. If the terminal executable
cannot start, the guest keeps running; the launcher reports the error.

### TTerm for Linux: automatic profiles, IBM 3179-2 and right-Ctrl Enter

The Linux version of TTerm supports launching a saved profile via
`ttermlinux -p "Profile Name"`, but does not document direct host/port options.
The launcher can create profiles on demand rather than asking you to maintain
one manually for every Solstice console port.

1. Configure a working **IBM 5250, model 3179-2** connection in TTerm itself.
   Set up its keyboard mapping, including **right Control → 5250 Enter**.
   Save it as a normal TTerm profile, using a keyboard map you have tested and prefer.
2. In the launcher, choose **S → 4** (Configure TTerm automatic profiles).
3. Enter the location of TTerm's `tterm.db`, typically
   `~/.config/tterm/tterm.db` on a typical Linux installation.
4. Select the numbered, working 3179-2 **template profile**. The launcher
   preserves its `keymap_id` (reusing the existing keyboard-mapping record), emulation,
   `IBM 5250 Mode`, colors and other display preferences unchanged.
5. Choose the generated profile name template (for example `Solstice {target_os} - {port}`) and whether to auto-launch TTerm after boot. Existing `Solstice {port}` templates are retained until changed.

To change the name in the desktop launcher, open **Settings → Console / Terminal**, enter:

```text
ttermlinux -p "Solstice {target_os} - {port}"
```

Enable **Automatically create missing TTerm profiles** (if the database and source profile have already been configured). The managed profile name comes from the same command that is launched. On port 2326 with target release V3R2M0, the launcher creates **Solstice V3R2M0 - 2326** if needed and reuses it on subsequent launches. It copies the template, sets host and port, enables auto-connect and clears copied passwords/login macros. You may also use `{vm_name}`; `{port}` is required. Display flags such as `-m` may follow the quoted profile name. TTerm has no documented independent title switch.

Changing the template or target release can create a differently named profile. Existing profiles are never renamed, overwritten or deleted.

The integration keeps using different profiles for different ports, so it is
compatible with multiple simultaneous Solstice VMs. The generated profiles
retain the template's keymap selection; the launcher does **not** invent a new
right-Control key-code mapping. In the uploaded test configuration, the 3179-2
model is encoded as `IBM 5250 Mode = 54`. The launcher currently requires that
observed model value to avoid silently creating a different terminal type.

**Important safeguards:** TTerm's SQLite database is a private application
configuration format, not a documented API. This integration is opt-in and
should be tried with TTerm closed for the first launch. It **adds** profiles,
never rewrites an existing profile, and makes a SQLite-consistent backup in
the same directory (`tterm.db.backup-...`) before each insertion. If a profile
name already exists but does not match exactly the expected managed settings,
the launcher refuses to modify it. Do not commit the TTerm database or its
backups to GitHub: saved profiles may contain credentials. The repository's
unit tests and an offline database clone test verify profile generation, but
the live TTerm application must still confirm that it recognizes a newly
created profile, especially when an existing TTerm session is already open.

Other terminal emulators continue to use the existing **S → 3** command
template, unchanged. Turning off TTerm integration does not delete profiles.

### 5250ng and tn5250

Run `python3 solstice_launcher.py` and choose **S → 9**. Select **5250ng** or
**tn5250**, set the executable path or leave it blank to search PATH, and choose
whether to open the console after IPL. Enter `-` to clear a saved executable or
terminal wrapper path. **Open Console** is option **8** in the VM menu.

- With **tn5250**, leave the wrapper blank to use the current interactive TTY
  from **Open Console** or after a **background** IPL. The launcher menu
  resumes when the curses client exits. For a headless Ubuntu host or SSH
  login, allocate a TTY (for example, `ssh -t HOST`) and use background IPL
  so the VM's operator log goes to a file.
- Foreground IPL uses the current terminal for the Solstice operator log,
  so automatic tn5250 uses xterm (or the configured terminal wrapper).
  When launching without a TTY, tn5250 likewise requires a window wrapper.
  An explicit wrapper always takes precedence over the current TTY.
- **5250ng** opens a graphical window and requires a graphical session.
  Both modes use the VM's station 0.0 model and console listener.

See the [Ubuntu setup and live verification steps](GUI_USER_GUIDE.md#5250ng-and-tn5250)
for install links, supported station models and remote console behavior.

### Managed em34xx consoles

Install [em34xx](https://github.com/cyberdotgent/em34xx) and import the ROMs for the terminal models you intend to use through its ROM manager. In desktop **Settings**, open **Console / Terminal**, select **em34xx — managed profiles**, choose the Qt executable (default `/usr/local/bin/em34xx-qt`), and enable **Launch terminal after IPL** for automatic console launch. The setup wizard offers the same managed mode. The text launcher uses Settings → 8. Existing TTerm integration remains available when TTerm is selected; managed TTerm creation is disabled while em34xx is selected.

For local IPLs the launcher waits up to 15 seconds for the console port to become bound without opening a competing terminal connection. The console opens with the VM's actual configured station identity, hostname and port. A terminal launch failure does not stop the guest; inspect the launcher log and use Console to retry. Remote consoles can also be opened manually from refreshed remote inventory.

Profiles are created on demand under em34xx's profile directory (honoring `EM34XX_USER_DIR` and `XDG_DATA_HOME`). Matching profiles are reused and display preferences preserved; conflicting profiles are not overwritten. No ROMs, passwords or TLS certificates are installed.

| Solstice console device | em34xx model |
| --- | --- |
| 3179-2 | 3487-HC |
| 3477-FC | 3477-FC |
| 3477-FG | 3477-FG |
| 5251-11 | 3487-HG |

A B10 running OS/400 V1R1 reached sign-on with 3179-2 / 3487-HC. Native 3477-FC initialization was unreliable in that test; the launcher warns when a 3477 console is selected for a V1R1 target. Other combinations require guest validation. The manager never silently changes the declared station device. Use trusted local or appropriately protected network connections; generated sessions are non-TLS.

## Native B10 creation and operation

Choose the V1R1, V2R1 or V2R3 B10 own-code release profile, or select
the MFIOP mode and workstation layout independently. The hybrid layout
retains TN5250 at 0.0 and adds a plain Telnet display on another 6140 card
position. The B10 accepts 4–255 whole MB, with two 6100-015
drives by default. Enter the desired resource numbers during creation.
OS/400 V1 reserves disk space for a main-storage dump, so larger memory
can require a larger load-source disk.

The text hardware editor has a **B10 MFIOP / firmware** menu for mode
selection and optional firmware import. Use **B10 workstation controller
layout** for separate changes to the primary or hybrid console. Use **Advanced configuration
key** to edit clock and experimental 2507 line and rate settings.
The printer menu accepts addresses such as 2.0.1 for cable printers.
**Launch terminal** offers a display choice when multiple displays are
configured and selects the client for its protocol. In a real
TTY it runs telnet in the foreground. Otherwise it launches through
xterm. On a running own-code 2507 VM, **B10 hardware panel** shows the
native panel and provides key operations, Delayed Off, keylock, IPL type
and function selection.

See the [AS/400 hardware guide](AS400_HARDWARE.md) for V1 and V2 tape
changes, adding the second disk in the V2 installer, and the printer
to retain for system power-down.

## Create a new VM: fresh installation or B10 disk import

Choose **N** from the launcher main menu:

1. **Fresh OS/400 installation.** Select an existing VM as the hardware
   template, enter a new name and available console port, choose memory, then
   **pick a numbered Solstice CISC disk model and how many disks of that model
   to create**. Optionally add more disks of another model (16 total maximum).
   No manual sector count is necessary: the model determines the exact number
   of **520-byte sectors**. Select a `.tap` distribution tape. The launcher
   writes sparse, zero-filled *raw* `.hda` disks with those exact logical sizes.
   It does **not** clone the template's installed OS/400, DASD, or
   service-processor NVRAM.
2. **Import B10/ZuluSCSI disks.** Select the same hardware template and
   specify the original disk images for each virtual unit. Raw 520-byte-sector
   `.hda` / `.img` files are already in the byte layout used by Solstice:
   there is **no 520-to-512 conversion**, and the 8-byte sector tag is
   preserved. The launcher copies every byte into a private VM disk, computes
   SHA-256 during the copy, and verifies the copy independently. Source images
   are opened read-only and remain untouched. QCOW2 images can also be copied
   if `qemu-img info` confirms a 520-byte-aligned virtual capacity.

Both modes reuse the template's model, feature, machine image/environment,
IOP and tape-device definitions, with a new console port, your chosen memory
and new disk-unit definitions. Existing extra keys in the template's
corresponding disk-unit sections are preserved. New disk units (such as
`[disk_unit.2]`) can be specified in the wizard. Fresh disks are limited to
Solstice's published CISC models; imported disks remain subject to a
capacity check and may need different hardware settings. The launcher cannot
guarantee that imported B10 LIC will run on an emulated D02.

Solstice's `CISC_UNITS` registry currently lists these models for CISC VMs:

| Disk model | 520-byte sectors | Virtual capacity |
| --- | ---: | ---: |
| `6103-030` | 782,600 | 407.0 MB |
| `6104-030` | 1,931,265 | 1,004.3 MB |
| `6602-030` | 2,015,232 | 1,047.9 MB |
| `6606-030` | 3,842,048 | 1,997.9 MB |
| `6607-030` | 8,192,000 | 4,259.8 MB |
| `6100-015` | 616,392 | 320.5 MB |
| `9335-B01` | 835,812 | 434.6 MB |

The catalog is taken from
[`crates/solstice-system/src/dasd.rs`](https://github.com/solstice-project/solstice/blob/main/crates/solstice-system/src/dasd.rs).
These are *emulator*-supported models, not a promise that an older OS/400
release supports every one. Both `6100-015` and `9335-B01` are selectable
in the GUI, hardware editor and text wizards with a compatible Solstice build.

### Shared media library

The default is `~/src/solstice/media`, adjustable with **S → 5**.
The launcher discovers top-level files and these optional subfolders:

```text
~/src/solstice/media/
    v3r1-dist.tap
    tapes/
        b10-mulic.tap
    disks/
        disk-unit-1.hda
        disk-unit-2.hda
```

The shared disk images are **sources only**. Writable working copies are
stored under `~/solstice-vms/NEW_VM/storage/`; the selected tape is
referenced by its full path at boot. Source paths, sector counts, image sizes
and verified SHA-256 hashes are recorded in the new VM's
`disk-import-manifest.json`. The launcher never commits disk images,
installation media or provenance manifests to GitHub.

### First boot and important limits

Once created, select the new VM and choose **Boot VM**. Its default choices
will be **IPL D**, **manual keyswitch**, and the chosen distribution tape.
You can inspect the exact command before confirming. Nothing is automatically
IPL'd or erased during VM creation; subsequent LIC replacement and service
panel actions remain entirely under operator control.

- **Only AS/400 CISC 520-byte-sector images** are supported by this wizard.
  Keep 522-byte RISC disks separate. The program rejects raw files whose size
  is not an exact multiple of 520; it never silently trims or pads a capture.
- A B10 image's number of sectors may differ from the corresponding Solstice
  D02 disk model. Such a mismatch is flagged in the wizard. The model and
  LIC/hardware configuration must still be validated on the real emulator.
- A successful import **does not guarantee an IPL**. In our earlier B10 tests,
  device identity and persistent hardware/resource state were important;
  installing replacement LIC alone might not solve all incompatibilities.
- Do not import images actively being modified by ZuluSCSI or another running
  VM. Create an archival snapshot first. Copying checks source timestamps
  and size but cannot replace a proper offline snapshot.
- The wizard never invokes destructive AS/400 service functions. In
  particular, do not choose a disk-initialization function during a recovery
  attempt unless you explicitly intend to erase that VM's working copy.
- Source/target directories are never overwritten. A failed creation keeps
  its hidden `.NAME.partial-...` folder for inspection; you can recover or
  remove it manually after investigating. Blank raw images are sparse initially
  but will consume real disk space as OS/400 writes them.
- This feature is tested with synthetic images. **Validate the first new VM
  and IPL with your installed Solstice build** before using it for a larger
  preservation or LIC experiment.

## Suggested first experiment

1. Select a stopped, working VM in the VM list (for example, `demo-v2r3`).
2. Select **Clone offline VM for testing**. Call it `demo-v2r3-clone`.
3. Confirm that the original VM is powered down before typing `YES`.
4. The new VM is added to the list, with an unused port (typically 2326 when
   the source is using 2325).
5. Select the clone and **Boot VM**, choose IPL **A**, keyswitch **N**, no tape,
   foreground boot.
6. Connect your TN5250 client to `localhost:<displayed-port>`.

## Safety notes

- **Cloning a live VM is unsafe.** Fully shut down OS/400 and the Solstice
  process first. The text launcher explicitly asks you to confirm this. It cannot
  reliably determine whether *another* program has the VM's disk open.
- A clone refuses disk images that are absolute paths, missing, or symbolic
  links, so experiments cannot accidentally operate on an external shared disk.
- It never overwrites an existing VM directory. If a clone fails partway,
  its hidden `.VMNAME.partial-...` directory is intentionally **left alone**
  for inspection rather than deleted automatically.
- Linux clones use `cp -a --reflink=auto` to take advantage of copy-on-write
  filesystems; on other systems a regular copy is used. Allow time and disk
  space for a full copy if reflinks are unavailable.
- Changes to `chassis.toml` are **backed up** under names such as
  `chassis.toml.bak-YYYYMMDD-HHMMSS-xxxx`, and written atomically.
- If enabled, TTerm profile creation writes only to the selected `tterm.db`
  after making a 0600 database backup. Never share that database or its backups
  publicly; they may contain private connection details and passwords.
- The loopback interface (`127.0.0.1`) is recommended. Using `0.0.0.0`
  exposes Solstice sockets, **including its control socket**, to your network.
  Make that change only on a trusted, appropriately firewalled host.
- Before shutting down Solstice, shut down OS/400 normally. A force-killed
  emulator can leave an inconsistent disk image. This launcher intentionally
  does **not** provide a force-stop command in text mode.
- Foreground launch occupies this menu until Solstice exits. Background launch
  writes to a log and returns to the menu. The Recent Sessions view shows
  launch records and recent log lines; PID existence alone does not prove a
  VM is healthy or distinguish recycled PIDs.
- Terminal program stdout/stderr goes to `VM/launcher-logs/terminal-*.log`.
  Closing a terminal window is **not** the same as powering off OS/400.
- IPL D requires installation media: a tape image or optical ISO for a RISC VM. A/B/C/D acceptance beyond observed IPL A/D
  should be confirmed against your exact Solstice build (`solstice boot --help`).
- Existing-VM settings edits do not change `machine.image`, `model`,
  `feature`, disk type, disk image, tape device, or IOP type. New-VM creation
  uses the chosen hardware template and explicitly chosen disk-unit types.

## Tests

```bash
python3 -m unittest discover -s tests -v
```

The tests use temporary fake VM directories and never touch your real disks.

## Future possibilities

- Disk snapshot management and an explicit backup workflow.
- Detect live VM ownership more reliably using an opt-in lock protocol.
- More `chassis.toml` fields, with release/hardware compatibility checks.
- A richer keyboard-driven interface, while retaining the same simple core.
