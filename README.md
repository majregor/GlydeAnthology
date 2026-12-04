# Glyde Anthology

A scrollable, chronological timeline of the pivotal moments in human history,
from the first stone tools to the present. The full product requirements are
in [`prd.md`](prd.md).

## What's built so far

**Milestones 1 and 2 of 9: the event backbone and wider discovery.** This is a
command-line data pipeline that:

1. **Discovers events** through four channels: a sweep of Wikidata for
   well-known dated items, one time slice at a time (D1); articles linked from
   Wikipedia timelines and year and century pages (D2); Wikipedia Vital
   Articles, levels 4 and 5 (D3); and curated seed lists you edit (D4). Every
   candidate is resolved to a Wikidata ID. Titles without one go to a review
   queue.
2. **Filters noise** such as people, species, stars and sports seasons using an
   exclusion list you can edit.
3. **Sorts each event** into a kind (moment, process, creation or period), a
   domain (war, science, arts and so on) and one or more regions.
4. **Scores significance** from four signals: the number of Wikipedia language
   editions, page views, inclusion in editorial lists, and incoming links.
5. **Assigns tiers and a review status**, ranking each event within its era and
   region so ancient and non-Western history isn't crowded out.
6. **Exports JSON** for the future timeline app: one file per era plus an
   index.
7. **Reports coverage** after every run: event counts by era × region and
   era × domain, with thin cells flagged and the PRD's starting targets
   checked.

Everything is stored in a local SQLite database and keyed by Wikidata ID, so
re-running never creates duplicates, and your manual edits are never
overwritten.

### Not built yet

| Milestone | What it adds |
| --- | --- |
| 3. Media pipeline | Images, artwork and video with licenses and attribution |
| 4. Captions | Summaries, captions and source links; admin review screen |
| 5. Timeline app v1 | The web app: scroll, zoom, cards, filters, share links |
| 6–9 | People layer, balance pass, teaching features, hosting |

There is no web app yet. The `editorial lists` signal counts the timelines,
Vital Articles levels and seed lists (D2–D4) that include an event, so it stays
at zero until you run those channels. Gap-filling for thin coverage cells
(D5, D6) arrives in the balance-pass milestone.

## Requirements

- Python 3.11 or newer
- No third-party packages for the pipeline itself (standard library only)
- `pytest` to run the tests
- Internet access to Wikidata and Wikipedia for the real pipeline (the tests run
  offline)

## Setup

```bash
cd anthology
python3.12 -m venv .venv
source .venv/bin/activate
pip install pytest
```

If you use direnv, `.envrc` does this automatically. Run `direnv allow` after
any change to `.envrc`.

**Set your contact details before using the live pipeline.** Wikimedia asks
every client to identify itself with a contact address. Either set
`contact = "you@example.com"` under `[http]` in `config/settings.toml`, or:

```bash
export ANTHOLOGY_CONTACT="you@example.com"
```

Without it the pipeline still runs, but prints a warning and risks being
rate-limited or blocked.

## Running the pipeline

Every command is `python3 -m anthology <command>`. Run them in this order:

```bash
python3 -m anthology sweep      # 1. find events on Wikidata (slow: many queries)
python3 -m anthology timelines  # 2. D2: timeline articles, century and year pages
python3 -m anthology vital      #    D3: Vital Articles
python3 -m anthology seeds      #    D4: curated seed lists
python3 -m anthology signals    # 3. fetch page views and incoming links from Wikipedia
python3 -m anthology score      # 4. compute significance, tiers and status
python3 -m anthology coverage   # 5. show the coverage report
python3 -m anthology export     # 6. write JSON for the app to ./export/
```

To try it on a small slice first, for example the 15th century:

```bash
python3 -m anthology sweep --from 1400 --to 1500
```

### Commands

