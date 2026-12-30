# Solstice VM Manager — Desktop GUI User Guide

A practical guide to the PySide6 desktop interface for managing Solstice AS/400 virtual machines.

> **Scope:** The desktop GUI in `solstice_gui.py`, covering the merged capabilities described in the feature list and user guide. The desktop interface remains under development. The text-mode launcher has additional features; those differences are called out below.
>
> **Important:** The manager controls the Solstice *emulator process* and its files. It does not replace OS/400 operator procedures. In particular, shut down OS/400 normally before stopping the emulator or manipulating its disks.

## Quick start: the tasks you will use most often

The main window can be resized for smaller displays. Restored window geometry is fitted to the current screen's available work area. The live console preview can shrink, and the Performance, Media, Live Logs and Printer Output tabs scroll independently when their controls do not fit. Enlarge opens the full console preview; the Media workspace can still be popped out into a separate window.

### 1. Install and open the GUI

You need Python 3.11+ and a compatible Solstice executable, or Git/Cargo and upstream repository access for managed builds on Linux. Existing VMs are optional; the manager can create new ones. On Ubuntu, from the repository checkout, run:

```bash
./install.sh
```

The installer checks Python 3.11+ and its setup support, offers to install missing Ubuntu/Debian OS packages using sudo only after confirmation, then manages private Python dependencies and adds a **Solstice VM Manager** desktop entry and user command. Run it as your normal user. Initial dependency installation requires Internet access; on other Linux distributions, provide Python 3.11+ with venv support using your package manager.

Open **Solstice VM Manager** from your application menu, or run:

```bash
solstice-vm-manager
```

If the command is not on PATH, use `~/.local/bin/solstice-vm-manager` or `python3 launch.py` from the checkout. Use `solstice-vm-manager --repair` (or rerun the installer) to explicitly repair GUI dependencies; ordinary startup performs no package downloads. The text interface is available as `python3 launch.py --text` without desktop installation, or `solstice-vm-manager --text` after installation.

On first use (when the selected settings JSON does not yet exist), the desktop
opens a **Setup wizard** before displaying the inventory. The five pages show
step progress, clearly separated setting cards, larger labels and entry fields,
and a grouped final review. The wizard follows the selected appearance theme
(or the system theme for a new configuration); longer pages scroll when needed.
It explains and validates the following choices:

1. **VM directory** — existing machines are subdirectories with `chassis.toml`;
   new and imported machines are placed here. Default: `~/solstice-vms`.
2. **Media directory** — the reusable installation and backup media library.
   Default: `~/src/solstice/media`. An empty directory is fine. To create missing
   directories, explicitly check the creation option; nothing is created yet.
3. **Solstice executable** — if no executable is selected on Linux, leave
   **Yes — install and build Solstice (recommended)** to check the build
   prerequisites, offer to install missing Ubuntu/Debian packages with approval,
   then compile upstream Solstice and show the live build log. Choose
   **I'll configure Solstice later** to defer without a background build, or
   **I already have a Solstice executable** to browse for an existing executable, often
   `crates/target/release/solstice` within a Solstice checkout.
   Managed builds require Git, a usable Rust/Cargo toolchain, a C compiler/linker and network access.
   Missing packages are installed only after explicit approval and system administrator
   authorization via Polkit. If that is unavailable, copy the displayed terminal command,
   install the prerequisites yourself, and select **Check again**. If distro Rust is too
   old, install a current stable Rust toolchain for your user before rechecking.
   Additional custom builds can be registered later. Keep IPL confirmation enabled initially.
4. **Optional 5250 terminal** — skip for now, provide a custom launch template,
   or select managed em34xx or TTerm for Linux profiles. For managed TTerm, first create
   a working IBM 3179-2 Telnet profile with a keyboard map in TTerm; browse to
   its SQLite database and read/select a suitable source profile. This step
   reads but does not modify the database. Automatic profile generation occurs
   when a console is launched, not during setup.
5. **Review** — review the paths, existing VM count, terminal choices, and any
   directories to be created. Optional GNOME Wayland/X11 focus dependencies are
   explained here.

Click **Save and open** to create explicitly approved directories and write the
shared settings JSON. Back and Cancel are available; canceling leaves the
configuration, folders, and TTerm database unchanged. On first launch, cancel
exits the manager so the wizard will appear again next time. The wizard never
creates or starts VMs, changes existing disk images, or installs dependencies.

Existing installations (including configurations created with the text launcher)
are not prompted automatically. To run the wizard again, use **Settings → Run
setup wizard…**, or start with `--setup`. Use `--config /path/to/settings.json`
for an independent configuration. Existing session records, registered builds,
archive and boot metadata are retained when reconfiguring. Appearance and
preview preferences remain separate.

### Dialog preferences

Open **Settings → Dialog preferences…** to control routine confirmation and
completion dialogs. All prompts are enabled by default, including for existing
configurations. Uncheck the individual confirmations you no longer need:

| Setting | What is skipped |
| --- | --- |
| Create a new VM | Final confirmation after choosing its configuration |
| Clone a VM | Final confirmation after naming the clone |
| Confirm and acknowledge VM renames | Final confirmation and successful completion popup after name entry; success appears in the status bar. Name entry, offline checks and errors remain. |
| Archive or restore a VM | Inventory visibility confirmation |
| Protect a VM as a template | Confirmation when enabling protection only |
| Remove a build registration | Confirmation of staged registration removal |
| Remove a staged hardware device | Confirmation of removing a device from the draft |
| Create a blank tape image | Final confirmation after choosing its filename |
| Show successful VM shutdown notification | Verified guest power-off and release of the VM lock; when disabled, the result appears in the status bar. Unconfirmed outcomes and errors are always displayed. |
| Show routine completion dialogs | Successful create, clone, console launch, import and blank tape result popups; the status bar shows the result instead |

Click **OK** in Dialog preferences and then **OK** in Settings to save. Canceling
either enclosing dialog discards the corresponding unsaved choices. **Restore
defaults** rechecks all the options. The existing **Confirm before starting an
IPL** checkbox remains separate and retains its existing behavior.

These preferences affect desktop dialogs only, not safety checks or text-mode
prompts. Input forms, import plan review (including actual remapped ports),
pre-IPL warnings and errors, guest shutdown, force stop, permanent VM deletion,
template unprotection, live tape mount/eject, disk detachment and load-source
changes, machine identity/network exposure warnings, host TAP creation,
hardware validation and Apply, unsaved-change protection, console-focus fallback
and operation errors remain visible. Disabling routine results does not suppress
the results of safety-sensitive operations. The last suppressed result is also
available as the status bar tooltip.

### Appearance and layout

Use **View > Appearance** to switch immediately between **System** (follows
the desktop color scheme), **Solstice Dark**, **Solstice Light**, **IBM Classic**,
**IBM 5250 Color**, **IBM 5250 Green** and **IBM 5250 Amber**. The active theme is
checked in the submenu. The summary cards show counts from the
last inventory refresh, independent of the search and filters: Active VMs
(non-archived), Running (observed running state), Templates, and Archived.
These categories can overlap. Refresh after external guest changes.

The toolbar uses labeled vector icons, and the State column pairs a colored
marker with its existing text. Log keywords such as warnings and errors are
highlighted for readability; they do not establish the outcome of an IPL.
The theme, window geometry and splitter layout are stored separately from
the VM configuration in the adjacent `settings.appearance.ini` file (named
after the settings file if using a custom `--config`).

### 2. Find and select a VM

1. In the main inventory, choose **Active** to hide archived VMs, or **All** to see everything.
2. Use the search box to match VM name, machine model, or target OS release. Click column headings to sort.
3. Click a VM row. The right-hand tabs show its configuration and history.
4. Click **Refresh** after starting/stopping a VM outside the manager or changing files externally.

The **Last IPL** column displays the latest launcher-recorded start in local time; click the header to sort oldest or newest first. A dash means no valid recorded start. This is not confirmation of OS/400 IPL completion, and IPLs started directly outside the launcher are not included. The Overview tab also shows this timestamp. Use **Columns** beside Refresh to show or hide each inventory field, or **Show all columns** to reset. The virtual machine name remains visible, and column choices persist across restarts in appearance settings.

The **State** column distinguishes running, stopped, or unknown state. Do not assume a stale session record proves a VM is running. Protected templates have an italicized VM name and a template icon (hover for the protection tooltip), rather than a Template suffix in State. **Templates** and **Archive** are inventory filters, not guest states.

### Live console preview

