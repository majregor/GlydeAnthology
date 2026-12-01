# Milestone 2b: clean the event data before Milestone 3

The full requirements are in prd.md (see "Scope: what counts as a pivotal
event", "Event discovery" and "Significance, deduplication and curation").
Milestones 1 and 2 are built and merged in anthology/. Extend them; do not
restructure the D1 sweep or the D2-D4 channels.

## The problem (measured on the owner's real database)

- 70,808 events, but only 394 are auto_approved. 4,815 of the 5,500 Tier 1
  and 2 events have no primary_domain, and 1,589 have no region.
- Tier 1 is dominated by things that are not events: countries, cities,
  companies, clubs. The top 25 by rank include United States, India, France,
  London and New York City. World War II has no domain.
- The exclusion list rejected only 2 items. It matches an item's direct
  "instance of" (P31) classes exactly, and lists 16 classes. config/classes.toml
  maps only 36 classes to a kind or domain. The stored events use 9,683
  distinct classes, so hand-listing classes cannot keep up.
- The most common classes among events with no domain (total, Tier 1/2):
  Q1093829 city of the US (4250, 195), Q18340514 "events in a specific year or
  time period" such as "2018 in film" (2640, 0), Q1549591 big city (1606, 483),
  Q577 year (1584, 4), Q515 city (1285, 246), Q476028 association football club
  (1239, 138), Q62049 county seat (1213, 166), Q4830453 business (1163, 146),
  Q47018478 month of a year such as "December 2006" (1159, 0), Q484170 commune
  of France (1046), Q7930989 city or town (1007), Q29964144 year BC (970),
  Q43229 organization (860), Q15127012 town in the US (847), Q215380 musical
  group (761), Q494721 city of Japan (744), Q3184121 municipality of Brazil
  (615), Q891723 public company (590), Q7278 political party (590), Q6881511
  enterprise (569), Q3186692 calendar year (446), Q3957 town (438), Q163740
  nonprofit organization (408), Q486972 human settlement (372), Q2488 galaxy
  type (363), Q39911 decade (311), Q26132862 Olympic sporting event (316).
  Countries in Tier 1 have Q6256 country and Q3624078 sovereign state.
  These labels came from a quick read of the data: confirm each QID on
  Wikidata before relying on it.

## What to build

1. Class hierarchy. For each distinct class used by stored events, fetch its
   superclasses (P279, transitively) from Wikidata once and cache them in the
   database, so later runs only fetch new classes. Batch the queries, respect
   the existing polite HTTP client and its rate limit, and make it resumable.

2. Exclusions by ancestor. Extend config/exclusions.toml so a [[class]] entry
   can exclude a class and everything below it (for example `subclasses =
   true`). Add a `[[keep]]` list of classes that are never excluded even when
   an ancestor is, so real events survive. Use it to exclude, as "context
   entities, not events": settlements and administrative areas (cities, towns,
   communes, counties), present-day countries and sovereign states,
   businesses and companies, sports clubs and teams, musical groups and
   orchestras, political parties and other organizations, year, decade,
   month and "X in Y" overview pages, and astronomical objects. Keep
   historical states, empires and dynasties (for example the Ottoman Empire)
   as kind = "period". Keep real dated events such as disasters, wars,
   battles, treaties, discoveries, inventions, revolutions and works, even
   when an organization or place is involved.

3. Domain and kind by ancestor. Extend config/classes.toml so a mapping on a
   class applies to its subclasses too, with the closest mapped ancestor
   winning. Add mappings so that most remaining Tier 1 and 2 events get a
   kind and primary_domain. Cover every domain in the [domains] table,
   including the ones with no Tier 1 events today: science, technology,
   economy, exploration, society, communication, agriculture, environment
   and culture. World wars, wars, battles and similar must map to war.

4. Regions. When an event has no continent, derive it from its country
   (P17) and, failing that, from its coordinates. Store the result the same
   way regions are stored now.

5. A `reclassify` command (`python3 -m anthology reclassify`) that re-applies
   the exclusion list and the domain, kind and region rules to every event
   already in the database, using the cached hierarchy, without re-running
   the D1-D4 sweeps. It must respect manual overrides, record why each event
   was excluded (excluded_reason), report how many events changed in each
   way, and support `--dry-run`, which reports the same counts without
   writing anything. Excluded events stay in the database and can be brought
   back with an override.

6. Apply the same rules to new candidates found by sweep, timelines, vital
   and seeds, so the noise does not come back.

7. Update README.md: the new command, the new exclusions.toml and
   classes.toml options, and the order to run things after a change to
   either file.

## Rules

- Do not read, run commands against, or modify data/ or export/. They hold
  the owner's real pipeline data. Use a temporary database (--db) for any
  manual checks.
- Keep the export JSON format backward compatible: new fields may be added,
  but existing fields must not be renamed or removed.
- Tests must run offline with fake Wikidata responses.

## Acceptance

- With a fake hierarchy, a city (via city -> human settlement), a company, a
  football club, a year page, a present-day country and a galaxy are
  excluded, while a battle, a war, an air disaster, an empire and an
  invention are kept with the right kind and domain.
- A class in [[keep]] is kept even when an ancestor is excluded.
- `reclassify` changes nothing for events with manual overrides, and running
  it twice gives the same result as running it once.
- `reclassify --dry-run` writes nothing.
- The hierarchy cache means a second `reclassify` makes no network requests
  for classes already fetched.
- An event with a country but no continent gets the country's region.
- The existing tests still pass.
