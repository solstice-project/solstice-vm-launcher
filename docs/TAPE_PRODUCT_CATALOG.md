# Historical tape product-name catalog

The scanner's `NAMES` dictionary in `solstice_tape_scan.py` maps full
seven-character product IDs to historically observed descriptions. The
catalog is deliberately incomplete. Names are descriptive metadata, not
evidence that a product is installed, complete, or restorable.

## Sources

- 5728 series: project tape-preservation records for individual COBOL/400,
  RPG/400 and OS/400 media.
- 5738 series: project history, including the November 17, 2026 V2R3M0
  Display Installed Licensed Programs listing (system S1000766), retrieved
  product-description rows; November 6–7 distribution-tape comparisons
  and TCP/IP installation records. The complete November 17 printout
  was not recovered in this catalog pass. Product-level descriptions
  omit option-specific qualifiers (e.g., SEU for PW1). The older names
  for SS1, TC1, CB1, RG1 and QU1 retain the previously used descriptions.
- 5763 series: `v3r1-dist.manifest.txt`, V3R1M0 distribution tape created
  November 7, 2026 by GO LICPGM option 40. The manifest explicitly records
  descriptions from DSPSFWRSC and GO LICPGM option 10 (LAN Server/400).
  All 27 product IDs in that manifest are represented. For PW1 the
  product-level description omits the base-option SEU qualifier. The
  CF1 description includes the historical 5738CF1 prefix as recorded
  by the manifest.

## Matching rules

Only exact full product IDs receive catalog names. A short file label can
inherit the name only if the scanner associates it with a unique full
ID on the same image; the report still labels that association as inferred.
Unresolved short labels and uncataloged IDs are left unnamed. In
particular, 5738ST1 (SAA Structured Query Language/400) and 5763ST1
(DB2/400 Query Manager and SQL Development Kit) must not be collapsed
into one suffix-based entry. Likewise, 5738RG1 is RPG/400 whereas
5763RG1 has ILE RPG/400 as its V3R1 base description.

Future catalog additions should record the full ID, source and observed
release, with option-specific descriptions kept separate from product
names. Do not use the catalog to infer that absent products are present,
or that a particular option or language component is complete.
