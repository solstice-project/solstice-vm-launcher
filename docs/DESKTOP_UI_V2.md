# Desktop UI v2: design and acceptance plan

## Objective

Make everyday VM management approachable without removing expert controls. 
Build on PySide6 and the shared Python management services; do not rewrite
Solstice configuration or guest-management logic as part of a UI redesign.
Keep the existing text launcher, on-disk format and safety guarantees.

## Desktop layout (phase 1)

Start the desktop normally:

```sh
.venv/bin/python solstice_gui.py
```

Windows: use `.venv\Scripts\python.exe solstice_gui.py` if that is the
installed environment. The compact desktop is the only layout; the old
`--ui-v2` flag is accepted as a no-op for existing shortcuts. Previously
saved v2 window/splitter and column preferences are retained. The classic
layout preferences are not applied to the new layout. No guest migration is needed.
Normal operation still has real effects: test with disposable working copies,
not preservation originals. Startup follows the existing automatic-update setting.

- Narrow searchable Machines sidebar; default Name, State, Target OS.
  Columns retains full inventory access and a Compact columns reset.
- Compact inventory counts, smaller grouped toolbar and name-priority sidebar.
  Existing prototype splitter sizes migrate once; subsequent adjustments persist.
  VM names retain a minimum width; narrow views scroll rather than hiding names.
  Full inventory cell text remains available on hover. Common VM tasks sits
  above the Machines heading, separate from search/filter controls.
- View > Build information opens a floating nonmodal tool window rather than resizing
  the workspace. Short managed-directory revision, selected/default identities,
  expandable exact paths, copy and open-folder actions. Directory revisions are
  not embedded binary provenance. Build status, indeterminate progress and log
  access occupy one compact row. View > Appearance switches themes immediately
  and marks the active theme.
- Overview presents human-readable machine facts with advanced raw report and
  provenance available on demand. Target OS remains unverified catalog metadata.
- Six workspace tabs: Overview, Hardware, Media, Storage, Diagnostics and History.
  Diagnostics offers Live Logs, Performance and Printer Output; History offers
  Sessions, Lineage and Notes. Existing action routes still select the same pages.
- Overview owns a resizable horizontal console preview; the viewport fits
  4:3 with unused space outside it, never stretches glyphs, and has no
  192-pixel height cap. Other tabs have the workspace to themselves.
- Poll only the selected running machine while Overview is active. Keep
  redaction, read-only capture, session verification and stale-result checks.
- Choose a task opens the existing enabled QAction routes for creation,
  import, IPL, clone, media, health and publish. It is a task chooser, not
  a completed multi-stage installation wizard.

## Hardware editing and TAP discovery

Local hardware editing includes a Raw TOML tab with a full text editor, staging,
diff and Save & Close. Stage changes returns directly to Change preview;
Stage & validate also runs validation after the nested editor closes.
The hardware dialog reports validation progress/result and retains the draft
after errors. The final action is Close when no changes are staged, and Save &
Close when the draft differs from the original. Validate never saves or closes.
Cancel, Escape and the window close control discard changes only after explicit
confirmation; none writes the draft. Failed validation leaves the editor open.
Use this convention for future staged-edit dialogs; reserve Apply for saving
without closing. The explicit expert override still runs the native
validator and permits only an explicit rejection; malformed syntax, offline
and template checks, stale chassis, disk and port checks remain mandatory.
The original chassis is backed up and the rejection is displayed after save.
A separate unchecked-by-default Expert skip-native-validation checkbox is available
throughout the local hardware editor, including when the validator command is
unsupported. It skips only the native subprocess, keeps host safety checks and
backs up the chassis. Hardware editing uses the remembered VM build when present
and displays its executable. An independent checkbox in the local IPL dialog
skips only the native preflight command (including the worker recheck). Its
value is remembered per VM when the dialog is accepted, even if preflight later
blocks launch; Cancel leaves it unchanged. It defaults to off for other VMs,
and unchecking it restores ordinary validation. The remaining host preflight
and warning review are mandatory. Repeat last IPL does not inherit the bypass.
Solstice still validates its own actual boot.
Remote raw edits/override are not supported: remote service topology remains
restricted.

New VM creation and local LAN editing discover existing Linux TAPs, exclude
bridges/TUN devices, retain custom names and provide Refresh TAPs. Other hosts
may use a manually entered name; no TAP is created automatically.

## Subsequent phases

1. Evaluate actual prototype at small and large screen sizes, different themes,
   HiDPI and keyboard-only navigation. Refine hierarchy, spacing, accessible
   labels, sidebar presentation and overview summary. Separate widgets into
   modules as appropriate.
2. Consolidate VM-specific workspaces: Overview, Hardware, Media, Storage,
   Diagnostics and History. Preserve access to printer output, performance,
   logs, notes, lineage, builds, sessions and remote actions. Provide an
   optional detachable/pinned preview, not a permanent space reservation.
3. Add task-oriented guided workflows. First create/install from tape or
   optical media; then import, safe clone, LPP/PTF installation, troubleshoot,
   and publish. Use release/model/build evidence and native validation;
   distinguish unknown, experimental, and independently validated cases.
   Stage a plan, allow Back/Cancel before changes, explicitly review disk and
   network identity and media, and never silently start or overwrite a guest.
   Reuse existing action handlers and backend validators. Do not automate
   OS/400 guest prompts without an independently validated workflow.
4. Unify desktop layout and capability reporting across Linux, macOS and
   Windows. Keep host-specific subprocess, locking, networking, terminal and
   packaging logic behind shared interfaces. Review concurrent Windows PR
   #44; do not imply platform parity from offscreen tests. Maintain the TUI.
5. Add integrated evidence-backed disk and tape exploration in Storage/Media.
   Start read-only on offline/private images; require validated semantics,
   transaction/rollback and guest verification for any later writes.
6. Release only after regression and actual-host review. No changes to
   archival originals or real guest data in test fixtures.

## Acceptance

- Single compact desktop layout; text launcher behavior retained. No changes
  to shared VM metadata or operation safety checks.
- All current management actions remain discoverable; disabled operations
  remain disabled. Force Stop and Delete remain separately confirmed.
- No preview distortion, selected-VM leakage or polling in unrelated
  workspaces; the preview is not an interactive console.
- Validate display fitting at 1024x768 and 1280x720 and inspect at 1920x1080
  and higher; test resizing, column presets, keyboard navigation and themes.
- Test Linux actual desktop first, then macOS Intel/Apple silicon and Windows
  as available. Record observed limitations rather than marking unsupported
  functionality as complete. Run both existing unittest discovery suites.
- Keep review branch unmerged until interactive user acceptance.
