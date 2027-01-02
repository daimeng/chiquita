# Chiquita — Table Tennis Elo & Glicko Ratings

[![Daily WTT Match Update](https://github.com/daimeng/chiquita/actions/workflows/daily-update.yml/badge.svg)](https://github.com/daimeng/chiquita/actions/workflows/daily-update.yml)
[![Deploy GitHub Pages](https://github.com/daimeng/chiquita/actions/workflows/deploy-pages.yml/badge.svg)](https://github.com/daimeng/chiquita/actions/workflows/deploy-pages.yml)

**Live site:** [https://daimeng.github.io/chiquita/](https://daimeng.github.io/chiquita/)

## Why
Because official ITTF rankings reward volume and tournament tier more than actual head-to-head strength.

## What it does
- **Singles Ratings (Glicko-2):** Men's (`M`) and Women's (`W`) singles ratings with rating deviation (`RD`) filtering and monthly points-per-month (`ppm`) trend sparklines.
- **Doubles Ratings (Elo):** Independent Elo pools for Men's Doubles (`MD`), Women's Doubles (`WD`), and Mixed Doubles (`X`).
- **Historical Time Travel:** Scrub through every WTT & ITTF tournament since 2021 (`◀` / `▶` or Left/Right arrow keys) to view rankings, tournament match results, player rating graphs, and head-to-head records.
- **Client-Side Parquet + IndexedDB:** Match history is stored as compact `.parquet` files and cached locally in IndexedDB for fast reloads.

## Automated Data Pipeline
A daily GitHub Actions workflow ([daily-update.yml](.github/workflows/daily-update.yml)) keeps the site up to date automatically:

1. `python update-wtt-tournaments.py` — intercepts the live WTT events calendar and refreshes `data/wtt/tournamentsYYYY.json` and `data/tournaments_wtt.tsv`.
2. `python download-wtt-matches.py` — downloads completed tournament match JSONs into `data/wtt_matches/` (with a 24h UTC end-time buffer and live-match filtering).
3. `python validate-wtt-matches.py --only-invalid` — checks bracket progression links for missing or broken matches.
4. `python clean-wtt-matches.py` — cleans raw match JSONs into `data/wtt_cleaned/matches/*.tsv`.
5. `python extract-players.py` — extracts and deduplicates players into `data/wtt_cleaned/players.tsv`.
6. `python convert-data.py` — exports `src/players.json`, `src/tournaments.json`, and `public/matches/*.parquet`.
7. Builds with Vite (`npm run predeploy`) and deploys to GitHub Pages.

## Local Development
```bash
npm install
npm run dev
```

To build the production bundle locally:
```bash
npm run predeploy
```

## TODO
- Fix downloading of ITTF Team Championship matches, ATTU, and ETTU events.
- Restore regional championships in some form.
- Re-scrape historical tournaments flagged by `validate-wtt-matches.py`.
