# Glyde Anthology

A scrollable, chronological timeline of the pivotal moments in human history,
from the first stone tools to the present. The full product requirements are
in [`prd.md`](prd.md).

## What's built so far

**Milestones 1 and 2 of 9, plus the first parts of 3 and 4: the event backbone,
wider discovery, images from Wikimedia Commons and drafted text.** This is a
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
8. **Collects images** from Wikimedia Commons with license and attribution,
   keeps the best few per event and stores them in three web sizes (see
   [Media](#media)).
9. **Drafts a summary and caption** for each event with the Claude API, from its
   Wikipedia article and stored facts, and builds media captions and learn-more
   links (see [Captions](#captions)).
10. **Has a review screen**, a local web page for checking and correcting
    events, text and media (see [Review screen](#review-screen)).

Everything is stored in a local SQLite database and keyed by Wikidata ID, so
re-running never creates duplicates, and your manual edits are never
overwritten.

### Not built yet

| Milestone | What it adds |
| --- | --- |
| 3b. More media sources | Library of Congress, museums, Europeana, NASA, Openverse |
| 3c. Relevance and video | Image-text relevance scoring and short video clips |
| 5. Timeline app v1 | The web app: scroll, zoom, cards, filters, share links |
| 6–9 | People layer, balance pass, teaching features, hosting |

There is no web app yet. The `editorial lists` signal counts the timelines,
Vital Articles levels and seed lists (D2–D4) that include an event, so it stays
at zero until you run those channels. Gap-filling for thin coverage cells
(D5, D6) arrives in the balance-pass milestone.

## Requirements

- Python 3.11 or newer
- `Pillow` and `imagehash`, used by the `media` command (declared in
  `pyproject.toml`)
- `pytest` to run the tests
- Internet access to Wikidata and Wikipedia for the real pipeline (the tests run
  offline)
- For the `captions` command: Claude Code (`claude`) signed in with your Claude subscription (the default), or an Anthropic API key in `ANTHROPIC_API_KEY` with `backend = "api"`

## Setup

```bash
cd anthology
python3.12 -m venv .venv
source .venv/bin/activate
pip install -e '.[test]'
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
python3 -m anthology media      # 5. collect images (slow: many requests and downloads)
python3 -m anthology captions   # 6. draft summaries and captions (needs an API key; try a few first)
python3 -m anthology coverage   # 7. show the coverage report
python3 -m anthology export     # 8. write JSON for the app to ./export/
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
| `queue` | Lists candidates whose titles have no Wikidata item (the review queue). | `--resolved` shows entries that resolved on a later run or that you marked resolved |
| `signals` | Fetches median monthly page views and incoming-link counts from English Wikipedia. Skips events refreshed recently. | `--force` refresh everything; `--limit N` |
| `reclassify` | Re-applies the exclusion list, `classes.toml` mappings and the region rules to events already in the database, using each class's "subclass of" chain from Wikidata, so a rule on "city" also covers every kind of city. Fills in a missing region from where Wikidata says the event happened: its country, country of origin, jurisdiction or location. Events placed nowhere (no country and no coordinates), such as religions, sports and most inventions, get the `Global` region. Skips excluded events and events with manual overrides. The hierarchy and country lookups are cached in the database, so a second run makes no network requests. Run `score` afterwards to refresh tiers and statuses. | `--dry-run` reports what would change and writes nothing; `--refresh-countries` looks up again events whose earlier country lookup found nothing |
| `score` | Combines the signals into a score, ranks events, and assigns tiers and statuses. | |
| `media` | Collects images from Wikimedia Commons for events not done yet (see [Media](#media)). Each event is saved as it finishes, so a stopped run resumes; failed events are recorded and tried again next time. Exits with code 1 if any event failed. | `--limit N`; `--tiers 1 2 3`; `--redo QID ...` process these events again; `--refresh` process every eligible event again; `--dry-run` report what would be selected without downloading or storing anything |
| `media-report` | Events with and without media by tier, selected items by type and license, rejections by reason, sensitive counts and failed events. | `--event QID` lists that event's items with their IDs |
| `media-override` | `ID approve`, `ID reject` or `ID clear`: your decision on one media item. Later runs never overwrite it. | |
| `captions` | Drafts a summary and caption for events not done yet, and stores their learn-more links and media captions (see [Captions](#captions)). Each event is saved as it finishes, so a stopped run resumes; failed events are recorded and tried again next time. Exits with code 1 if any event failed, and 2 if the backend is not ready (no `claude` command, or no `ANTHROPIC_API_KEY` with the API backend). Stops early, without counting a failure, when the Claude subscription's usage limit is reached; run it again later to carry on. | `--limit N`; `--tiers 1 2 3`; `--redo QID ...` draft these events again; `--refresh` draft every eligible event again; `--redo-old-prompt` redo drafts from an older prompt version; `--dry-run` fetch the articles and estimate tokens without calling the Claude API or storing anything |
| `captions-report` | Events with a draft, approved, needing a check, contested, skipped for lack of an article or failed, and total tokens used. | |
| `export` | Writes `index.json` and `eras/<era>.json`. By default only approved events are exported. | `--out DIR`; `--include-unreviewed` |
| `report` | Prints what a run found: new, changed, unchanged and rejected events, plus failed slices. | `--run ID` (default: latest) |
| `backup` | Dumps the whole database, including your edits, to one JSON file. | `[path]` (default: `data/anthology.backup.json`) |
| `override` | Sets a field by hand. Later runs never overwrite it. | `--clear` removes the override |
| `admin` | Starts the [review screen](#review-screen) and prints its address. | `--port N` (default: 8765); `--host ADDRESS` (default: `127.0.0.1`, this computer only) |

Global options go before the command: `--config DIR`, `--db PATH`,
`--media-dir DIR`, and `-v` for detailed logging.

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

## Review screen

```bash
python3 -m anthology admin              # prints the address to open
python3 -m anthology admin --port 9000
```

Stop it with Ctrl+C. It never runs the pipeline. It listens on this computer
only; `--host` makes it listen elsewhere and prints a warning, because **the
screen has no password**: anyone who can reach it can read and change your
data. Open it by IP address, `localhost` or this computer's name; other host
names are refused.

- **Dashboard:** events by status and tier, captions by status, drafts that
  need a check, contested drafts, events with no selected media, media waiting
  for a decision (selected items you have neither approved nor rejected), open
  review-queue titles and the missed targets of the latest coverage report.
  Each links to its list. Events dropped by the exclusion list are not shown.
- **Events:** filter by tier, status, era, domain, region, kind, caption
  status, "needs a check", contested, "no media" and "no region", or search by
  title or Wikidata ID. Sorted by rank (or date or title), 50 to a page. The
  filters are in the address, so a list can be bookmarked. Tick events to
  approve them and their texts together; a confirmation says how many will
  change.
- **Event page:** change the fields `override` can change (and clear
  overrides), approve or reject the event, edit and approve the summary and
  caption, approve or reject media and edit media captions. Changes are stored
  as yours, so later runs keep them. A cleared override keeps its value until a
  later run sets that field again. As with `media-override`, rejecting an item
  deletes its files, and an approved item without files is downloaded on the
  next `media` run. Candidates that are not selected have no stored thumbnail,
  only a link to the source.
- **Review queue:** mark a title resolved or dismissed. It then stays closed,
  even when a later discovery run meets it again.

Keyboard shortcuts on the event page (not while typing in a field). "Next" and
"previous" follow the list you came from.

| Key | Action |
| --- | --- |
| `a` | Approve the event and its text (including your unsaved text edits), then go to the next one |
| `r` | Reject the event |
| `n` | Next event |
| `p` | Previous event |

## Media

```bash
python3 -m anthology media --dry-run --limit 5   # see what would be chosen
python3 -m anthology media                       # collect for Tier 1 and 2
python3 -m anthology media-report
python3 -m anthology media-report --event Q12544 # item IDs
python3 -m anthology media-override 42 reject
```

By default `media` handles Tier 1 and 2 events that are `auto_approved`,
`approved` or `needs_review`.

- **Candidates**, most trusted first: the Wikidata image (P18), the locator or
  detail map (P242), the English Wikipedia article's lead image and other
  images, and files in the Commons category (P373). At most 25 per event.
  Video and audio are skipped.
- **Rejected**, with the reason recorded: anything that is not public domain,
  CC0, CC BY, CC BY-SA, CC BY-NC or CC BY-NC-SA (so any ND license, GFDL only,
  fair use and unstated licenses are refused); non-image files such as PDF;
  icons, logos, flags, coats of arms, signatures and tiny files (SVG and GIF
  count as icons unless they are maps or the event's own main image, from
  Wikidata P18 or the article's lead image); images under 1200 px, unless the
  event has nothing larger (then kept and flagged as low resolution); and
  near-duplicates of a larger image. SVGs are drawings that Commons renders at
  any size, so they are never too small, and a non-map SVG is typed as a
  document.
- **Each kept item** is typed as photograph, artwork, map, document or artifact,
  dated where Commons says when it was made, and labeled when that is well after
  the event ("painted 1851, 75 years after the event"). Before 3000 BCE,
  artifacts, archaeological sites and reconstructions are preferred and labeled.
- **Sensitive** items (war, massacre, disaster and similar events, or files
  categorized as showing dead bodies, wounds, executions or atrocities) are
  flagged so the app can blur them.
- **Selected:** up to 5 per Tier 1 event and 1 for every other event, ranked by
  source, resolution, a date near the event and variety of type.
- **Your decisions:** `reject` deletes the item's files at once. An approved
  item without files is downloaded, and a rejected item's place is filled, on
  the next `media` run.
- **Dry run:** it cannot compare pictures it has not downloaded before, so it may
  list near-duplicates that a real run would drop.

**Storage and disk use.** Files go to `media/<event ID>/` (`media_dir` in
`settings.toml`) as JPEGs of 320, 800 and 1600 px on the long side, made from
Commons' resized copies; originals are never downloaded. Git ignores `media/`;
if you move the folder inside the repository, ignore the new one too. A selected
item takes roughly 0.5 MB for all three sizes, so 500 Tier 1 events with 5 items
and 5,000 others with 1 come to about 7,500 items, or roughly 4 GB. This is an
estimate, not a measurement. At one request per second a full first run takes
more than a day; it can be stopped and restarted.

## Captions

`captions` drafts with Claude in one of two ways, set by `backend` under
`[captions]` in `config/settings.toml`:

- `backend = "claude-code"` (the default) runs the Claude Code tool (`claude`)
  once per call, signed in with your Claude subscription. Nothing extra is
  paid, but your plan's usage limits apply: when a limit is reached the run
  stops, and running `captions` again later carries on from the same event.
  `ANTHROPIC_API_KEY` is removed from the tool's environment, because when it
  is set Claude Code bills the API instead of the subscription. Choose the
  model with `claude_code_model` (`haiku`, `sonnet` or `opus`).
- `backend = "api"` uses the Anthropic API, paid per token. Set your key in the
  shell for that command only, never in a config file or `.envrc`:
  `ANTHROPIC_API_KEY="your key" python3 -m anthology captions`.

Run a small trial first:

```bash
python3 -m anthology captions --dry-run --limit 5   # no API call; expected tokens
python3 -m anthology captions --limit 5             # draft five events
python3 -m anthology captions-report                # flags and tokens used
```

Read the five drafts (they are in `export/` after `export`, or in the `texts`
table), and multiply the token totals by your model's price to estimate a full
run. Then run `python3 -m anthology captions` without `--limit`.

By default it handles Tier 1 and 2 events that are `auto_approved`, `approved`
or `needs_review`.

- **Text:** a summary of one or two sentences under 40 words, and a caption of
  120 to 250 words. The model is told to use only the English Wikipedia article
  (the lead and first sections) and the stored title, kind, date, domains,
  regions and parent event, and to say when something is disputed.
- **Checks:** the length limits, and every year and number in the draft must
  appear in those sources. A failing draft is retried once; if it fails again
  it is stored with a "needs check" reason. The checks cannot tell whether other
  statements are true, so read drafts before relying on them.
- **Your edits:** every draft has status `draft`. Text marked as edited or
  approved by you is never overwritten. Edit and approve text on the
  [review screen](#review-screen).
- **Credit:** Wikipedia text is CC BY-SA, so each caption has a credit line
  naming and linking the article revision it was based on.
- **Media captions:** one line from the file's Commons description, its
  depiction label and its attribution. No AI is used.
- **Learn more:** Wikipedia, Wikidata and up to three of the item's "described
  at URL" (P973) pages from museums, archives, libraries, universities,
  government sites and the sites listed in `settings.toml`. Other sites are
  left out.

**Settings** are under `[captions]` in `config/settings.toml`: `model`,
`max_tokens`, `min_interval_seconds` (pause between API requests),
`max_source_chars` (article text sent per event), `tiers`, `statuses`, and the
trusted site lists `museum_sites`, `archive_sites`, `encyclopedia_sites` and
`primary_source_sites`. Rate-limit and overload answers are retried with
backoff, using the `[http]` retry settings. The prompt version is
`PROMPT_VERSION` in `anthology/captions.py`; raise it when you change the prompt.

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
  - `approved`: set by you with `override` or on the review screen.

All weights and tier sizes can be changed in `config/settings.toml`.

## Configuration

All settings are in `config/` and take effect on the next run. You don't need to
change any code.

| File | What it controls |
| --- | --- |
| `settings.toml` | File locations, Wikimedia contact and request pacing, the sweep's time slices and minimum popularity, page-view window, scoring weights and tier sizes, coverage thresholds and targets, and under `[media]` which tiers and statuses get media, the candidate cap and batch size, minimum resolution, items kept per event, stored sizes and JPEG quality, duplicate and later-depiction thresholds and ranking weights, and under `[captions]` the Claude model and limits (see [Captions](#captions)) |
| `media.toml` | Keyword lists for media: decorative files, type detection, prehistoric artifacts, sites and reconstructions, and sensitive events and file categories |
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
| `data/anthology.db` | The SQLite database: events, where each was found, manual overrides, runs and slices, the review queue, media items, your media decisions and per-event media progress, and drafted text, learn-more links, per-event caption progress and API token use |
| `data/reports/run-<id>.json` | One report per discovery run, including titles sent to the review queue |
| `data/reports/coverage.json`, `coverage.md` | The latest coverage report |
| `media/<event ID>/` | Downloaded images in three sizes |
| `export/index.json` | Eras with event counts, long-running periods, and totals by tier, domain and region |
| `export/eras/<era>.json` | The events in each era |

The eras are Paleolithic, Neolithic, Ancient, Medieval, Early modern, Modern
and Contemporary. Each exported event includes its Wikidata ID, title,
description, kind, start and end dates with precision, display date, domains,
regions, coordinates, parent event, tier, status, score and links to Wikipedia
and Wikidata, followed by up to three external learn-more links once `captions`
has run. It also has `summary`, `caption`, `text_status` (`draft` or
`approved`), `contested`, `needs_check` (the reason, or null), `credit` and
`sources`; these are empty until the event has text.

Each event also has a `media` list (empty when it has none) of selected and
approved items: `type`, `files` (`thumbnail`, `medium` and `full` paths relative
to the export folder), `width` and `height` of the original, `date_made`,
`depiction_label`, `license`, `license_url`, `author`, `attribution`,
`source_url`, `sensitive` and `caption` (one line). The export does not copy the images, so publish the
media folder along with it.

`data/`, `export/` and `media/` are ignored by git. Use `backup` to keep a copy of your
edits. It does not include the image files.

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
  media/          image collection: commons.py (source), rules.py, pipeline.py
  captions.py     drafting, checks, learn-more links and media captions
  claude.py       Anthropic Messages API client
  hierarchy.py    cached Wikidata class hierarchy and country lookups
  reclassify.py   re-applies exclusions, classes and regions to stored events
  export.py       per-era JSON export and full backup
  admin.py        the review screen: local web server and pages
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
`tests/fake_wikidata.py`, a fake Wikipedia in `tests/fake_wikipedia.py`, a
fake Commons in `tests/fake_commons.py` and, for captions, a fake Claude API in
`tests/fake_captions.py`.
They cover dates, the exclusion list, storage and overrides, scoring and tiers,
the sweep's retry, split and resume behaviour, the D2–D4 channels and review
queue, the coverage report, media collection, captions, the review screen, and
the export and command line.

## Building the next milestones

This project is built with Loki, one milestone per run. Point each run at a
single milestone and say that the existing code should be extended, not
rebuilt:

```bash
loki start "Build Milestone 2 from prd.md ... Milestone 1 is already built in anthology/; extend it, don't restructure it."
```

## License

See [`LICENSE`](LICENSE).
