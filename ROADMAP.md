# Solstice VM Manager roadmap

This roadmap distinguishes merged capabilities from work in progress and future ideas. It is not a release schedule. Keep the desktop and text interfaces on shared management services and retain safety checks.

## Current baseline

See the [README](README.md), [user guide](docs/VM_MANAGER_GUIDE.md) and [development history](CHANGELOG.md) for merged features. Desktop management, the guided hardware editor, QA packs, local and remote media, remote deployment and lifecycle management, and managed upstream builds are already implemented. Continue validating on disposable VMs and actual compatible emulator builds.

## Active development

| Feature | Status / scope |
| --- | --- |
| Remote ordered media and blank tapes | Planned; validate multi-volume selection and safe server-side creation |
| Native Windows | Experimental; limited B10/V1R1 local preview, not general support |
| em34xx compatibility | Continue guest validation across models and releases; managed profiles and optional automatic console launch implemented |
| Integrated offline AS/400 disk explorer | Development branches; start with read-only evidence-backed browsing and extraction. Editing requires validated format semantics, private copies, transactional changes and guest verification |
| B10 own-code and storage | Launcher support implemented against b4960d4. Guest and physical layout verification remain. |

## Desktop UI v2

See [desktop UI v2 design and acceptance plan](docs/DESKTOP_UI_V2.md).
Develop on a review branch with opt-in preview mode; retain existing desktop
and text workflows until the replacement has been validated. Prioritize
compact inventory, workspace layout and console aspect ratio, then intent-based
wizards, shared cross-platform capabilities and integrated media exploration.

## Further priorities

- Remote D IPL, guest-aware shutdown, optional SSH tunneling, backup/retrieval and explicit redeployment.
- VM comparison, backup/snapshot workflows, named IPL profiles, release compatibility and hardware discovery from upstream when supported.
- Printer export, page navigation and complete job export.
- Strengthen template protection and process ownership checks without compromising portability.
- Future networking: guided Snusnu onboarding; guest Token Ring adapter support is deferred until upstream emulator support exists. No Token Ring adapter is offered by the launcher today.
- Continue documented QA validation across releases and hardware; improve wizard navigation and accessibility.

### AS/400 parity follow-up

The [AS/400 hardware guide](docs/AS400_HARDWARE.md) covers the implemented
memory, storage and own-code workflows. Native chassis checks cover
noncontiguous 6105-020 and expanded CISC memory. Guest verification remains
for V1 and V2 installation and shutdown, native panel and printer
operation, SDLC loopback, and DLYJOB timing. Verify additional physical
9404 resource-position pairings against the service drawings before
tightening layout constraints. Own-code 2507 resume needs upstream support.

### Remaining upstream parity

The December 26–28 merged launcher changes are summarized in [What's new](docs/WHATS_NEW.md). Phases 5 and 6 and local post-IPL TWX1 launch are implemented; live guest and macOS validation remain separate. Remaining System/38 storage and 3476-EA display parity remains planned. Guided snapshots/storage and broader System/38 workflows remain planned; respect image locks, dependencies, protected templates, and old snapshot formats. Use synthetic fixtures and reviewable PRs, without expanding into Snusnu onboarding or Token Ring until separately requested.

## QA Packs workspace

The desktop workspace covers pack discovery and editing, explicit media
mapping, native validation and execution, live monitoring, retained machine
import and comparison of reports. See the [GUI walkthrough](docs/GUI_USER_GUIDE.md#qa-packs--install-v5r2-on-a-model-810)
and [architecture notes](docs/QA_PACKS.md).

- Collaborate upstream on an explicit console handoff after failure, with
  structured state, a clean transfer of console ownership and a separate
  stop action for a retained running emulator.
- Explore recording operator actions as draft QA steps. Screen matchers,
  redaction of typed values, timing and failure paths need author review.
- Base a graphical pack editor on a versioned, round-trippable upstream
  syntax model so unfamiliar statements and comments survive edits.
- Use the native batch runner and structured reports for a regression matrix
  across OS/400 releases and emulator builds. Each cell needs authorized
  media mappings, isolated listeners and explicit retention settings.
- Use native repeat for sequential reruns. Scheduled suites still need job
  ownership, overlap controls, disk usage policy and durable notifications.
- Explore linking failed phase steps, SRCs and trace positions to the
  emulator debugger when the upstream runner exposes stable session IDs
  and a documented attach interface.


## Design principles

- Preserve archival originals and keep writable disks private.
- Use native Solstice validation; distinguish valid declarations from successful guest IPL.
- Preserve custom builds, settings, metadata, and headless workflows.
- Fail closed when ownership or state cannot be verified.
- Keep private VM names, paths, network details, captures, credentials and guest data out of the repository.
- Maintain reviewable feature branches and regression tests; document limitations clearly.