When a running VM is selected, a read-only green-screen thumbnail appears above
the right-hand tabs. The manager opens a short-lived TN5250 connection at each
refresh (default 10 seconds), receives the full current screen, and disconnects
without sending guest input. Existing terminal clients can stay attached.
Screens are held only in memory, with nondisplay fields blanked. Select
**Enlarge** to view a larger static snapshot. **Focus console** requests activation
of the existing terminal window for that VM, using the configured command/profile
and Linux desktop window metadata. On GNOME Wayland, install and enable the optional
[Window Calls](https://extensions.gnome.org/extension/4724/window-calls/) GNOME Shell
extension and ensure `dbus-send` is available (Ubuntu package `dbus-bin`). The manager
uses its session D-Bus List and Activate methods. This extension gives applications
in the desktop session access to window-management operations; it is not needed for
other manager features. On X11, install optional `wmctrl` (`sudo apt install wmctrl`).
If the GNOME extension is unavailable, the manager can fall back to `wmctrl` for
XWayland windows. Terminals with several sessions in one window are not reliably
identifiable. If there is no unique match, or activation cannot be requested, the
manager offers to open a new console rather than choosing an unrelated window.
The window manager can still decline a focus request. The thumbnail clears when the
selected VM changes or stops, and shows a status message if the emulator or
screen format cannot be decoded. The initial renderer is monochrome, not a
full 5250 color/attribute emulator. Only the selected VM is polled, and no
new polling occurs while a management operation is active.

In **Settings**, disable the preview or change its refresh interval (5–120
seconds). These are desktop preferences, saved in the appearance INI.

### Busy indication

While a management operation runs (including local or SSH import), a prominent
BUSY banner shows the operation name and animated activity indicator. Transfer
progress is shown in both the banner and the existing status bar; controls
remain disabled until the job finishes or fails. The indicator is indeterminate,
not a percentage-complete estimate. No new management operation can start
during the active copy. Local guest shutdown is an exception: after the brief console inspection and confirmation, shutdown monitoring is independent of the general management worker.

### 3. IPL an existing VM

For an ordinary boot of an installed OS/400 system:

1. Select a **stopped**, non-template VM.
2. Click **IPL**.
3. Choose **IPL type A**, **Keyswitch N**, and leave **Tape image** empty unless a tape is needed.
4. Choose **Build**. If the VM has a remembered build, its exact executable is preselected as **Last used for this VM**. Otherwise the current global default (or explicit toolbar selection) is used. A named custom build is remembered for the selected VM without changing the global default. Choose Default to follow the global selection.
5. Review the actual executable and the pre-IPL health results. Resolve any **ERROR** checks. If there are warnings, decide whether to continue.
6. Read the displayed Solstice command and confirm the detached launch. Disable this final prompt in **Settings → Confirm before starting IPL** if desired. Preflight errors and warning dialogs still apply.
7. The manager switches to **Live Logs** so you can follow startup.

The dialog remembers the last IPL choices for that VM, so *check them*, especially after a tape or manual IPL. The available IPL selections are A/B/C/D and keyswitch N/M; their appropriate use depends on the guest and Solstice build. **D-mode IPL requires a suitable tape image.** A saved tape path is not proof that the tape or guest installation is valid.

**Detached means the guest keeps running when you close the manager.** It does not mean that closing the console or GUI shuts down OS/400.

### 4. Open the AS/400 console

1. Select the VM and click **Console**.
2. The manager launches the external terminal command configured under **Settings** against that VM's console port.
3. If it does not open, check **Settings → Console / Terminal**, and verify the VM's **Console** port in the inventory.

The GUI does **not** embed a 5250 terminal. Use a TN5250 client configured for an appropriate IBM terminal type, typically `IBM-3179-2`.

A command template can use these placeholders:

| Placeholder | Substitution |
| --- | --- |
| `{host}` | Address used to reach the selected VM |
| `{port}` | Console TCP port from its chassis |
| `{address}` | Combined host and port |
| `{terminal_type}` | Terminal type, normally `IBM-3179-2` |
| `{vm_name}` | Selected VM directory name |
| `{target_os}` | VM catalog target release (e.g. `V3R2M0`), or `Unknown` |

For clients that accept a window-title argument, include `{target_os}` in the existing title template, for example `--title "{vm_name} - {target_os}"`. Use the actual title option supported by your client. This is catalog metadata, not a detection of the installed guest OS. Existing launch commands remain compatible. TTerm uses the profile name rather than a separate window-title argument.

For example, if your specific terminal accepts host and port arguments, a template might resemble `my-tn5250-client --host {host} --port {port}`. Replace this illustrative command with the syntax **your installed client actually supports**. For an interactive terminal-based client, arrange for it to start in a separate terminal window.

Check **Launch terminal after IPL** in Settings if you want the configured client to open automatically after a launch.

### Use the native Control Panel

Select a local AS/400 VM and open **Control Panel** in its workspace. The
launcher attaches to a running or standby machine with its associated
Solstice build. A stopped VM shows a status message and the tab attaches
when the VM starts.

Click the terminal to type the native panel's keys. Solstice renders its
own SRC display, meters, log, media prompts and panel functions. Tab
completes paths inside native media prompts. **Font size** controls the
monospace text, and resizing the workspace updates the terminal dimensions.

Leaving the tab, selecting another VM, or closing the launcher disconnects
the panel client. The running VM continues independently. Press **q** in
the terminal to quit the panel, then use **Attach** to reopen it. **Detach
Panel** moves the attachment to a host terminal. **Open Graphical Panel**
opens Solstice's native external window on builds that provide it.

**Open Hardware Panel** starts the separate `solstice-as400-panel` client
from the VM's associated emulator build. Solstice 0.6.1 selects the 9401-150
panel for Model 150 and presented 150 hardware; other AS/400 models use
the 9404 B10-style panel. This is distinct from the generic graphical
window and embedded terminal. The launcher permits attachment to a confirmed
running, unprotected AS/400 outside guest shutdown; System/38 is excluded.
Closing the separate panel does not stop the VM. The launcher never searches
the host PATH for another build's panel.

If the panel executable is missing, build it in the same Solstice workspace
as your selected executable using `cargo build --release --locked -p solstice-as400-panel`.
New Linux managed builds attempt the optional package when present upstream;
a failed optional build leaves the emulator and QA runner usable and records
the failure in the build log. Already published builds are not modified.

Embedded attachment uses a POSIX PTY and **pyte**, installed with the
desktop requirements. With no supported external terminal launcher, the
Detach Panel button copies the command for use in a host terminal. For
remote VMs with a running managed service, choose **Control Panel…** in
Remote VMs to open the native panel in an SSH terminal. The separate
**Power → B10 Panel** dialog remains available for the 2507 hardware keys
that the current terminal panel does not expose.
[Solstice terminal controls](https://github.com/solstice-project/solstice/blob/v0.6.1/docs/running.md#the-front-panel)

Set launcher-wide behavior under **Settings → Preferences → Control Panel**.
External graphical launch at IPL is disabled by default. Supported builds
receive the native no-panel flag. Older builds retain their native behavior.
Embedded auto-attach and switching to the tab after launch are enabled by
default. Auto-attach applies when the tab is visible. You can still attach
manually or open the graphical panel from the tab.

**IPL → Resume snapshot** uses the saved state of a stopped machine
prepared through Solstice init --from. It applies the same Control Panel
preferences as IPL and Repeat last IPL. Solstice checks the snapshot and its
disk dependencies when resuming. System/38 snapshots made with Solstice 0.6.0
cannot be resumed on 0.6.1; normal disk IPL is unaffected. Keep the original
build and snapshot files. The health check displays this conditional warning
when it detects saved System/38 state; it does not guess the package version or
modify saved state. CISC and RISC snapshots do not have this specific
incompatibility. B10 own-code resume remains unsupported.

**Hardware → System → Tracing…** sets full trace logging on or off, or removes
the explicit setting to use the build default. Solstice 0.6.1 defaults to
stop-only `trace.log`; operator logs and events still appear. Full tracing
can consume considerable disk space. The change is staged and validated like
other hardware settings.

### 5. Mount or eject a tape without rebooting

Select a cartridge in the tape image library and click **View tape contents…** to scan its IBM labels before mounting it. This works even if the selected VM is stopped. The read-only report lists volume identifiers, explicit release and language labels, licensed program ID evidence, component file names, observed data counts and offsets, flagged records, trailer mismatches and volume continuations. Short product identifiers are associated with a full ID only when the suffix is unique on that image; the association is explicitly labeled. Unknown IDs and components remain unresolved.

The scanner recognizes both older `Q5738TC1.A00` / `QTC1.L2924.A01` labels and structured distribution labels such as `Q5738RG1230M.0102` and `Q5738RG1230240102`. The latter expose the observed three-digit release code, two-character component type, apparent option code, and component sequence. The numeric component type is not automatically expanded into a language feature; option and component interpretations still need independent validation.

The initial scanner reads standard SIMH TAP framing, not AWS or unpadded E11 images. It does not decode save payloads, establish product options, combine volumes, or certify installability. For best results inspect an unmounted or otherwise quiescent image; concurrent modification detected during the scan causes an error. Close the report to return to the same tape selection. The CLI is also available: `python3 solstice_tape_scan.py /path/to/tape.tap --json`.


1. Select a VM and click **Tape**. The top section shows whether its live drive is empty, mounted, stopped or unavailable.
2. To mount a cartridge on an empty running drive, search the tape library by filename or volume, select an image, and click **Mount selected tape**. Confirm the exact image.
3. To remove a cartridge, click **Eject mounted tape** only after OS/400 has finished all tape I/O. Confirm the cartridge shown.
4. **Refresh status** queries the drive again; **Close** makes no changes. Stopped VMs can browse the library and create blank tapes but cannot mount or eject live media.

If the running executable cannot be verified, the status cannot be queried, or the drive is unsupported, the GUI does **not** offer unsafe mount/eject actions. It also prevents a tape image from being simultaneously mounted by another detected running VM.

To make a fresh image, use **Tape → Create blank tape** and supply a new `.tap` filename. A blank image is an uninitialized, zero-byte SIMH cartridge image, **not** a labeled tape: initialize it inside OS/400 (for example with `INZTAP`) when required. Blank creation is also available for stopped VMs.

### 6. Make a safe test copy of a working VM

1. Shut down OS/400 normally and verify that the source VM is **stopped**.
2. Select the VM and click **Clone**.
3. Give the copy a new name (for example, `demo-v2r3-test`) and confirm.
4. The manager copies the VM to a new directory, keeps the original intact, assigns a free console port, and records the clone's parentage.
5. Refresh/select the new VM, then IPL **the clone**, not the preservation baseline.

Cloning needs enough storage (unless your filesystem supports an efficient reflink). A protected template is intended to be cloned rather than booted or edited directly. Cloning is **not** a substitute for independently verified backups.

### 7. Investigate a failed or slow IPL

1. Select the VM and click **Log** (or open **Live Logs**).
2. Choose the appropriate operator, terminal, or native session log, such as `trace.log`.
3. Leave **Live refresh** checked to update the displayed file; use **Follow end** to track new lines.
4. Use **Find next**, **Copy path**, or **Open folder** to locate the evidence for a bug report.

**SRC lookup:** Double-click an underlined System Reference Code in the log (e.g. `A6005001`), or use **SRC lookup…** to enter an eight-hex-digit code manually. Spaced panel codes such as `A600 5001` work too. The dialog shows a general attention/failure/progress class and any matching exact or wildcard reference entries; codes without a known entry are explicitly marked unknown. The bundled standalone `src_catalog.json` covers historical hardware, LIC, installation and IPL reference codes with source metadata. It is deliberately incomplete. The lookup pre-fills the selected VM's catalog target OS release, configured model, inferred machine type and platform. These are editable lookup context only, not guest or chassis changes. The report ranks matching release/hardware references first, shows unscoped descriptions and other documented versions, and always identifies source and scope. A single reference is displayed even when applicability is unknown or different. A broad category is supplemental to a more specific non-conflicting description. Older logs may have been produced by different hardware or OS versions: override the context as needed. The lookup does not diagnose a VM or execute service functions.

For wider offline coverage, click **Choose local SRC almanac PDF…** and select your own copy of the layout-compatible SRC almanac. On Ubuntu, PDF extraction requires `pdftotext` (`sudo apt install poppler-utils`). The launcher builds an in-memory index and remembers only the local filename in its host preferences. The PDF and its extracted contents are not distributed, uploaded, or saved in VM configuration. The first lookup after restarting the launcher reindexes the selected reference. Matching rows identify the PDF page and display the almanac's binary evidence columns; binary observation ranges are not automatically treated as documented applicability. Verify the original page and applicable release before following any service procedure. This is a layout-specific text extractor, not a general OCR or PDF search engine. **Open reference PDF** opens the original document for inspection.

5. Check **Sessions** for recorded launches and exit information.

The GUI displays a bounded **last 256 KiB** of a log. Searching finds text only in that displayed tail. Open the underlying log file in an editor or command-line tool for older content. The manager warns about a nonzero exit or an emulator it observed exiting in under ten seconds; a fast exit is not automatically a guest failure.

### 8. Shut down safely

Use the normal OS/400 shutdown procedure from the 5250 session. Allow disk and tape operations to complete and verify that Solstice has exited before cloning, changing hardware, or working with its disk files.

On macOS, [Force Stop stays disabled](MAC_stop.md) even for a verified running VM. Use orderly guest shutdown.

**Force Stop** is an emergency-only action for hung VMs on Linux with pidfd support. Select the running VM, click Force Stop, and confirm the named VM, PID and executable. It immediately sends SIGKILL to the uniquely verified Solstice process holding that VM's lock, then checks process exit and lock release. It is equivalent to an abrupt power failure: unsaved work or disk data may be lost or corrupted. Use normal OS/400 shutdown whenever possible. If identity or lock ownership cannot be verified, the action refuses to send a signal. Closing the GUI, closing a terminal window, or archiving a VM does **not** shut down the guest.

---

## QA Packs — install V5R2 on a model 810

The **QA Packs** toolbar action works with or without a VM selected. The
workspace has a searchable, sortable **Library**, **Run setup**, **Live run**,
and **Run history**. Runs are supported on Linux.

1. Register the Solstice build you want in **Builds**. Build `solstice-qa`
   alongside it if needed. From the upstream project's `crates` directory,
   use `cargo build --release -p solstice -p solstice-qa`. In **QA Packs →
   Run setup**, choose that build. If the QA binary is elsewhere, browse to
   it in **QA runner override**. Check the executable status. The reviewed
   upstream QA binary exposes its options through help and has no version
   string of its own.
2. In **Library**, search for `v5r2-install-810-hardware.pack` and select the
   entry from the intended checkout. The overview shows a model 810,
   processor feature 2466, hardware model 150, 512 MB, the hardware firmware
   environment, and three phases. **Source** has line numbers and Find.
   **Validate** runs `solstice-qa check`; a diagnostic with a line number
   can jump to the source. Use **Save As** for an editable copy. **Pack
   folders** adds custom search directories and **Import pack** registers an
   existing custom file for editing.
3. In **Run setup**, set **Media root** to `~/src/solstice/media/v5r2/` as a
   starting location for the media browser. The exact declared paths contain
   a `V5R2-2924/` prefix and can differ from your local filenames. Select
   each row and use **Map selected** to browse to the corresponding disc.

   | Media name | Upstream filename | Choose your local copy of |
   | --- | --- | --- |
   | `lic` | `I_BASE_01.iso.bz2` | Licensed Internal Code |
   | `os1` | `B2924_01.iso.bz2` | First OS/400 installation disc |
   | `os2` | `B2924_02.iso.bz2` | Second OS/400 installation disc |

   Check that each row shows **Available**. For an HTTP(S) source, the
   launcher checks the URL form and the native runner verifies the download
   before creating the machine in this workflow. Choose the correct volumes
   explicitly. The launcher remembers exact mappings for this pack and source
   declaration across sessions.
4. Choose a **Results directory** with room for the installation. Leave phase
   numbers empty to run all three phases and leave **Preserve the resulting
   VM and kept disks** checked. The pack asks for listeners on ports 9511 and
   9512. If those ports are busy, enable **Use the runner's private network**
   with `bwrap` installed and supported on your host. Review or copy the exact
   command, then select **Validate and start** and confirm. The native runner
   receives a private execution pack. Optical images are read from their
   selected files and potential writable local media are staged privately.
5. Watch **Live run** for phase and step reports, SRC and media events,
   elapsed time, and the runner's output. The runner may spend time
   decompressing media or waiting for a silent guest. Closing the QA Packs
   window hides it. Reopen it to continue watching. The manager blocks a
   normal close while the managed run is active. If the manager exits
   unexpectedly, reopen QA Packs with the same configuration to reconnect.
   **Cancel run** requests the native Ctrl-C behavior and waits for reports.
6. Open **Run history** and select the individual result below the job
   entry. Inspect the per-phase outcomes and use the artifact menu to open
   the HTML report, JSON, JUnit, console transcript, operator log, event log,
   or trace. **Preview** shows the tail of a large text artifact. **Compare**
   opens a side-by-side view of two results. Use **Add results folder** to
   inspect older QA runs made outside the manager.
7. If `CPA2055` arrives before the expected `>> 2` screen, inspect the failed
   phase and console transcript. The runner stops the emulator and retains
   the machine with `--keep`. Select **Import retained VM**, choose
   `machine` if prompted, enter a destination VM name, and review the
   remapped ports. The manager copies the stopped machine and records the
   intended release and QA outcome in provenance. A failure remains a
   failed run. After import, review the hardware and media, choose the
   compatible build, and use **IPL** and **Console** to perform the needed
   manual A-mode recovery and finish installation. The same import flow
   works for a passed run.

For other packs, enter a comma-separated list of phase numbers to run a
subset. A phase marked `boot continue` needs the preceding phase in the same
run. For a phase that starts from a previously kept state, choose the prior
run's `kept/` directory or an equivalent directory containing that named
stopped machine. The repeat count starts sequential iterations under the
same job, with individual reports and retention.

The runner under review owns the console while active and stops the emulator
on failure. The current recovery point is a stopped retained machine. See the
[QA integration notes](QA_PACKS.md) for media, cancellation, and handoff details.

## Import an existing VM directory

Choose **Import VM** in the toolbar and browse to the stopped Solstice VM directory
(the directory containing `chassis.toml`). The dialog suggests a destination name
and available console port, shows the source model and target OS release, and
lets you change the name and console port. Review the complete proposed listener
mapping before confirming. The launcher copies into a hidden staging directory
under the configured VM root and publishes only the completed copy. Existing
destinations are refused. The original is never moved or deliberately modified.
Keep the source offline throughout the copy, including on other hosts.

The copy retains its private disk images, hardware declaration, historical
logs, target OS and notes, with a new lineage ID and import provenance. Template
protection is preserved; host launcher settings and live process locks are not
imported. External or linked configured disks, QCOW2 backing/external-data
files, external printer output paths, escaping/absolute symbolic links and
special files are refused. For a local directory import, the sole exception is
a top-level `cache` symbolic link (as used by the QA runner): it is copied as a
link without following it, then replaced with an empty private directory in the
staging copy. The original link and shared media cache are untouched; configured
disk links are still refused. This is a directory import, not an archive extractor
or arbitrary host-dependency migration. Known station and control TCP ports are
checked and remapped where needed; review other host-specific media, LAN/TAP,
and experimental listener settings before IPL. No emulator is launched. Large
copies use reflink/sparse-aware GNU cp when available. An unsuccessful copy
reports its hidden staging location for inspection rather than publishing it.

### Import from another computer over SSH

Choose **Import VM → Remote SSH**. Enter an SSH alias or `user@hostname`, port
(default 22), and the remote VM root (default `~/solstice-vms`). **List remote
VMs** lists direct VM children and their lock state. Archived VMs are hidden
by default; check **Include archived VMs** to show them with an Archived label.
Archive state is read without changing the source account’s standard launcher
settings (`~/.config/solstice-launcher/settings.json`, honoring XDG_CONFIG_HOME).
If those settings are missing or unreadable, the list remains usable with an
explicit archive-status warning. Custom `--config` paths are not discovered.
Select a stopped VM and
inspect it before choosing its local name and console port. The last connection
details are remembered in local appearance preferences. No passwords are stored.

On the destination, install `openssh-client` and `rsync`; on the source, use
Linux with an SSH server, Python 3 and rsync. The launcher is not required on
the source. Establish the host's identity and key/agent authentication in a
terminal first (e.g. `ssh user@hostname`); the GUI uses noninteractive SSH
with strict host-key checking. It does not accept unknown host keys or prompt
for passwords. Custom SSH aliases, identities and ProxyJump in ~/.ssh/config
are honored; the dialog's explicit port overrides the alias's port.

The importer checks the source's exclusive machine lock, fingerprints its
directory, and runs a read-only rsync sender while holding the existing lock.
If no lock file exists, it will not create one on the source: keep the source
offline throughout. The source is checked again before publication. Rsync
preserves sparse files, checks transferred data, and reports progress in the
status bar. An interrupted transfer retains partial data in a private hidden
directory. Retry the same unchanged source and destination to resume; a
changed source gets a new staging directory. The receiver synchronizes only
that staging copy, never deletes source files. The resulting VM goes through
the local portability and port checks, with a new lineage ID and remote host
provenance. The destination remains unpublished on transfer/validation failure.
Review any retained staging directories before removing them manually.
No emulator is launched; do not IPL the source during import. This feature
currently targets Linux-to-Linux transfers and is not a live snapshot service.

## Guest shutdown (experimental)

The **Shutdown** toolbar action is deliberately different from Force Stop.
Sign on to the VM with a profile authorized to run PWRDWNSYS, return to the
English AS/400 Main Menu (or recognized Command Entry panel), clear the
command line and put the cursor at its beginning. Leave your terminal
client connected and signed on, then select the running VM and choose Shutdown.
The launcher uses a temporary TN5250 client on the declared console and
shows the current screen and recognized field. You can cancel without
sending input. Confirm to submit

```text
PWRDWNSYS OPTION(*IMMED) RESTART(*NO)
```

The launcher checks the control protocol, selected session, terminal type,
current repaint and blank command field again before submission. Other
console clients may remain attached. *IMMED ends jobs immediately rather
than allowing a controlled end delay, but requests OS/400-managed power-down. It does not sign on, store credentials, use
guest TCP/IP, send signals or invoke panel power off. No automatic retry.
If a guest error or a confirmation prompt appears, inspect it manually.
After confirmation, the inventory shows **Shutting down** for that VM and the
status bar shows the number of active shutdowns (hover for VM-specific progress).
Other VMs remain available for ordinary management operations, including starting
another shutdown. The general management worker still serializes its own jobs.
The shutting-down VM retains read-only views, logs, host monitoring and notes.
IPL, hardware, media, clone, rename, delete and other conflicting actions remain
blocked until its shutdown result is known. Console access and the existing
emergency Force Stop action become available after command submission, subject to
their ordinary checks. VM/media root changes and closing the manager are blocked
while shutdown monitoring is active. Completion notices name the VM and are
modeless; the successful-shutdown preference still suppresses successful popups
only. Warnings, timeouts and errors remain visible. No completion changes the
selected VM or automatically switches to its log tab.

Guest power-off and release of the VM lock are checked; a stopped process
without supporting log evidence is reported as unverified. A plugin-mode
machine that returns to standby may keep the lock; this initial feature
targets normal `solstice boot` runs. Only a subset of English 5250 screen
formats is recognized and unsupported screens are refused. The shared
console protocol has no atomic keyboard reservation; avoid typing in another
client during submission. Unsent local edits cannot be detected by the launcher.

For read-only diagnostic testing (including while TTerm is connected):

```bash
python3 solstice_guest.py ~/solstice-vms/your-vm
```

This prints the decoded screen with hidden fields blanked and reports command
field recognition. It never transmits a guest input record. Do not share
screen output containing private guest data. The feature requires a recent
Solstice build with a full repaint on attach and control protocol v1.
Validate on a disposable VM first; real-release compatibility is not yet
established.

## Understanding the main window

### VM inventory and filters

The top row contains **Search**, a filter (**Active**, **All**, **Running**, **Templates**, **Archive**), a **Selected build** selector, **Columns**, and **Refresh**. A selected build applies to management actions that use the selected executable; the IPL dialog prefers the VM's own remembered executable and also allows selecting a new global default.

The sortable VM table includes **Virtual machine**, **State**, **Target OS**, **Model**, **RAM MB**, **Console**, and **Date / source**. Target OS is **operator-maintained metadata**, not a detection of installed OS/400. Dates/source strings may come from provenance records; do not treat them as a verified creation date without evidence.

### Details tabs

| Tab | Information |
| --- | --- |
| **Overview** | VM directory, running state, template status, intended OS release, provenance date and machine data |
| **Hardware** | Read-only display of the actual `chassis.toml` text |
| **Storage** | Configured disk-unit declarations and image references |
| **Lineage** | Recorded VM provenance, parents, and family tree (including archived VMs) |
| **Notes** | Preservation and experiment notes |
| **Sessions** | Recorded launcher sessions, commands/process metadata and exits when observed |
| **Media** | Tape declaration; the **Tape** action provides live drive status |
| **Live Logs** | Current and historical operator/terminal/native logs, search and file controls |

The tabs are primarily inspectors. Use toolbar actions to change configuration or notes.

## Toolbar reference

| Action | What it does / key restrictions |
| --- | --- |
| **New** | Create a new **blank** AS/400 VM with model-aware hardware options; does not IPL or import an existing OS disk |
| **IPL** | Run the selected stopped, unprotected VM using selected IPL type, keyswitch, tape and build |
| **Force Stop** | Linux emergency-only forced termination of a verified running VM; explicit confirmation required |
| **Console** | Launch the configured external TN5250 client for the selected VM |
| **Hardware** | Open the offline, staged hardware-configuration editor |
| **Clone** | Copy an offline VM into a new private VM directory with a new console port |
| **Template** | Set/remove the launcher-level protection marker for a reusable baseline |
| **Archive / Restore** | Hide/reveal a VM in the active inventory; no data files move or disappear |
| **Tape** | Inspect live tape drive, mount/eject a cartridge when safe, or create a blank image |
| **Target OS** | Edit intended OS/400 release metadata only |
| **Notes** | Edit the VM's preservation/experiment notes |
| **Log** | Switch to the selected VM's Live Logs tab |
| **Health** | Read-only pre-IPL checks of executable, state, chassis, port, disks and host TAP |
| **Host Network** | Inspect Linux host interfaces and optionally create a TAP, with authorization |
| **Builds** | Register, discover, select default, update or remove Solstice executable registrations |
| **QA Packs** | Discover, edit, validate and execute native QA packs, view results and import retained machines |
| **Settings** | Configure VM/media roots, default executable and terminal launch behavior |

### New: create a blank VM

Choose **New** to open **Create native AS/400**. A working Solstice executable is required to initialize and validate new VM files. If the selected build is unavailable, the manager first offers to choose an existing build or cancel. On Linux, when the Default build is selected, you can also choose **Build Solstice and continue** to download and compile upstream Solstice (Git, Rust/Cargo, network access and upstream build prerequisites are required). If a managed build is already running, choose **Continue when ready** instead. The manager shows the build log and opens the creation wizard after a successful build, provided no other operation or modal dialog is active. If the build fails, review its log and try again. No VM is created until a working executable is available and you finish the creation wizard.

Important fields include:

- **Target OS/400**: a recommended configuration profile, or **Manual**. This is an intention, not proof that OS/400 is installed.
- **System model**, **Memory (MB)**, **Console type**, **Console port** and **VM name**.
- **Default disk model**, **Number of disks** (up to 16) and optionally **mixed disk types** as comma-separated model names. These create *new sparse raw disks*, not copies of existing images.
- **Tape device** and optional **Installation tape** (the path is retained for later IPL; creating the VM does not boot it).
- **Initialize F02 factory load source from tape** (offered for F02), **Include 3812-1 printer**, and **Include Ethernet adapter** with a **Host TAP interface**.

Review the generated chassis declaration and confirm creation. The new VM is a hardware configuration with blank disks: it does not contain a ready-to-run OS/400 installation. A release recommendation does not guarantee actual compatibility.

**Existing-disk import is not in the current GUI New dialog.** For B10/ZuluSCSI image import, the template-based import wizard, or complex historical lineage registration, use the **text launcher** and its README instructions. Do not select New expecting it to restore an existing image.

### B10 creation and operation

Select a B10 own-code release profile for V1R1, V2R1 or V2R3, or choose
**B10 MFIOP** and **B10 workstation layout** independently in manual
hardware selection. New B10 profiles
start with two 6100-015 disks. Enter positions such as 1,2,3,5 for a mixed
layout, or set the count to one for a single drive. The **Disk units**
page shows the resource numbers and provides private image creation and
attachment. Expanded IMPI memory fields accept typed values and presets.

**Console** lists displays by device, address, TCP port and protocol when
a machine has more than one. A hybrid B10 can keep TN5250 at 0.0 and open
plain Telnet to a separate 6140 display. Automatic launch uses the primary.
On Linux,
install **telnet** and **xterm** for desktop launch. The thumbnail and
guided shutdown command support conventional TN5250 consoles. For
own-code, issue PWRDWNSYS in the plain Telnet console or use
**Power → B10 Panel → Delayed Off**. The B10 panel also provides native
keylock, IPL-type, select and enter controls. The Printers tab shows
active cable-printer paper and completed numbered jobs.

Use **Hardware → System → B10 MFIOP** for stopped-machine configuration,
optional firmware and experimental 6152 SDLC. Use **Hardware →
Workstations → Controller layout** to select conventional, native primary or
hybrid topology separately. The **Clock** dialog is
beside it. For media sequences and remaining limitations, see the
[AS/400 hardware guide](AS400_HARDWARE.md).

### Native workstations and Text Assist

On a B10 (6140) or A02/F02 (2661), choose **Hardware → Workstations →
Controller layout**. A native primary uses card 2 and console 2.0.0 in
place of the conventional devices. A hybrid keeps the TN5250 console at
0.0 and adds a native display at card 3–15, or 4–15 with Ethernet.
Use **Advanced TOML** for custom layouts, including configurations with
conventional stations or printers that would be removed by a layout change.

Native displays default to plain Telnet. For a firmware-driven external
display, edit or add a native workstation, select **TWX1**, and set a
dedicated TCP port. Wait until the VM has finished its IPL, then choose **Console**,
select the TWX1 workstation, and choose an em34xx terminal model. Configure the
em34xx executable in Settings, and use a TWX1-capable build with your terminal ROMs.
The launcher creates a separate format-4 TWX1 profile and will not overwrite a
conflicting profile. Set the station address through the terminal's firmware.
TWX1 accepts one client at a time; it is never auto-launched during IPL or probed.
Remote and text-mode TWX1 connections remain manual; for a remote loopback listener,
use an SSH tunnel to its port. See the [upstream TWX1 documentation](https://github.com/cyberdotgent/em34xx/blob/main/docs/twinax-link.md).
Live guest verification remains pending.

Conventional TN5250 stations offer an optional **Text Assist** checkbox,
off by default. Enable it only for a client that implements the 5250 Text
Assist data stream and Read Text Screen. An incompatible client can end an
OfficeVision/400 editing session. These options follow the
[Solstice 0.6.1 workstation schema](https://github.com/solstice-project/solstice/blob/v0.6.1/docs/configuration.md#the-twinax-stations).

### RISC installation and optical media

RISC creation presets are based on the documented Solstice installation and QA workflows, not on an exhaustive IBM compatibility matrix. Select the release in **New**:

| Release | Model | Memory | Environment | Measured result in Solstice |
| --- | --- | --- | --- | --- |
| V3R6 | 400 | 128 MB | hardware | OS/400 installation and Sign On |
| V4R1 | 150 | 128 MB | hardware | Advanced/36 LIC and SSP; OS/400 not measured |
| V4R3 | 150 | 128 MB | hardware | OS/400 Main Menu |
| V4R4 / V4R5 | 150 | 128 MB | hardware | OS/400 installation and IPL |
| V5R1 | 150 | 256 MB | simulator | OS/400 installation and IPL |
| V5R2 | 150 | 512 MB | simulator | LIC installs; OS/400 installation stops at disk configuration |

The model 400 preset declares feature 2130, the 9162-001 IOP and 2661-001
workstation controller, presenting the model 400 identity over the 150
hardware environment. Manual hardware selection also offers the 810 and
820 **presented VPD identities** (features 2466 and 2395); these are not
full emulations of those machines. The selected Solstice executable must
support the declaration. Do not assume that an arbitrary older build
supports these configurations.

For RISC installation, select the LIC installation ISO in the wizard
(optional). The launcher remembers it for a manual D IPL without booting
the new VM. **IPL** offers both tape and optical media independently for
RISC machines; choose the correct installation disc and IPL mode. Follow
the guest installation procedure; the launcher does not automate it.

While a VM with an optical drive is running, **Optical** in the toolbar
shows its drive status, allows loading/changing a local ISO (including
`.iso.gz` and `.iso.bz2`), or ejecting it. Confirm guest I/O has finished
before changing discs. The manager uses Solstice's native live media
interface, refuses unverified running executables and checks the status
again before making a change. CISC tape workflows remain unchanged.
These launcher features require integration testing with the actual
Solstice builds and installation media.

The text launcher also offers the RISC presets and optical IPL image
selection. Live optical swapping from the text interface can be done
with the native `solstice media VM load PATH`, `eject` and `status` commands.

### Hardware: make deliberate offline changes

Select a stopped, unprotected VM, choose the appropriate executable with **Selected build**, then click **Hardware**. The Hardware tab has a device-category sidebar; select a category to view its staged configuration:

- **System**: inspect system identity, memory, IOP and listener settings. Select a setting and edit it.
- **Disk units**: inspect unit number, disk type, image path and load source. **Disk operations** creates blank disks, attaches private images, detaches without deleting or selects the load source. The private image must pass the existing geometry checks. The configured-unit list displays nominal sector-data capacity and raw image size for each known disk type. The Disk operations dialog also displays capacity and sector count, updating as the type or existing unit changes. Unknown disk types remain marked unknown; these are catalog capacities, not measured guest free space or allocated host bytes. Native RISC models 150, 400, 810 and 820 use the RISC catalog even without a legacy image marker. Adding a 6718 or 6719 disk with a known smaller RISC controller stages the 6717 controller type as well; review the configuration diff before applying. Unknown machine catalogs block creation and attachment with an explanation.
- **Tape drive**: add, configure or remove the tape drive. This does not mount/eject a cartridge. Existing additional fields are preserved; removing the drive retains controller configuration.
- **Workstations** and **Printers**: add, edit and remove conventional twinax devices through address, device and TCP port/output forms. Other configuration layouts remain available in Advanced. The guided editor protects the console address and checks address collisions. **Edit printer…** lets you change the twinax address of an existing printer in place. Its existing output path and print files are retained unless you explicitly change the path; the address change is staged until Apply. The same printer-address edit is available for remote VMs and via Printers → M in the text launcher.
- **LAN adapter**: click **Configure LAN…** even when no adapter exists. On Linux, choose an adapter type and an existing host TAP (or enter a custom name). The blank TAP value means disconnected. The form previews the type and TAP fields, shows link status when detected, and retains other existing LAN settings. CISC choices include 2617-001 and 2625-001; RISC defaults to 2723-001 and also offers 2617-001 (stand-in only) in the hardware firmware environment. The creation wizard updates its choices when the environment changes. The simulator environment does not support the RISC 2617. These are launcher suggestions rather than a dynamic inventory of the selected emulator build. Native validation determines whether the actual declaration is accepted. **Create TAP…** next to the editable dropdown opens the shared host provisioning dialog, then refreshes and selects the new interface. Host creation is immediate; VM changes still require Apply. **Remove LAN adapter** removes the declaration only.

The **Advanced** tab retains the raw TOML fields and add/edit/remove device actions, including the service processor trace preset. **Change preview** shows the unified staged configuration diff. All forms stage changes only; nothing is written until Apply.

- **Validate**: ask the selected Solstice build to validate the prospective declaration without changing the VM.
- **Apply**: review changes, revalidate, create a dated `chassis.toml` backup, and atomically save the configuration.
- **Cancel**: discard staged edits without applying them.

The preview also lists planned blank disk allocations. No existing disk is silently resized, formatted, overwritten or deleted. Changing model/feature, addresses, IOP or drive types can make an installed LIC unable to IPL, even if declaration validation succeeds. Avoid modifying a VM through another process while its editor is open.

#### Diagnostics and Ethernet controls

On a stopped VM, open **Hardware → System → Tracing…** to set the trace
log, log verbosity, operator timestamps, bus commands, and LAN frame detail.
IMPI AS/400 models also offer twinax poll detail, service processor tracing
and the number of recent instructions retained in the stop dump. Each option
can use the selected build's default. **Retain machine state at stop** requests
`stop.state` from Solstice where supported. Trace dumps and stop state can
contain passwords and other guest data, and can grow substantially. Keep them
private and enable them only for a diagnostic session. Solstice 0.6.1 has no
documented session-log age or count retention setting. Clean up old sessions
manually after checking their contents and whether they are still needed.

In **Hardware → LAN adapter → Configure LAN…**, leave **Adapter MAC address**
blank to use the build's automatic address, or give an individual Ethernet
address such as `02:00:35:27:23:01`. Keep addresses unique on shared networks.
Linux continues using the named TAP and its existing bridge. On macOS select:

| Host wire | Required fields |
| --- | --- |
| Shared | Private host IPv4 address with prefix, DHCP pool end, and a static guest IPv4 address above the pool |
| Host-only | Network UUID, private host IPv4 address with prefix, and static guest IPv4 address |
| Bridged | Physical interface and a static guest IPv4 address with prefix |
| None | No host wire |

Set the matching address inside OS/400. Solstice's vmnet access requires
administrator privileges or Apple's approved entitlement. If access is denied,
Solstice can report an unwired adapter. Editing the declaration does not change
host network settings. Remote hardware editing retains its existing adapter
type-only policy for LAN configuration, including review of any MAC or wire
change outside the editor.

Use **VM → LAN cable…** on a compatible running local VM to connect or disconnect
the guest's Ethernet cable. This changes the guest link through
`solstice lan DIR up` or `solstice lan DIR down`. A reconnect restores the
underlying wire's link state, which may itself be down. The action requires the
running build to advertise the command and the VM to have a wire. On macOS,
the manager can reattach after restart when the kernel executable path and
absolute boot arguments match a recorded or uniquely registered VM process.
See the [vmnet checklist](MAC_network.md). Remote live cable control remains a host-side operation. See the
tagged [configuration reference](https://github.com/solstice-project/solstice/blob/v0.6.1/docs/configuration.md#the-schema)
and [running guide](https://github.com/solstice-project/solstice/blob/v0.6.1/docs/running.md#solstice-panel-media-lan-debug-dis).

### Health and host networking

**Health** runs non-destructive launch checks. The same checks run during **IPL** using the actual selected executable and tape. Errors block the IPL; warnings require review. These checks are **not** an OS/400 IPL test, tape-integrity test or full disk-integrity test.

If a VM requires a missing Linux TAP, the health dialog may offer **Create required TAP**. **Host Network** lets you create a TAP (default suggestion `as400tap0`) and optionally attach it to an **existing** bridge, such as `br-as400`. The dialog previews the exact operations and batches them under one `pkexec`/Polkit authorization. Persistent (default) creates a NetworkManager TAP profile with autoconnect enabled; Temporary uses `ip` and lasts until reboot or removal.

The tool creates/raises a TAP owned by the current user. It does not create bridges, alter physical NICs, change existing bridge/IP/route configuration, or edit the VM chassis. Persistent mode requires a running NetworkManager, and a selected bridge must already be active and managed by NetworkManager. If the bridge is unavailable at startup, TAP activation can be delayed. Selecting **No bridge (isolated)** is not sufficient for normal external Ethernet/SNA connectivity. Existing interfaces and persistent profiles are refused rather than replaced. Partial changes remain visible for inspection. Host provisioning is Linux-only. Use NetworkManager tools to activate or remove existing profiles; removal is not yet offered in the launcher.

For a worked two-VM SNA setup, see [the V2R3/V3R1 lab notes](sna-over-ethernet-v2r3-v3r1-2026-11-14.md).

### Builds: choose the emulator version

**Builds** opens a registered-build inventory showing the name, executable availability, global-default marker, number of remembered VM paths referring to that executable, and executable path. Select a row to see its local file modification timestamp (not a Git revision).

- **Add build…** and **Edit selected…** open a name and executable form. Double-click a row to edit it. Names must be unique and the executable must exist and be executable.
- **Set as default** uses the selected executable; **Browse for default…** also supports a path not registered by name.
- **Remove registration** removes only the alias, never the binary, global-default path, or remembered VM paths.
- **Discover builds…** searches compiled release/debug executables in checkouts under `~/src`, omits already-registered paths, and permits multiple selection. Conflicting suggested names receive unique numeric suffixes.
- **Apply** saves the staged registry and default; **Cancel** discards changes. Concurrent changes to the registry or global default require reopening the dialog.

You can then choose a registered build with **Selected build** or in an **IPL** dialog. Availability checks inspect files; they do not execute the binary or verify that it supports a particular guest or hardware declaration.

**Default** follows the current global selection (the latest successfully built upstream revision when managed updates are enabled). An explicitly chosen custom build is remembered for that VM without changing the global default. The session records the actual executable used; this does not verify guest IPL success. Cancelled or rejected launches and failures to spawn do not change either build preference. Existing VMs without a saved preference inherit the global default unless a toolbar override is explicitly selected. The Overview tab displays the remembered IPL executable and whether it is unavailable. Removing or changing a named registration does not alter an existing VM's saved path; if that file is unavailable, explicitly choose another build rather than silently falling back. Preferences are stored by resolved VM directory in launcher settings; they do not modify chassis or disk images, and do not pin the binary contents against recompilation. The text launcher retains its temporary override behavior. Check build compatibility before applying hardware changes or trying live tape commands.

Use **Check for updates**, **Rollback** and **View Live Build Log** to manage upstream builds. Updates build and validate the emulator and QA runner together; a failed update leaves the previous executable available. Registered custom binaries, developer checkouts and running guests are not modified.

### Templates and archives

**Template** toggles protection for reusable baselines. The marker is a `.solstice-template` file; it prevents direct boot and normal editor use through the manager, but it does **not** make files immutable to other software. Clone templates to experiment.

**Archive / Restore** changes which VMs appear in the normal Active list. An archive remains on disk in the same place, still appears in **All** and **Archive**, and can be restored. It neither compresses files nor frees storage or acts as a backup. Membership lives in launcher settings, so preserve those settings when migrating hosts.

**Delete VM** permanently removes a stopped, unprotected VM, including its
private disk images, chassis, logs, notes and other files inside its directory.
Select the VM (active or archived), click **Delete VM**, review the exact
directory and confirm with **Yes**. **No** is the safe default. The launcher rechecks directory identity, template protection
and the emulator's exclusive machine lock before deleting. It does not
follow symbolic links or traverse mounted filesystems inside the VM.
Do not delete a VM whose files are referenced by another machine. The
configured shared media directory and settings file must not be inside the
VM directory. Successful deletion clears only that VM's archived status,
remembered boot/build preferences and recorded session history. A partial
filesystem failure reports the hidden `.deleting-*` staging directory for
manual inspection; it does not claim success. Currently available on Linux
only, where the lock and mount checks can be performed. Use Archive instead
when you want to retain the machine for later use.


### Provenance, target release, and notes

**Target OS** changes the label visible in the inventory and metadata. It does **not** inspect the guest or change any installed software. Double-clicking the **Target OS** table cell opens the same editor.

**Notes** stores experiment/preservation notes in the VM's portable `vm-lineage.json` file. The notes editor and viewer use a fixed-width font without line wrapping, preserving the alignment of pasted text columns. **Lineage** shows recorded ancestry; new GUI clones have a parent link. The GUI can *view* existing historical records, but **historical parent assignment, template-based image import, and some lineage repair workflows still use the text launcher**.

### Settings and terminal integration

Application settings are organized into **General**, **Emulator**, **Console / Terminal**, **Monitoring**, and **Preferences**. Choose one of No external terminal, Custom terminal command, TTerm for Linux, em34xx, 5250ng, or tn5250. Only the selected terminal's fields and auto-launch option are displayed. The same editor appears in the setup wizard. Switching modes retains each client's settings; Cancel discards changes. TTerm source profiles can be read and selected directly in the GUI without editing its database.

**Settings** edits the VM root, media root, default Solstice binary, terminal name, command template, whether to launch a terminal after IPL, and whether to show the final IPL confirmation (enabled by default). The roots must exist; a manually selected executable must be valid. Managed upstream mode may begin without an existing executable. The manager uses the same settings as the text launcher, typically `~/.config/solstice-launcher/settings.json` on Linux.

For **TTerm for Linux**, open desktop **Settings → Console / Terminal**, select **TTerm for Linux — managed profiles**, choose the database, click **Read available profiles** and select a working source profile. Use a launch command such as `ttermlinux -p "Solstice {target_os} - {port}"` or `ttermlinux -p "{vm_name} - {target_os} - {port}"`. A matching profile is created on demand and reused. The same rendered name is passed to TTerm. `{port}` is required; supported name placeholders are `{port}`, `{vm_name}`, and `{target_os}`. Optional display flags (`-m`, `-f`, `-M`) may follow the profile argument. Existing profiles are preserved, including when the target release or naming template changes. If switching to another terminal client, select the desired terminal mode before saving.

### 5250ng and tn5250

Install either optional client on the computer running VM Manager. Ubuntu is the primary platform. Interactive operation on native macOS and Windows is experimental.

- **5250ng** — Install the appropriate Ubuntu/Linux build from the [5250ng releases](https://github.com/5250ng/5250ng/releases). The manager uses the v1.3.0 session JSON format. Select the actual executable or executable AppImage if it is outside PATH. Generated sessions are stored separately under the manager's configuration directory in `5250ng-sessions/`. They carry the station model, endpoint and geometry, with no credentials or MCP session access. The launcher does not enable the MCP server. If you previously enabled the client's own MCP auto-start preference, disable it in 5250ng if you want the service off.
- **tn5250** — Install the curses client using [tn5250 upstream's installation instructions](https://tn5250.github.io/). On an Ubuntu desktop, install xterm with `sudo apt install xterm` and run under X11 or XWayland. You can supply an alternative wrapper executable. It must take `-e PROGRAM ARG ...` as separate arguments and create a real terminal for the child. For instance, a wrapper script for GNOME Terminal can validate and remove the initial `-e`, then run `exec gnome-terminal -- "$@"`. The default launches the curses binary with `env.TERM=IBM-MODEL host=telnet:HOST:PORT`. Older tn5250 builds may require IPv4 or DNS if they lack bracketed IPv6 support. The separate xt5250 X11 front end is outside the managed curses mode. Configure it as a Custom command if your installed build provides it.

Open **Settings → Console / Terminal**, choose the client, and leave **Client executable** blank for PATH lookup or browse to its executable. Enter paths containing spaces directly, without quotes. Enable **Launch terminal after IPL** if desired, then save. The setup wizard and text launcher share these settings.

The manager requests the exact station 0.0 model. It accepts IBM-3179-2, IBM-3477-FC, IBM-3477-FG and IBM-5251-11 from the clients' supported model lists, and reports other models as unsupported. For early CISC OS/400 such as V1R1, use 3179-2. Live Solstice interoperability is pending for both clients, including the less common 3477-FG and 5251-11.

#### Ubuntu live verification

1. Run `command -v 5250ng tn5250 xterm` to check PATH, or note the absolute executable paths. In a graphical Ubuntu session, run `python3 solstice_gui.py` from the checkout or open the installed manager.
2. Select each client in turn, save, and reopen Settings to verify the executable, terminal wrapper where applicable, and auto-launch selection. Switch back to your existing Custom, TTerm and em34xx profiles and verify that their settings persist and each still opens a console.
3. IPL an early CISC test VM configured with station 0.0 device `3179-2`. Check automatic console launch, then close the client, confirm the VM stays running, and use **Open Console** to reconnect. Verify the IPL or sign-on screen, Enter, F3 or another appropriate function key, and Tab/Shift+Tab in fields.
4. Repeat with a compatible VM configured for `3477-FC`. For tn5250, resize the terminal to at least 132 columns × 27 rows if the guest uses the larger mode. Record client version, VM model, station model, and any negotiation or keyboard failures. Local detached launch output is written to `launcher-logs/terminal-*.log` inside the VM directory.
5. If a remote VM is available, start it through **Remote Hosts → Manage VMs…**, refresh after the station listener appears, then use **Console**. The client runs locally and uses the inventoried station model and port with the remote profile's direct console host. Remote service start uses the existing manual Console workflow. Loopback-only remote listeners require a separate SSH tunnel and manual client launch.

These steps use Solstice's workstation listener. No guest TCP/IP configuration or Telnet service is required.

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

## Troubleshooting

| Symptom | What to check |
| --- | --- |
| **No VMs listed** | Verify **Settings → VM root**, inventory filter, search text, and that VM directories contain `chassis.toml`; click **Refresh** |
| **IPL button fails or blocks** | The VM must be stopped and unprotected; run **Health**, verify executable, chassis, disks, console port, tape, and any required TAP |
| **VM launches then quits** | Open **Live Logs** and **Sessions**, inspect the selected boot log and process exit notice; read the full log on disk if the tail is insufficient |
| **Console doesn't open** | Check terminal executable/argument template in Settings, whether the console listener is ready, and the VM's console port |
| **Tape mount/eject is missing** | Confirm VM is running, executable identity is known/registered, and the build supports live tape inspection; a mounted drive offers Eject rather than Mount |
| **New TAP disappears after reboot** | This GUI creates a runtime TAP only. Configure persistence separately in the Linux network stack or recreate it |
| **Hardware changes won't apply** | The VM must be offline and unprotected; check Validate output and staged Change preview |
| **Archive seemed to do nothing** | Switch to the **Archive** or **All** filter; archive is logical visibility, not file removal |
| **Target OS is wrong** | Edit **Target OS**; it is metadata, not an automatic guest-version detector |
| **A log search misses an older event** | Only the last 256 KiB is shown; open the complete trace/log file using **Open folder** |

## Preservation and operational cautions

- **Back up important VMs before experimentation.** Keep original disk captures and installation media separate from working VM copies. Guest activity can write to its disk images.
- **Do not clone, edit hardware, or copy working disks while a guest is active.** Close/stop OS/400 cleanly first.
- **Never eject a tape during a guest save, restore, or read.** The manager cannot know whether OS/400 has finished its logical operation.
- **Use one manager instance for configuration edits.** Avoid simultaneously editing its settings or launching a guest outside the GUI while a hardware change is in progress.
- **Do not expose emulator listeners casually.** Binding to `0.0.0.0` can expose console and control endpoints to your LAN; prefer loopback or intentionally firewalled access.
- **Closing the manager is not a shutdown action.** Active management operations block GUI closure; detached guest processes otherwise remain independent.
- **Native validation is not guest compatibility verification.** A successful config save or preflight result does not prove that your chosen release, disk geometry, printer, LAN adapter, or tape is usable inside OS/400.

## Features in the text launcher, not yet fully exposed in the GUI

Use `python3 solstice_launcher.py` for **template-based disk-image import**, explicit historical parent/lineage assignment, and **advanced TTerm connection-profile setup**. The text launcher also provides foreground boot choices; the desktop GUI intentionally uses detached boot. Both interfaces share VM files and settings.

Consult the [repository README](../README.md) for the text launcher, current installation details and implementation notes, and [ROADMAP.md](../ROADMAP.md) for work that is planned but not yet part of the GUI.

## Validate the checkout (for contributors)

The normal test suite can be run from the checkout with:

```bash
python3 -m unittest discover -s tests -v
```

For the optional desktop GUI smoke tests in a headless Linux environment:

```bash
QT_QPA_PLATFORM=offscreen python -m unittest discover -v
```

Test operations that create/boot VMs against **disposable copies**, not the preservation originals. These automated tests cannot establish that OS/400 itself IPLs successfully on a particular Solstice build.


## Optional Linux and macOS host process monitoring

Enable **Settings → Enable live VM process monitoring**. Defaults: two-second samples, five minutes of in-memory history. CPU, memory, and storage I/O display can be selected independently. Use **Columns → Host CPU %** to show or hide the sortable CPU column. The dedicated **Performance** tab shows the selected running VM’s CPU history, 60-second average, resident host memory, storage read/write rates and process uptime. The VM host CPU summary totals available samples (hover to see coverage).

100% represents one logical host CPU core, so multithreaded processes can exceed 100%. This is not OS/400 CPU utilization or proof of useful guest progress. Storage rates use Linux process read_bytes/write_bytes: cached reads, delayed writes and guest logical I/O may differ. Stopped VMs show a dash in the CPU column; running VMs show Disabled, Sampling…, or Unavailable until a numeric reading is available. The Performance tab remains accessible even when monitoring is disabled, with a shortcut to Settings. The first sample establishes a baseline. Linux checks lock ownership. macOS checks running state, executable, boot arguments and process start time. Its storage rates use kernel disk I/O counters. A dash means unavailable, including during baseline sampling. No guest commands, trace logging, or new dependencies are required. History is discarded when a VM stops, restarts, or monitoring is disabled or reconfigured. Settings are local to the desktop configuration.


## Removable media and optical D IPL

See the [macOS live optical checklist](MAC_optical.md). A repeated mounted path makes the next position ambiguous. Select the intended disc explicitly.

The IPL dialog offers tape and optical fields according to the VM's configured drives, not its model name. On a VM with both drives, choose **D IPL source: Tape or Optical**. Only that source is passed to Solstice for D IPL, preventing a remembered tape from taking precedence over the installation disc. For A/B/C IPL, both can be attached. Use an existing ISO/UDF disc image (plain or gzip/bzip2 compressed). The selected Solstice executable must support the declared hardware; native preflight remains authoritative. No optical drive is added automatically to existing CISC machines.

The **Media** toolbar action opens the integrated workspace for all configured drives. Use the drive selector, library and live status controls described below. For stopped VMs, stage startup media for the next IPL. Live operations require process verification and guest I/O confirmation.


### Integrated Media workspace

Select a VM and click **Media** to open its Media tab. Both configured drives are shown simultaneously; choose a drive to filter the searchable library. Use the folder filter for release directories or Recent for recently mounted images. Mount/change, eject, inspect tape contents, and create blank tapes from the same workspace. Double-click a library image to mount it (confirmation remains). **Larger window** moves the same workspace into a modeless window; close it or choose Return to Media tab to restore it. Status refreshes every five seconds while the workspace is open, without blocking the main GUI. For stopped machines, mount at IPL using the same Library browser or Browse.

An ordered media set is stored per VM and drive in desktop preferences. Add each image in installation order, adjust with the arrow buttons, then use Previous/Next once the currently mounted image is part of the set. The launcher does not guess volume order or change media automatically. A tape exchange explicitly confirms eject and mount; if the mount fails, the drive can remain empty. Tape mounting retains the cross-VM sharing check and existing media-root restriction. Optical discs can be shared read-only. Compressed optical media are identified by their source filename rather than the emulator cache name. Unknown live status disables media changes.

Mounting another tape while one is loaded performs an explicitly confirmed change (prechecks sharing, ejects, then mounts); an optical operation is confirmed against live status after the control command returns. A running session must be verified before any live change.

For a confirmed stopped VM, **Mount for IPL**, **Change for IPL**, and **Clear IPL media** update the remembered startup images without issuing emulator commands. The cards show `At next IPL` rather than live mount status. The IPL dialog preselects the most recently staged drive as the D IPL source when both are populated; the IPL type and keyswitch are not changed. Live media changes still require a verified running session.


### Rename and build provenance

Rename VM is available for stopped Linux and macOS VMs, including protected templates. It changes the inventory directory name, preserves the lineage ID and protection, and migrates launcher archive, boot, build preference and session log paths. Historical launch commands are retained. External terminal profiles, external absolute references and other applications are not renamed. Absolute self-references in chassis or symbolic links are refused; use normal relative paths. Do not rename during an external backup or another management operation.

Builds shows the binary version, branch, embedded build-script timestamp (UTC) and commit. Select a build for file modification time, compiler, profile, dirty marker, QA runner availability, source checkout comparison and last use of the executable path. Refresh metadata after rebuilding. Check upstream queries the canonical upstream main without fetching or changing the checkout; ahead/behind counts require both revisions locally. Compare builds and Copy info support diagnostics; notes are saved with Apply. Missing/older binaries may have unknown metadata. The launcher executes registered binaries with --version and caches by file identity. The Sessions tab records the inspected executable SHA-256, embedded stamp, machine and clock configuration for new GUI/TUI launches; old sessions and QA-internal IPLs are not retroactively populated. The fingerprint is a pre-launch observation, not a cryptographic attestation of the running process. Do not rebuild during launch.


### Remote Hosts — deployment discovery and profiles

Click **Remote Hosts → Add host…** to save an SSH destination, remote VM root, emulator path, existing bridge, console port range and preferred systemd scope. For example use an SSH alias or `user@solstice-server.example`, with paths verified on the actual server. **Inspect host** works before Apply and runs read-only discovery over SSH using the existing trusted host key and key/agent (no passwords captured). It reports OS, architecture, CPU count, memory, free disk, emulator version/hash, QA runner availability, interfaces and NetworkManager, configured VM ports, listening TCP ports, candidate console ports and system/user Solstice services. Port candidates are observations, not reservations; revalidate before deployment. VM lock observations are not a guarantee of guest power state. Systemd authorization is not checked and no sudo is invoked. Copy report for review; Apply saves only local profiles. Host inspection alone makes no remote changes. Use the separate Publish, Install services and Remote VMs workflows below.


### Publish to Host — verified offline copy

Save a verified Remote Hosts profile with an existing writable VM root, actual Solstice binary, system service scope, available console port range and optional existing bridge. Stop the source VM; select **Publish to Host**, choose a host, inspect the fresh report, review remote name, port mapping, dedicated TAP and listener exposure. The default is loopback-only (use SSH forwarding). A missing or different source IPL fingerprint is called out before confirmation. A protected template may be published as a runnable copy without changing the source marker. The copy has a new lineage ID; guest disk identity, MAC/addresses and OS configuration are not regenerated. Do not run both guests concurrently on the same network unless their identities are made unique.

The source is guarded during sparse rsync transfer and both source and destination manifests are checked with SHA-256. Runtime sessions, cache, launcher logs, previous deployment drafts, lock and template marker are excluded. A new private remote directory is published with no-replace rename only after native chassis validation, port/TAP/service collision checks and binary hash verification. Failed transfers retain a unique staging directory for manual investigation; automatic resume is not yet implemented. Source QCOW2 backing chains, external references and unsafe paths are refused. Space checking uses the conservative logical file sizes.

The new VM contains `.launcher-deployment/manifest.json` and reviewed systemd unit drafts, based on the existing Ubuntu systemd-networkd model. **Publishing alone does not install, enable or start them.** No sudo, existing service/bridge modifications or emulator replacement occurs. TAP unit drafts create a fresh dedicated TAP without IP address flushing; they fail if that name is already present. They are intended for boot-time creation, not live restart. No automatic emulator restart. The separate Install services workflow below provides authorized installation and verification; always shut down the guest normally before stopping its emulator service.


### Install published system services

After a verified publication, choose **Remote Hosts → Install services…**. The launcher discovers published manifests (including earlier publications), verifies the remote binary fingerprint, account, VM/listener inventory, and bridge, and presents regenerated unit definitions. Defaults are install only; enabling at server boot and immediate startup are separate opt-in choices. Do not enable or start until duplicate guest identities have been resolved. The dedicated TAP unit checks the owner, TAP type and bridge before reusing an existing interface on subsequent service starts. It never flushes addresses or deletes interfaces.

Review the command, then open the installation terminal on Linux (requires x-terminal-emulator), or copy the command into a local terminal. Existing SSH keys/known_hosts are used, and the single remote sudo invocation handles interactive authorization. The fixed installer regenerates the exact reviewed units instead of trusting files in the remote user-writable draft directory, checks the published chassis and executable hashes and refuses existing unit files. The published VM must not have been booted yet (a machine lock is refused). Partial installation retains new files for inspection. The launcher does not automatically capture the terminal result or mark the manifest installed; use Inspect host to verify actual systemd state. No service restart or removal is provided. A successful service start is not proof of guest IPL completion.


### Manage remote VMs

Under Remote Hosts, edit the host and opt into **Prefer direct LAN listeners when publishing** for a trusted LAN; optionally set a different direct console DNS name or IPv4 address. Old profiles retain the loopback publishing default until edited. This setting does not change existing VMs. Select a host and click **Manage VMs…** to inspect the actual VM inventory and matching system services, including older manual deployments. Match the effective boot command and SSH account, not directory naming; ambiguous or unsupported units are read-only. Refresh is automatic every ten seconds when idle. Systemd active does not prove IPL completion. Recent logs show journal entries permitted to the SSH account; Follow logs opens an interactive terminal with sudo journalctl. Console uses the configured direct LAN host and station 0.0 port, with unique managed TTerm profiles. Loopback-only listeners are refused; manual SSH forwarding remains possible. Host operations open a reviewed terminal command, revalidate unit identity, and request interactive sudo. Stop and restart are host-level operations only: complete normal OS/400 PWRDWNSYS first, then confirm that shutdown has completed with **Yes** (default **No**). Start checks offline lock, port and TAP conflicts; enabling boot is separate. Listener settings are an initial offline hardware editor limited to bind IP addresses, with diff, native config validation, an exclusive lock and backup; it does not touch disks or service definitions. Use Hardware and Media for the additional remote configuration and media workflows below. Automatic guest shutdown and automatic SSH tunnels remain follow-ups. No action changes the existing shared bridge or TAP units.

The main toolbar now has **Remote VMs**, which directly opens the single saved host or asks which host to manage if several are configured. Failed or in-progress inventory refreshes disable row operations until a successful refresh. After opening a service-operation terminal or saving a listener edit, refresh before further actions.

**One-time IPL:** After normal guest shutdown and stopping the emulator service, choose **IPL once…** in Remote VMs, select A/B/C and N (Normal) or M (Manual), and authorize the reviewed command. The ordinary unit and boot-enable status remain unchanged; a temporary runtime override is removed after the requested Solstice process arguments are observed. The selected mode applies to this emulator process, not to a guest-initiated internal restart. The following ordinary service start uses its original arguments. D IPL requires remote media support and is not offered. Only simple non-root Solstice boot services without existing systemd drop-ins or automatic restart policies are supported. If interrupted, inspect terminal output; the one-use token is consumed before emulator exec so an already-started special IPL is not repeated even if runtime cleanup fails. A stranded runtime override may require administrator inspection/removal and daemon-reload; it disappears on host reboot. Never stop a live OS/400 guest simply to change IPL mode.


### Compact action toolbar

The main toolbar groups existing operations into **Create**, **IPL**, **Console**, **Power**, **VM**, **Media**, **Diagnostics**, **Remote**, **Tools**, and **Settings**. Click the IPL or Remote main button to open the regular IPL dialog or Remote VM Manager; use its arrow to see more actions. Other grouped buttons open menus. Remote host settings and Publish to Host live under Remote; hardware, clone, rename, template, archive, target OS, notes and delete live under VM; host network, builds and QA packs live under Tools. Right-click a VM inventory row for the same VM-specific actions. Destructive actions remain separated and retain existing safety confirmations. Repeat last IPL reviews the most recent recorded supported boot command, including the exact executable path and media, and performs the same preflight and confirmation as an ordinary IPL. Control Panel settings come from the current preferences. It is unavailable without a recorded session, or while the VM is running or protected; custom boot arguments must be reviewed with ordinary IPL. No VM or settings migration is required.

The compact toolbar uses equal-sized control footprints, 24px main icons and visually joined 22px-wide menu chevron targets. Click the face of a menu-only group or its arrow to open the menu; IPL and Remote retain their separate primary action on the face. The layout adapts to the UI font and theme. Toolbar dropdown and inventory context menus use the application font plus five points, 32px menu icons and additional row padding; other menus and the main window keep their usual font sizes.


### Printer Output (local and remote)

Select a VM and open the dedicated **Printer Output** workspace tab. For remote VMs, open **Printer Output** in the Remote VM Manager. The viewer discovers configured printer output directories from the chassis. Select a printer and numbered job. Follow latest job automatically selects newer files; selecting an older job disables that behavior. Live refresh reads completed pages roughly every 1.5 seconds locally or 3 seconds remotely while visible. Solstice appends completed pages and rewrites the text on job end, so the viewer reads a fresh bounded snapshot. An empty file may mean no page has finished yet. SCS saved indicates the paired raw file exists, not a guarantee the entire guest report printed successfully. Fixed-width display preserves columns and marks form feeds. Search, copy displayed text or copy file path; original files are unchanged. The preview is limited to the last 1 MiB and newest 2,000 jobs per printer. Remote VMs use authenticated read-only SSH, no sudo or remote launcher install. The configured output directory may be outside the VM. This is not a guest spool queue manager or print-to-paper feature.


### Remote hardware configuration

After normal guest shutdown and stopping its service, select the remote VM and choose **Hardware…**. The same guided and advanced hardware editor stages system, memory, workstation, printer, tape and supported optical/debug fields from a remote chassis snapshot. Native validation runs against the actual remote service executable, with remote port checks, a chassis hash check, an exclusive machine lock and a dated backup before atomic replacement. The existing systemd service and TAP topology remain unchanged. Disk allocation, attachment and non-destructive detachment are available through the Disk operations workflow below; controller changes remain restricted; adding/removing LAN adapters or changing TAP membership requires a separate provisioning workflow. Optical fields can be edited in Advanced; live media mounting is a separate Media action. Changes to model or firmware can prevent an existing LIC from IPLing; native validation is not an IPL test. No sudo, copying existing disks, resizing or deletion is performed. Blank disk allocation is explicit and validated separately.

Use **Clear jobs…** to hide previously completed (paired text and SCS) jobs for the selected VM and printer, after confirming the count. This is a persistent local viewer preference, not deletion or an OS/400 spool operation. The original files remain in place to preserve Solstice numbering; unfinished and subsequently created/finalized jobs remain visible. **Show cleared jobs** reveals older output again. Clearing does not reclaim disk space and does not change the view on other launcher installations.


### Remote disk operations

In a stopped, unprotected remote VM, open Hardware → Disk units → Disk operations. Create blank stages a new sparse raw 520-byte-sector image; Attach private image lists unattached regular files directly in the remote VM storage directory (not the local computer). Detach keeps the original image, and Select load source requires explicit confirmation. Validate checks the remote catalog, path ownership (no symlinks/hard links/shared QCOW2 backing or external data), geometry, duplicate/cross-VM references, load source and available host capacity, without creating the disk. Apply rechecks these constraints under the existing VM lock, writes a chassis backup, creates new files exclusively, and atomically replaces the chassis. If apply fails after creation, new files are retained and their paths reported; no existing disk is overwritten, resized or removed. Capacity check conservatively requires free bytes for the total new virtual capacity, despite sparse allocation. Guest disk configuration and initialization remain separate OS/400 tasks; do not detach an active ASP disk without appropriate guest procedures. Only new images directly within the VM storage directory are supported; existing archival paths remain unchanged.

### Remote removable media

Select a running, unprotected managed VM in **Remote VMs → Media…**. Choose Tape or Optical, enter the server's media directory (not a local path), and select **Refresh / Browse**. Double-click a directory to enter it; **Parent directory** moves up. Select an image to mount or exchange it, or eject the current medium. Confirm the guest has finished media I/O; it may write to tape images, so use working copies of archival media. The launcher rechecks the actual systemd process, session, chassis and mounted state, refuses known conflicting tape use and verifies native status after changes. A failed tape exchange may leave the drive empty; refresh before retrying. Tape sharing checks cover VMs within the configured remote VM root and launcher operations, not unrelated hosts or external tools. No sudo, remote launcher installation or service changes. This initial dialog supports explicit per-volume selection; persistent ordered sets, blank tape creation and remote D IPL are separate follow-ups. Test with disposable copies before using important media.


### B10 firmware and 6152 connectivity (Solstice 0.6.1)

The Hardware editor's B10 MFIOP dialog shows the status of the VM's private
`storage/mfiop-2507.rom` (64 KiB) and `storage/panel-b10.rom` (8 KiB).
A staged import does not take effect until Save & Close. The optional import
field is a new replacement source, not the saved firmware path. Opening it
again never reimports an existing file. Stand-ins do not require images.

The 6152 supports disconnected, UDP pseudowire, embedded Meridian, and legacy
TCP listen/connect selections. The modern format is
`line = "udp 127.0.0.1:24001 127.0.0.1:24002"`; the peer is optional.
Legacy TCP entries are retained for older builds and must be changed explicitly
when upgrading. The selected Solstice executable validates the declaration.
UDP binds are checked separately from TCP listener ports, and the peer port
is not reserved locally.

Embedded Meridian lines already configured in TOML can be reopened without
changing them. Configure the line and its matching Meridian routing tables
together in the Meridian / SNA page or Raw TOML. Remote
UDP endpoint edits and publishing machines with UDP/Meridian require separate
host-side review rather than bypassing the remote network checks.

### Native 2617 Ethernet adapter (Solstice 0.6.1)

For a local CISC VM, choose **Hardware → LAN adapter → Configure LAN…**,
select 2617-001, then select **own** code. The form shows whether the
64 KiB `storage/lan-2617.rom` is installed or staged. Select a user-owned
V3R2 installation tape (the selected Solstice build extracts the ROM in a
disposable, unbooted A02), or import an already extracted ROM. Solstice
accepts both raw 65,536-byte ROMs and 65,600-byte ROMs containing a 64-byte
media header. The launcher preserves either format without modifying its
contents. Save & Close applies the ROM and chassis settings together; cancel does
not alter the VM. Existing stored ROMs may be reused. Stand-in is still
the default and switching back does not delete the ROM. The 2625 and
2723 are not selectable for guided own-code operation. Remote changes
to LAN code still require host-side review.

The native creation wizard allows an explicit CISC adapter selection;
choose 2617 and own code, then select the V3R2 ROM source tape separately
from installation media. No emulator firmware is distributed by the
launcher. The native validator and an actual guest IPL are the
authorities on compatibility.

The native 2617 runs diagnostics at every IPL (a pause of about two to
three minutes at C6xx4101 is expected). Its resource addresses differ
from the stand-in; existing Ethernet line descriptions may need a new
resource name from WRKHDWRSC TYPE(*CMN). OS/400 V2R1 does not recognize
the 2617; preserve existing 2625 declarations where required. Test on
a disposable clone and retain existing guest configuration.

### Embedded Meridian / SNA routes

For a stopped local machine, use **Hardware → Meridian / SNA → Add route**.
A B10 must already use explicit native MFI/OP own-code (configure it in B10
MFIOP first); a System/38 offers transmit OUs 20–27. The route sets the
corresponding 6152 or communications line to `"meridian"` in the staged
chassis. An existing direct UDP endpoint is replaced only after confirmation.
No host interfaces or operating system SNA configuration are created.

Enter the SDLC station address in hexadecimal, and the **converter's** role
(secondary means the guest is primary). Choose Ethernet / TAP and an existing
host TAP interface from the editable dropdown (or type a custom interface
name), plus converter and remote station MACs. TAP discovery is refreshed
when the dialog opens and preserves saved names even if not detected.
The TAP must exist when Meridian starts. Alternatively choose DLSw and the MACs
plus initial switch listener/peers; or Snusnu and the target, CP, optional LU,
concentrator URL and token-file path. The token is never entered in the form.
For new Snusnu connections use WSS, or loopback WS for an existing TLS tunnel;
Solstice reads the token file at startup relative to the chassis directory.
The initial DLSw listener is optional and a non-loopback bind requires
confirmation. Shared settings are reused, not silently replaced. The native
executable validates the actual configuration when Validate or Save & Close
is used. No connectivity test or guest line configuration is performed.

Multiple stations on the same machine line are supported; they must have
distinct station addresses and cannot select the converter's primary role.
Edit or remove routes individually. A last route disconnects its machine
line; if it would leave otherwise-invalid shared settings, use Raw TOML to
review and remove those settings together. Existing advanced layouts, shared
DLSw/Snusnu changes, DLSw LAN-side tables and summary settings remain available
in Raw TOML; the guided editor never rewrites other routes. Inline comments
within a modified route may be rewritten. Remote editing and publishing for
Meridian still require host-side network review.


### System/38: declaring a blank 3370 disk drive

For an existing, stopped, writable **local System/38 VM**, open the hardware editor and choose **Disk operations**. The System/38 inventory lists filename-declared storage rather than AS/400 disk units. Choose 3370 model 1 or model 2 and an available even OU (C0, C2, C4, C6, C8, CA, CC or CE). A drive uses two consecutive actuators. The launcher creates one empty `storage/3370-Cx.img` (model 1) or `storage/3370-2-Cx.img` (model 2); a compatible Solstice build creates/sizes the actuator pair when it attaches the drive. Existing files are never overwritten or resized by this operation. The launcher rejects conflicting OU pairs, strings with 9332/9335 disks, linked disk files, and running/unknown VM state. This is an immediate file operation, requiring its own confirmation, not a pending chassis edit.

Use a compatible Solstice build with 3370 support. Guest SM1 MCR Update and auxiliary storage initialization remain manual: MCR A11/B11 for model 1 or A12/B12 for model 2, with the second string requiring guest-model support. Do not mix 3370 with 9332/9335 on the same string. Back up existing storage before making guest configuration changes. This operation does not attach existing images, remove drives, create new System/38 VMs, or manage remote storage.
