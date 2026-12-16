# European league coverage audit

The independent research workflow evaluates 22 European divisions advertised in the [Football-Data.co.uk season archive](https://www.football-data.co.uk/data.php), from 2015/16 by default. It records downloaded seasons, CSV hashes, missing or rejected seasons, usable rows and per-division paired Brier, log loss and accuracy. An unavailable source is not evidence that the league lacks matches. Failed divisions do not cancel the others.

The fit uses only earlier matches, excluding the previous UTC date as well as same-day results. The fixed, per-division learned attack/defence model is evaluated on the latest 30 eligible fixture dates against the existing research v1 implementation and league result frequencies. The reported counts include omissions. This is a retrospective experiment, not evidence that the website now uses the candidate. It neither publishes models nor spends the match API's request quota.

`python -m research.league_coverage --division D1` runs one league; omit the filter for the complete registry. GitHub artifacts are separate by division. The proposed isolated workflow is manual or weekly after merge, using cached season files and refreshing the current season.

## Live-source coverage and historical overlap

On December 16, 2026 the application's football-data.org catalogue returned 13 competitions. The historical workflow can investigate the European season CSV counterparts ELC/E1, PL/E0, FL1/F1, BL1/D1, SA/I1, DED/N1, PPL/P1 and PD/SP1. A mapping is not a confirmation that a specific season or live fixture is reachable, nor that source team IDs are interchangeable. Keep source/live verification and provider quotas separate from historical fitting.

BSA requires the separate [worldwide CSV format](https://www.football-data.co.uk/all_new_data.php), which is not imported here. CL, EC, CLI and WC are not trained as regular seasonal divisions. The historical division code EC refers to the English National League, not football-data.org's European Championship. No provider claim is made for paid seasons or additional live leagues. A follow-up should verify the accessible live catalogue and cached results by provider, then validate the worldwide schema and competition-specific rules before extending production evaluation.