| Command | What it does | Useful options |
| --- | --- | --- |
| `sweep` | Searches Wikidata slice by slice, applies the exclusion list and stores candidates. Resumes an unfinished run by default and only repeats the slices that didn't finish. Exits with code 1 if any slice failed. | `--fresh` start a new run; `--from YEAR` / `--to YEAR` limit the range |
| `timelines` | D2: reads the timeline articles and the "Events" sections of century and year pages listed in `discovery.toml`, resolves every linked article to a Wikidata item, applies the exclusion list and stores candidates. A page that fails is recorded and the run carries on. Resumes an unfinished run by default. Exits with code 1 if any page failed. | `--fresh` start a new run |
| `vital` | D3: the same for the Vital Articles pages listed in `discovery.toml`. | `--fresh` |
| `seeds` | D4: the same for the curated lists in `seeds.toml`. | `--fresh` |
| `coverage` | Prints and writes the coverage report: counts by era × region and era × domain, thin cells and targets. Every discovery run and `score` also writes it. | `--out DIR` |
| `queue` | Lists candidates whose titles have no Wikidata item (the review queue). | `--resolved` shows entries that resolved on a later run |
| `signals` | Fetches median monthly page views and incoming-link counts from English Wikipedia. Skips events refreshed recently. | `--force` refresh everything; `--limit N` |
| `reclassify` | Re-applies the exclusion list, `classes.toml` mappings and the region rules to events already in the database, using each class's "subclass of" chain from Wikidata, so a rule on "city" also covers every kind of city. Fills in a missing region from where Wikidata says the event happened: its country, country of origin, jurisdiction or location. Events placed nowhere (no country and no coordinates), such as religions, sports and most inventions, get the `Global` region. Skips excluded events and events with manual overrides. The hierarchy and country lookups are cached in the database, so a second run makes no network requests. Run `score` afterwards to refresh tiers and statuses. | `--dry-run` reports what would change and writes nothing; `--refresh-countries` looks up again events whose earlier country lookup found nothing |
| `score` | Combines the signals into a score, ranks events, and assigns tiers and statuses. | |
| `export` | Writes `index.json` and `eras/<era>.json`. By default only approved events are exported. | `--out DIR`; `--include-unreviewed` |
| `report` | Prints what a run found: new, changed, unchanged and rejected events, plus failed slices. | `--run ID` (default: latest) |
| `backup` | Dumps the whole database, including your edits, to one JSON file. | `[path]` (default: `data/anthology.backup.json`) |
| `override` | Sets a field by hand. Later runs never overwrite it. | `--clear` removes the override |

Global options go before the command: `--config DIR`, `--db PATH`, and
`-v` for detailed logging.

**Years are astronomical:** 1 BCE is `0`, 44 BCE is `-43`, and 3.3 million years
ago is `-3300000`. Use these numbers with `--from`, `--to` and date overrides.
Display text such as "44 BCE" is generated automatically.

### Editing events by hand

```bash
python3 -m anthology override Q12544 status '"approved"'
python3 -m anthology override Q12544 tier 1
python3 -m anthology override Q12544 regions '["Europe", "Asia"]'
python3 -m anthology override Q12544 tier --clear
```

Values are JSON, so text needs quotes inside the shell quotes. Fields you can
override: `title`, `kind`, `start_year`, `start_month`, `start_day`,
`start_precision`, the matching `end_*` fields, `display_date`,
`primary_domain`, `secondary_domains`, `regions`, `parent_qid`, `tier` and
`status`.

## How events are scored and reviewed

- **Score** = 0.4 × languages + 0.3 × page views + 0.2 × editorial lists +
  0.1 × incoming links. Each signal is log-scaled to 0–1.
- **Rank** blends the event's percentile within its era and region (50%) with
  its overall score (50%).
- **Tiers:** the top 500 events are Tier 1, the next 5,000 are Tier 2, and the
  rest are Tier 3. Tiers will decide what the app shows at each zoom level.
- **Status:**
  - `auto_approved`: Tier 1 or 2, with a title, kind, date, domain and region,
    and no date conflict.
  - `needs_review`: everything else that passed the exclusion list.
  - `rejected`: matched the exclusion list.
  - `approved`: set by you with `override`.

All weights and tier sizes can be changed in `config/settings.toml`.

## Configuration

All settings are in `config/` and take effect on the next run. You don't need to
change any code.

