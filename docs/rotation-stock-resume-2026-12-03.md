# Stock Drilldown resume checkpoint — 2026-12-03 UTC

Candidate only: do not deploy, activate the collector, or trade from this branch.
Based on draft PR #19 head `4f9d9989d0df84a272ad8b6c275b3dbf7547a37b`.

- The current Rotation Staging instance still serves `96f3000`, with auto-deploy off.
- Read-only PostgreSQL check: 21 ETF sessions (latest 2026-11-24); one stock session (2026-10-20). This does not identify the cause of the ETF lag. Public stock GET timed out during this check; Render log retrieval returned 503. Neither is evidence that the candidate itself failed.
- Candidate snapshot verifies top 5 per each of 14 funds (70 ETF-stock pairs, 59 distinct stock symbols), all dated 2026-12-01. State Street: official daily XLSX via existing refresh tool; SOXX: official iShares CSV, equity rows only; SMH: dated official VanEck holdings page and checked-in top-five extract, with issuer-reported total including non-equity. As-of dates remain distinct from observation timestamps. Historical SMH evidence was retained.
- At this checkpoint, the candidate snapshot passed the existing preflight; the same snapshot correctly failed as STALE_UNIVERSE eight days later. Local full suite: 174 passed, 22 skipped. The base PR's GitHub Actions results do not count as CI for this data commit. Freshness preflight is not a live publication or a market-data test.
- Before any separately authorized staging release: regenerate the snapshot if expired, inspect the existing Windows collector and ETF task read-only, confirm the matching current ETF baseline and matching client/server universe, and establish rollback/readiness evidence. Only then validate an actual signed IEX publication and subsequent scheduled stock cycle. Do not claim live restoration from this snapshot alone.
