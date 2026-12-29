# Contributing

Use a feature branch from current main and open a pull request with a clear user-visible objective, scope, tests, limitations and documentation updates.

- Keep GUI and text workflows on shared management services.
- Validate configurations against the actual selected Solstice executable. Do not equate a valid configuration or running process with a completed IPL.
- Preserve existing VM directories, settings, user-selected binaries and archival images. Require explicit confirmation for destructive or privileged operations.
- Use temporary synthetic fixtures; never commit licensed media, recovered source/data, private lineage metadata, credentials, screenshots of real systems, or personal host paths. Use illustrative names, loopback addresses and reserved example addresses in docs.
- Distinguish merged capabilities, experimental behavior and future work. Preserve original evidence privately when anonymizing a lab walkthrough.

Run the two unittest discovery commands in the README, including offscreen GUI tests. For hardware or guest behavior, validate separately with disposable authorized media and note the build and release used. Do not publish sensitive traces or configuration artifacts.
