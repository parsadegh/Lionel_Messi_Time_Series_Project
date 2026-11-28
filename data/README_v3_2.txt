MESSISTATS DATASET BUILDER 3.2.1 — DEBUGGED
=========================================

Original files are preserved in ../messi_dataset_builder_v3_2.
The CSVs in THIS folder are corrected, verified outputs.
Source credit: www.messistats.com.

Windows / PowerShell (from this folder):
  py -m pip install -r requirements_v3_2.txt
  py messi_dataset_builder_v3_2.py --validate-only
  py messi_dataset_builder_v3_2.py

Chrome runs headless. The installed Windows Chrome path is supported.
Use --browser-path /absolute/path/to/chrome to choose another executable.
Linux Chromium is detected automatically. If no system browser exists:
  py -m playwright install chromium

Fresh extraction is now the DEFAULT; --no-resume remains accepted.
Explicitly reuse existing indexed tables (potentially stale):
  py messi_dataset_builder_v3_2.py --resume
Contiguous indices do not establish freshness/completeness; the warning is
recorded in extraction_report_v3_2.json. Legacy headers are normalized.

Detail pages: default is still THREE matches, not full career coverage.
  py messi_dataset_builder_v3_2.py --details-limit 0
  py messi_dataset_builder_v3_2.py --details-limit -1
The second command fetches all available match details and can take time.
Legacy detail records are retried rather than trusted for saying True.

Fixes:
- Detail extraction stops at the semantic Messi totals section; it no longer
  climbs to the whole page searching for a table. Hidden carousel stats are read.
- Detail CSV has five structured values: minutes_played_source, goals, assists,
  assists_received, cards. detail_schema_version=2 marks corrected records.
- messi_section_tables_json=[] is intentional: this section has no table.
- Home/Away in assists are standardized to home_team/away_team.
- Absence MI means minutes_played_source, not event minute; it is zero here.
- Table codes are extracted explicitly, independent of stylesheet timing.
- Failed navigation cannot silently export the preceding page's table.
- Indices, row width and supported source filters are checked before export.
- Event joins report orphan IDs and conflicting match metadata accurately.
- CSV writes are atomic. Table/detail/integrity failures produce exit code 1.
- validate_dataset.py checks per-match goals/assists, event identities, annual
  and season totals, penalties/free kicks, IDs, dates, indices and detail stats.

Verification:
  py -m unittest -v test_builder
  py validate_dataset.py --output .
The bundle includes ../source_snapshots for offline browser tests; keep the
folder structure intact. 18 tests passed. Full main() ran in real Chromium
against captured HTTPS responses via ../run_snapshot_extraction.py. This replay
blocks external scripts/styles; it is not live-browser navigation or independent
sports fact checking. ../verify_sources.py independently compares source cells
using lxml; install ../requirements_verification.txt to rerun that script.

Data notes:
- Eight original tables agree with the source: 43,380 values/links checked.
- Counts: 1,184 matches, 937 goals, 428 assists, 600 received assists,
  150 penalty-page events, 336 absences, 23 season rows, 23 year rows.
- Penalties: 115 scored + 34 missed + 1 assisted penalty. The assisted penalty
  is neither a Messi goal nor a miss.
- 278 goal-type (what) values are blank in the SOURCE and are preserved.
- Source minutes remain unverified. No independent sports provider was used.
- Bundled details cover match IDs 1526, 1527, 1528 only.
- Future site updates may require selector changes.