| File | What it controls |
| --- | --- |
| `settings.toml` | File locations, Wikimedia contact and request pacing, the sweep's time slices and minimum popularity, page-view window, scoring weights and tier sizes, and coverage thresholds and targets |
| `discovery.toml` | D2 timeline pages and the century and year ranges, D3 Vital Articles pages, and title patterns to skip (dates, other lists) |
| `seeds.toml` | D4 curated lists: article titles, Wikidata IDs or reference pages whose links are candidates |
| `exclusions.toml` | What the sweep and `reclassify` drop. `[[class]]` entries exclude a Wikidata class and its subclasses (places, organizations, year pages, sports leagues). `[[keep]]` entries protect an event: if any of its classes descends from a keep class (occurrence, creative work, historical country, religion, built structure and so on), it stays even if another class is excluded. A `[[class]]` with `always = true` is excluded even when a keep class applies. Title patterns drop items by name |
| `classes.toml` | The domain list, continent-to-region and country-to-region mappings, the `global_region` name (`""` turns it off), and which Wikidata classes (and their subclasses, via `reclassify`) map to which kind and domain |

**Time slices.** If a century times out on Wikidata, add a narrower slice block
for it in `settings.toml`. A slice that keeps failing is automatically split in
half, retried, and recorded as failed if it still doesn't work. The rest of the
run carries on.

**Check the Wikidata IDs.** The class IDs in `exclusions.toml` and `classes.toml`
haven't been checked against live Wikidata yet. Spot-check them at
`https://www.wikidata.org/wiki/<QID>`. The same goes for the page titles in
`discovery.toml` and `seeds.toml`. A missing page shows up as a failed source
in the run report.

## Output

| Path | Contents |
| --- | --- |
| `data/anthology.db` | The SQLite database: events, where each was found, manual overrides, runs and slices, and the review queue |
| `data/reports/run-<id>.json` | One report per discovery run, including titles sent to the review queue |
| `data/reports/coverage.json`, `coverage.md` | The latest coverage report |
| `export/index.json` | Eras with event counts, long-running periods, and totals by tier, domain and region |
| `export/eras/<era>.json` | The events in each era |

The eras are Paleolithic, Neolithic, Ancient, Medieval, Early modern, Modern
and Contemporary. Each exported event includes its Wikidata ID, title,
description, kind, start and end dates with precision, display date, domains,
regions, coordinates, parent event, tier, status, score and links to Wikipedia
and Wikidata.

`data/` and `export/` are ignored by git. Use `backup` to keep a copy of your
edits.

## Project layout

```
anthology/
  cli.py          command-line entry point
  wikidata.py     D1 sweep: SPARQL queries, time slices, retry and split
  discovery.py    D2-D4: timelines, year pages, Vital Articles, seed lists
  wikipedia.py    Wikipedia page links and title-to-Wikidata resolution
  coverage.py     coverage grids, thin cells and targets
  signals.py      Wikipedia page views and incoming links
  scoring.py      score, rank, tiers and status
  db.py           SQLite schema, upserts that respect overrides, run tracking
  dates.py        BCE and deep-time dates, precision, display text, eras
  exclusions.py   loads the exclusion list
  hierarchy.py    cached Wikidata class hierarchy and country lookups
  reclassify.py   re-applies exclusions, classes and regions to stored events
  export.py       per-era JSON export and full backup
  httpclient.py   rate-limited HTTP with retry and backoff
  config.py       loads the TOML files in config/
config/           editable settings (see Configuration)
tests/            offline tests using fake Wikidata and Wikipedia services
prd.md            full product requirements
```

## Tests

```bash
python3 -m pytest -q
```

The tests run offline against a fake Wikidata service in
`tests/fake_wikidata.py` and a fake Wikipedia in `tests/fake_wikipedia.py`.
They cover dates, the exclusion list, storage and overrides, scoring and tiers,
the sweep's retry, split and resume behaviour, the D2–D4 channels and review
queue, the coverage report, and the export and command line.

## Building the next milestones

This project is built with Loki, one milestone per run. Point each run at a
single milestone and say that the existing code should be extended, not
rebuilt:

```bash
loki start "Build Milestone 2 from prd.md ... Milestone 1 is already built in anthology/; extend it, don't restructure it."
```

## License

See [`LICENSE`](LICENSE).
