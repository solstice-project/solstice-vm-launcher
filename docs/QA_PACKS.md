# Desktop QA Pack integration

The [desktop guide](GUI_USER_GUIDE.md#qa-packs--install-v5r2-on-a-model-810)
walks through the V5R2 flow. The launcher implementation follows the upstream
[runner documentation](https://github.com/solstice-project/solstice/blob/v0.6.1/docs/testing.md),
[pack parser](https://github.com/solstice-project/solstice/blob/v0.6.1/crates/solstice-qa/src/pack.rs),
and [runner entry point](https://github.com/solstice-project/solstice/blob/v0.6.1/crates/solstice-qa/src/main.rs).
These references point to the public Solstice 0.6.1 tag.

## Pack inventory and execution copy

`solstice_qa_pack.py` indexes line-oriented declarations and tracks the
character spans of literal media locations. It recognizes the native lexer's
double quotes, two escapes, comment boundaries and semicolon-separated
actions. Metadata includes release, initial comments, machine and chassis
declarations, boot and continuation, budgets and stalls, step declarations,
built media and their dependencies, and saved-disk inputs and outputs.
The native `check` command validates both the source draft and the final
execution pack. It reports invalid or unsupported syntax at native line
numbers. Execution staging edits only the spans of known literal media
declarations. New media declaration forms need mapping support before the
launcher can safely stage them.

The library identifies checkouts by walking the registered executable's
ancestors and looking for `qa/packs`. A copied-out executable has no source
location to discover from its path. Add the pack directory explicitly or
register a checkout-local build. Upstream entries are read-only and duplicate
filesystem references point to one inventory row. Distinct packs with the
same name retain their separate paths. Custom folders and single-file
registrations are configuration-scoped.

## Media and retention

- Exact relative paths resolve under the configured directory or HTTP(S) base
  URL. Explicit mappings take precedence and apply only when the pack path,
  symbolic name, and declared location still match. The manager does not
  search by basename or infer which volume belongs in a drive.
- The reviewed runner routes `.tap`, `.tap.bz2`, `.tap.gz`, `.tap.xz` and
  `.aws` to tape. Common ISO/UDF files and compressed optical media are read
  in place. Potentially writable local media are copied once per job using
  reflinks or sparse copies where available. Upstream reuses its pack's media
  across iterations of `--repeat`, so each iteration can see earlier writes
  to the job's private writable tape. Start separate jobs for a fresh copy
  each time. Native System/38 preflight requires external diskette media
  declared as files. It handles generated diskettes through the pack's
  `built` declarations.
- Native HTTP(S) fetches and optical decompression use a shared cache when
  no potentially writable remote media are in use. A job with those remote
  media gets its own download cache. Built media are job-local. The reviewed
  runner uses `curl` for downloads, `bzip2` or `gzip` for those compressed
  optical formats, and `bwrap` for network isolation.
- Use trusted packs and executables. A pack is an operator procedure that can
  enter commands in a guest. Network isolation is a private network namespace,
  with host filesystem access as in the upstream runner. The launcher guards
  known write paths and retained names, rejects embedded external chassis
  templates, and checks retained input with the existing offline import
  safety checks. Known TCP listener conflicts are checked before startup,
  and the native runner handles listener allocation and any subsequent race.

## Process ownership and history

`solstice_qa_gui.py` uses the manager's worker thread, file and media browser,
theme and offline import flow. `solstice_qa.py` probes the chosen executables,
prepares an execution copy, and launches a detached Python supervisor. The
supervisor invokes the native runner with argument boundaries preserved and
redirects output to a job log. It keeps a configuration-scoped file lock
open, inherited by the runner, to prevent overlapping managed runs in the
same configuration. A restart reconnects using its saved job pointer and
process identity. Linux process identity uses the boot ID and the PID's
start time to detect PID reuse. There is no automatic restart of an unknown
or interrupted run.

Cancel creates a one-time request for the supervisor, which sends SIGINT to
the runner's process group, including the ordinary isolated runner path.
The supervisor waits for the runner and records its exit. The native runner
can take time to stop the emulator and write reports. During initial media
fetching, upstream installs its graceful-stop handlers after fetching. A
cancellation at that point can end the fetch before there is a VM or report.
An externally interrupted supervisor may leave a runner without a GUI
cancellation channel. Its running lock still prevents a second managed
start while the runner owns it.

The manager follows native phase headings, reached steps, failure and
media messages, and structured SRC events when available. It uses completed
`summary.json` phase outcomes for result detail. Latest reported steps
and elapsed time remain useful while the guest is silent. The workspace
does not estimate an overall percentage or infer an installed OS from a
pack's target release.

The configuration's adjacent `<settings filename>.qa/` stores preferences,
job manifests, private pack/media copies, runner logs and the optional
shared media cache. Native results go into a new `qa-<job ID>` subdirectory
under the chosen root. The runner creates its per-iteration directories
inside it. The launcher tracks active jobs and completed, refused and unknown
outcomes even if a report is missing. The HTML, JSON, JUnit, phase logs, and
retained states stay in the chosen results root. Text previews and live
reads are bounded. Existing results can be registered separately and are
read in place.

Retained VMs are imported through the manager's existing offline review
and staged copy. This reuses storage checks, listener remapping, and
replacement of the copied QA cache symlink with a private directory. The
source machine and shared cache remain in the run results. The imported
`vm-lineage.json` records the pack, QA job and native result IDs, build,
date, result and selected retained state. The intended release stays in
QA provenance, including after a failed or partial installation.

## Manual recovery and future upstream support

The inspected runner's failure path calls `Attended.finish`, which closes
its console connection and stops the emulator before filing logs. `--keep`
retains files. The isolation message for attaching with `nsenter` describes
network reachability while the runner is running. The active runner still
controls its console, and that message is not a handoff protocol.

A future native handoff option could stop scripted input, flush reports
and the operator transcript, disconnect the runner's console, and publish a
structured handoff record containing machine path, process and namespace
identities, console endpoint, and stop ownership. The launcher could then
offer explicit attach and graceful stop actions without losing the original
failure verdict. The current workspace instead imports the stopped machine
for operator recovery. Other upstream dependencies for recording, structured
editing, scheduled matrices and debugging are tracked in the [roadmap](../ROADMAP.md).

## Verification

Run both repository test suites from a checkout with PySide6 installed.

```sh
QT_QPA_PLATFORM=offscreen python -m unittest discover -v
QT_QPA_PLATFORM=offscreen python -m unittest discover -s tests -v
```

QA tests use mock executables, synthetic pack text, one sparse log fixture and
temporary media and disks. They do not require ROMs, IBM media, or installed
guest images. Native `check` can be smoke-tested against an available
checkout without booting any VM.


## B10 own-code packs

With a compatible upstream checkout and runner, discovery includes
**v1r1-b10-6140-load.pack**, **v2r1-install-b10.pack** and
**v2r3-install-b10.pack**. Map the specified SAVSYS or distribution
volumes and the model-unique LIC tape before running. The native runner
operates plain-terminal displays, including display and with parts,
and applies chassis keys to fresh and inherited phases. The launcher
shows native stop evidence. The end exit GUEST expectation requires
guest power-off on current runners. A check stop fails the expectation
even if it has the same numeric exit code. [Upstream pack reference](https://github.com/solstice-project/solstice/blob/v0.6.1/docs/testing.md)
