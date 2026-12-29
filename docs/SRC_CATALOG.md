# Standalone SRC catalog

`src_catalog.json` is the portable, versioned data source for the launcher.
It contains original concise descriptions and factual reference-code identifiers,
not a copy of the private SRC Almanac or IBM manuals.

## Initial coverage

- IBM SY31-9062-3, Unit Reference Code Guide – 9404, fourth edition,
  January 1990: grouped VLIC reference-code table, particularly PDF pages 187–220.
  Entries retain the published four-character URC and restrict the class to A/B/C/D.
  Most of these are intentionally category summaries; they are not the full
  original diagnostic procedures or a claim that every class was observed.
- IBM SY31-9051-2, Service Guide – 9404, third edition, January 1990,
  Appendix C: individually summarized operator-attention codes.
- IBM SC41-9878-00, Licensed Programs and New Release Installation Guide,
  Version 2, May 1991: the documented V2R1M0/V2R1M1 installation context,
  Part 3 and Appendix A.
- IBM Power6 console troubleshooting and IBM i 7.5 Operations Console:
  separately scoped console references with original source URLs.
- Original launcher quick guide: retained with applicability explicitly
  unestablished where we did not verify a release.

The initial 433 expanded reference entries represent 418 distinct exact/family
patterns, **not** 433 unique exact panel codes. The set is incomplete,
especially for older hardware device codes, service-processor codes and
release-specific progress phases. The optional local almanac remains a valuable
complement; its private content must not be added to the public repository.
The public catalog uses original summaries and source locations; it does not
redistribute manual text or claim IBM endorsement.

## Schema version 1

A record has a single uppercase 8-character `code`, or a `codes` array for
multiple identifiers sharing the same source, interpretation and scope. X is a
wildcard hexadecimal nibble. `classes` restricts the first nibble when a source
uses a grouped form such as X6XX. Each record requires `meaning`, `action`
(possibly empty) and `source`. Include `locator` (page, section, URL, or precise
evidence location) whenever possible. Optional `releases`, `models`,
`machine_types` and `platforms` are arrays of documented scope values;
omitting a scope means unknown/unestablished, not universal applicability.
Use `kind` values `documented`, `category`, `summary`, or a suitable
evidence label, and `note` to communicate limitations. Keep distinct meanings
as separate records, even if the code is identical.

Example (abbreviated):

```json
{
  "code": "A6XX6048",
  "meaning": "The utility is waiting for another tape volume.",
  "action": "Mount the requested volume.",
  "source": "IBM SY31-9051-2, Service Guide – 9404, Appendix C",
  "locator": "C-9",
  "machine_types": ["9404"],
  "kind": "documented"
}
```

## Context and confidence

The lookup uses the selected VM's target OS and chassis model; the user can
override these values without editing the VM. An explicitly documented
matching scope ranks higher; partial and unscoped references remain visible.
Different documented contexts are labeled reference only, never silently
discarded. A broad category does not supersede a detailed non-conflicting
interpretation. Match V2R1 to V2R1M0/M1 when the modification is unspecified,
but distinguish explicitly different modification levels. Exact and wildcard
matches are identified. An observed binary release in a local almanac is
evidence of a posting site, not a documented restriction on applicability.

## Contributions

Record the complete panel code, its additional words if relevant, model and
release, source ID/edition/page or reproducible trace provenance, and whether
the interpretation is documented, observed, inferred, or unresolved. Use
original summaries and avoid importing restricted material. Preserve conflicting
interpretations. Check the code against the original page rather than
silently correcting ambiguous OCR. Run `python3 -m unittest test_src_lookup`
after editing the catalog.

## First expansion pass

Added nine B006 common LIC unit-code summaries from IBM SY44-0038-01 p. 2-47, four communications categories from p. 2-46 and OS/400 family pointers from p. 2-45 and SY44-3941-0 p. 2-A9xx-1. These family pointers are navigation aids, not exact IPL meanings. Those two manuals do not resolve C9002960; the additional Service Functions guide below does. The 2xx source is not evidence for original B-series applicability. Further work: inspect the V3 installation manual and additional device-specific URC tables; retain exact release/model scope and evidence. Do not import the private almanac or raw private traces.

## IPL status sequence

IBM SY44-0007-01, second edition September 1992, printed pp. 6-56–6-57 (PDF pp. 210–211), documents the CISC IPL sequence. Added 59 original summaries with the explicit V2R2M0 baseline scope. The edition states applicability to subsequent releases until superseded; exact applicability outside the baseline is not assumed by the ranking logic. C9002960 is the logon processing phase. V1R1 applicability is not established. Status codes alone do not identify a failure or recommend an IPL restart. The OCR-ambiguous C100 DOOS entry was deliberately omitted pending visual verification. The printed wording 'even monitors' for C9002B10 is noted rather than silently resolved.

The selected local PDF path is saved independently of automatic indexing. If its layout is unsupported or text extraction fails, Open reference PDF remains available while lookup uses the bundled catalog only. Choosing another PDF clears the previous index to avoid displaying stale results.

## Local reference library

Manage reference documents allows multiple PDFs, migrates the previous single path, and stores only paths in local settings. Recognized almanac tables retain structured lookup. Other PDFs with extractable text are indexed for literal full eight-digit A/B/C/D code mentions, including spaced forms, with physical PDF page numbers. These are navigation hints, not verified meanings; short unit-code tables, scanned pages and wildcard-only mentions are not automatically interpreted. Open PDF works independently of indexing. Remove only removes the registration; Reindex refreshes changed files. Indexes stay in memory and are rebuilt on restart. Filenames identify documents; rename files descriptively to include publication and title. No local PDF content is committed.
