# Glyde Anthology — Product Requirements

Nov 26, 2026 · Godfrey Majwega

## Overview and goals

The product is a scrollable, chronological timeline of every pivotal moment in human history, from the first stone tools to the present, across every domain and region. Each moment comes with high-quality, openly licensed images, artwork or short video, a summary, a detailed caption and links to learn more.

It has two parts:

1. **A data pipeline** that discovers pivotal events, collects media for each one, and stores everything with license and source information.
2. **A web app** that presents the events as a manual-scroll timeline.

**Goals**

- **Completeness:** cover all of human history and all areas of human activity, not a fixed list of event types.
- **Quality:** every event has at least one strong visual and an accurate, sourced caption.
- **Balance:** no region, era or domain is left out by accident; coverage is measured and gaps are visible.
- **Trust:** every fact links to a source, and every media item carries its license and attribution.
- **Repeatability:** the pipeline can be re-run to refresh data and add events without duplicating work.

**Non-goals for version 1:** user accounts, password protection, public hosting (the app runs locally until a domain is confirmed), monetization, and text in languages other than English.

## Users and use cases

The primary user is the owner, learning for themselves; secondary users are friends and students the owner shares it with.

| User | What they do | What they need |
| --- | --- | --- |
| Owner (learner and curator) | Scrolls through history, reviews and approves events and media, edits captions | Full coverage, an admin review screen, easy editing |
| Friends | Browse the timeline from a shared link | Fast loading, clear captions, no sign-in |
| Students (teaching) | Follow a lesson along a slice of the timeline | Filters by era, region and topic; content warnings; printable or projectable views |

**Key use cases**

1. Scroll the whole of history in order and stop on any moment for its summary, detailed caption and media.
2. Jump to an era, a year or a region.
3. Filter by domain, for example only science, or only art and culture.
4. Follow links to Wikipedia and primary sources to go deeper.
5. Share a link to a single event or to a filtered view, for a lesson or a conversation.

## Scope: what counts as a pivotal event

A moment is pivotal if it changed how large numbers of people lived, thought, governed, believed, made things or understood the world, and that change lasted. The test is impact, not type: a treaty, a vaccine, a novel, a crop and a migration can all qualify.

**Kinds of entries.** The timeline must hold all four, not only dated battles and treaties:

| Kind | Example | How it is dated |
| --- | --- | --- |
| Moment | Moon landing, fall of the Berlin Wall | A single date |
| Process or transition | Agricultural revolution, Industrial Revolution | A start and end range, often fuzzy |
| Creation or discovery | Printing press, theory of evolution, the *Iliad* | Date of invention, publication or discovery |
| Period or polity | Roman Empire, Song dynasty, Bronze Age | A span, shown as a background band |

**Domains.** Every event gets one primary domain and any number of secondary ones. The pipeline must actively look for events in each:

| Domain | Examples of what belongs here |
| --- | --- |
| Human origins and prehistory | Control of fire, cave art, migration out of Africa |
| Politics and government | Founding of states, constitutions, revolutions, independence |
| War and conflict | Wars, decisive battles, conquests |
| Science and discovery | Heliocentrism, germ theory, DNA structure |
| Technology and invention | Writing, the wheel, steam engine, internet |
| Medicine and health | Vaccination, anesthesia, pandemics |
| Religion and philosophy | Founding of religions, major schools of thought |
| Art, literature, music and architecture | Landmark works, styles and buildings |
| Economy, trade and work | Coinage, Silk Road, stock markets, crashes |
| Exploration and migration | Polynesian voyaging, transatlantic voyages, spaceflight |
| Society, rights and law | Abolition, suffrage, civil rights, legal codes |
| Communication and media | Alphabet, newspapers, radio, social media |
| Agriculture, food and daily life | Domestication of plants and animals, urbanization |
| Environment and disasters | Volcanic eruptions, famines, climate events |
| Sport, entertainment and culture | Ancient and modern Olympics, cinema |

**Regions and eras.** Coverage spans all inhabited continents and oceans, and all eras from about 3.3 million years ago (first stone tools) to the present. The pipeline must not let Europe and North America, or the last 200 years, dominate by default (see coverage targets in the last section).

**People layer.** Influential people are a separate layer, not events. Each person has a lifespan, roles, domains and regions, and links to the events they took part in, caused or created. People are found the same way as events (Wikidata, Wikipedia lists, curated lists), scored with the same signals, and ranked within their era and region. Individual acts, such as a famous speech or a discovery, stay events and link to the person.

## Event discovery

The pipeline must find events through several independent channels and merge them, instead of relying on a fixed list of event types. A fixed list misses most pivotal moments: on Wikidata the printing press is typed as a technology, *On the Origin of Species* as a book, and the agricultural revolution as a process, so none of them match "battle" or "treaty".

**Principle: include broadly, then exclude noise.** Any well-known item with a date is a candidate. Known noise (people, species, chemical elements, stars, sports seasons, minor elections) is filtered out by an exclusion list. This replaces the current inclusion list (`EVENT_CLASSES`).

**Discovery channels**

| # | Channel | What it finds | Why it matters |
| --- | --- | --- | --- |
| D1 | Wikidata broad sweep | Every item with a date property (point in time, start and end, inception, discovery or invention, publication) and high Wikipedia coverage, queried one century or millennium at a time to avoid timeouts | The widest net; catches inventions, works, disasters and states without naming their type |
| D2 | Wikipedia timelines and year pages | Events linked from "Timeline of …" articles (inventions, medicine, art, religion, each country and region) and from year and century pages | Editors have already judged these important; an event on many timelines is a strong signal |
| D3 | Wikipedia Vital Articles | The editor-curated lists of the most important topics (levels 4 and 5, about 10,000 and 50,000 articles), filtered to history, science, arts, religion and society | A ready-made, balanced importance list |
| D4 | Curated reference lists | Seed lists from teaching frameworks (for example world-history curricula and Big History), UNESCO World Heritage and Memory of the World, museum highlights | Brings in a teacher's view of what matters |
| D5 | Gap-filling sweeps | Extra queries by region, country, domain or Wikipedia category, run for cells the coverage report shows as thin | Corrects Western and modern bias |
| D6 | AI-assisted gap analysis | A language model proposes candidates for each era, region and domain cell; each must resolve to a real Wikipedia or Wikidata entry with a date before it is accepted | Finds what all lists missed, without trusting unverified output |
| D7 | Manual additions | The owner adds events by name or link from the admin screen | Final say on anything missing |

**Requirements**

| ID | Requirement | Priority |
| --- | --- | --- |
| ED-1 | Every candidate resolves to a Wikidata ID, used as the event's permanent key; candidates that cannot be resolved go to a review queue | Must |
| ED-2 | Each channel runs on its own and can be re-run without duplicating events | Must |
| ED-3 | Each event records which channels found it, used later in significance scoring | Must |
| ED-4 | The exclusion list is a config file the owner can edit, not code | Must |
| ED-5 | Dates handle BCE, ranges, and precision from day to millennium, plus deep-time values such as 3.3 million years ago | Must |
| ED-6 | Processes and periods are stored with start and end, so they can display as bands | Must |
| ED-7 | Large queries are split by time range and retried with backoff; one failed slice never stops the run | Must |
| ED-8 | Regions and domains are assigned automatically (from location, country and type data) and can be corrected by hand | Should |
| ED-9 | AI-proposed candidates are never published without a verified source match | Must |
| ED-10 | A run report lists new, changed and rejected candidates per channel | Should |

## Significance, deduplication and curation

Each event gets a significance score that combines several signals, then is ranked within its own era and region so that ancient and non-Western events are not crowded out by recent, well-documented ones.

**Signals**

- **Language coverage:** number of Wikipedia language editions with an article on it.
- **Reader interest:** long-term average Wikipedia page views (smoothed, so news spikes do not dominate).
- **Editorial judgment:** how many timelines, Vital Articles levels and curated lists include it (channels D2 to D4).
- **Connectedness:** number of Wikipedia articles that link to it.

Each signal is log-scaled and normalized to 0–1, then combined with weights the owner can tune:

```
S = w1·languages + w2·views + w3·lists + w4·links
```

The final rank uses S as a percentile within its era and region bucket, blended with the global S.

**Tiers** drive what the timeline shows at each zoom level:

| Tier | Target size | Shown when |
| --- | --- | --- |
| 1. Landmark | about 500 events | Always, including the zoomed-out view of all history |
| 2. Major | about 5,000 events | Zoomed to a millennium or century |
| 3. Notable | everything else that passes review | Zoomed to a decade or year, or when filtered |

**Deduplication and structure**

- Events are unique by Wikidata ID.
- Parent and child events are linked using Wikidata's "part of" data, so the Battle of Stalingrad nests under World War II rather than competing with it.
- When sources disagree on a date, the pipeline keeps the most precise sourced value and flags the conflict for review.

**Curation workflow.** Every event moves through these statuses: *candidate* → *auto-approved* (Tier 1 and 2 with complete data) or *needs review* → *approved* or *rejected*. The owner can override any tier, domain, date or caption, and the pipeline never overwrites a manual edit on a re-run.

## Media collection

For every approved event, the pipeline collects candidate images, artworks, maps, documents and short video clips from openly licensed sources, scores them, and keeps the best few. It does not scrape general websites or image search engines.

**Sources**

| Source | Best for |
| --- | --- |
| Wikimedia Commons | Broadest coverage: photos, paintings, maps, diagrams, some video |
| Library of Congress, US National Archives | Photographs, documents, newsreels |
| Smithsonian Open Access, The Met, Art Institute of Chicago, Rijksmuseum, Cleveland Museum of Art | High-resolution public-domain art and artifacts |
| Europeana | European archives and museums |
| Internet Archive | Public-domain film and newsreels for short clips |
| NASA Image and Video Library | Space-age events |
| Openverse | Creative Commons media across many sites |

**Requirements**

| ID | Requirement | Priority |
| --- | --- | --- |
| MC-1 | Store license, author, source URL and ready-to-display attribution text for every item | Must |
| MC-2 | Accept public domain, CC0, CC BY, CC BY-SA and CC BY-NC (personal and educational use); reject anything without a clear license | Must |
| MC-3 | Minimum 1200 px on the long side for images; lower allowed only when nothing better exists, and flagged | Must |
| MC-4 | Remove near-duplicates with perceptual hashing, keeping the highest resolution | Must |
| MC-5 | Score relevance to the event with an image-text model (such as CLIP) and drop low matches | Should |
| MC-6 | Record both the event date and the date the media was made, and label later depictions (for example "painted 1851, 75 years after the event") | Must |
| MC-7 | Classify each item: photograph, artwork, map, document, artifact, video | Must |
| MC-8 | Trim videos to clips of 60 seconds or less and transcode to MP4 (H.264) and WebM, with a poster frame | Should |
| MC-9 | Generate web sizes (thumbnail, medium, full) and store files in object storage | Must |
| MC-10 | Flag graphic or distressing media (war, atrocities, disasters) so the app can blur it | Must |
| MC-11 | Target 3 to 5 approved media items per Tier 1 event and at least 1 for every other event | Should |
| MC-12 | For prehistory with no direct imagery, prefer artifacts, sites and reconstructions, clearly labeled as such | Should |

## Summaries, captions and links

Each event carries these layers of text, all traceable to sources:

| Layer | Length | Content |
| --- | --- | --- |
| Title and date | One line | Name and display date, for example "Fall of Constantinople · 29 May 1453" |
| Summary | 1 to 2 sentences, under 40 words | What happened |
| Detailed caption | 120 to 250 words | Context, what happened, why it mattered, what it led to |
| Media caption | One line per item | What the image shows, when it was made, and its attribution |
| Learn more | 2 to 5 links | Wikipedia, plus primary sources, museum pages or archives where available |

**Requirements**

- **CT-1 (Must):** Drafts are generated from the event's Wikipedia article and Wikidata facts, and every caption keeps a link to the sources it was drafted from.
- **CT-2 (Must):** AI-drafted text is marked as a draft until the owner approves it, and never adds facts that are not in its sources.
- **CT-3 (Should):** Contested events (disputed dates, numbers or interpretations) say so plainly and present the main views.
- **CT-4 (Should):** Captions are written for a curious general reader, about secondary-school level, with no unexplained jargon.
- **CT-5 (Could):** Related events are linked (causes, consequences, same era), so a reader can follow a thread through the timeline.

## Timeline app

The app is a manual-scroll timeline: the reader scrolls through time at their own pace, with each event as a card carrying its media and text.

**Core experience**

- **Scroll through time:** vertical scroll on phones, vertical or horizontal on desktop; the current era and year stay visible at the edge.
- **Zoom:** from all of human history down to a single year. Tiers decide which events show at each level.
- **Uneven time scale:** deep prehistory is compressed so that 3 million years and the last 500 years are both usable. The scale is labeled so the compression is never hidden.
- **Period bands:** empires, dynasties and eras show as colored bands behind the events.
- **Event card:** lead image or clip, title, date, summary; tap or click to expand to the full caption, a media gallery with attributions, and learn-more links.
- **Filters:** by domain, region and kind, combinable; plus a search box.
- **Jump to:** a year, era or event by name.
- **Share:** every event and filtered view has its own link.
- **Content warnings:** flagged media is blurred until the reader chooses to view it, with a global setting to turn this off.

**People layer:** a toggle shows influential people as lifespan bars in their own lane beside the events. Opening a person shows their portrait, summary, caption and every linked event; opening an event lists the people involved.

**Teaching features (Should)**

- A presentation mode with large type, one event per screen, and keyboard navigation for projecting in class.
- Saved paths: an ordered list of events the owner picks for a lesson, shareable as a link.

**Accessibility and performance (Must)**

- Alt text on every image, captions on clips, keyboard navigation, readable contrast in light and dark themes.
- First screen loads in under 2 seconds on a typical connection; images and events load lazily as the reader scrolls.

## Data model and architecture

The pipeline writes to one database that the app reads from. Each stage can be re-run on its own.

```mermaid
flowchart LR
    subgraph Channels[Discovery channels]
        D1[D1 Wikidata broad sweep]
        D2[D2 Timelines and year pages]
        D3[D3 Vital Articles]
        D4[D4 Curated lists]
        D5[D5 Gap-filling sweeps]
        D6[D6 AI gap analysis]
        D7[D7 Manual additions]
    end
    Channels --> R[Resolve to Wikidata ID] --> M[Merge and dedupe] --> S[Score and assign tier] --> V[Owner review]
    V --> MC[Media collection] --> C[Captions drafted] --> DB[(Database)] --> APP[Timeline app]
    DB --> COV[Coverage report]
    COV -- gaps --> D5
    COV -- gaps --> D6
```

Every channel's candidates resolve to one Wikidata ID before scoring, and the coverage report sends thin areas back to the gap-filling channels.

**Core entities**

| Entity | Key fields |
| --- | --- |
| Event | Wikidata ID, title, kind, start and end (astronomical year, month, day, precision), display date, primary and secondary domains, regions, coordinates, parent event, significance score, tier, status |
| Person | Wikidata ID, name, birth and death dates (with precision), roles, domains, regions, portrait media, summary, detailed caption, significance score, tier, status |
| Person–event link | Person, event, role (participant, leader, creator, discoverer, cause) |
| Discovery record | Event or person, channel (D1–D7), source page or list, date found |
| Media | Event or person, type, source, original URL, stored file paths per size, width, height, date made, license, author, attribution text, relevance score, sensitive flag, status |
| Text | Event or person, summary, detailed caption (English), source links, draft or approved, last edited by |
| Link | Event or person, title, URL, kind (encyclopedia, primary source, museum, archive) |
| Period | Same date fields as Event, shown as a band; may be an Event of kind period |
| Path (teaching) | Name, ordered list of events, share link |

**Technology (suggested)**

- Pipeline: Python, async HTTP, SQLite during development and PostgreSQL later; Pillow, imagehash, open_clip and ffmpeg for media.
- Storage: object storage (for example Cloudflare R2 or Amazon S3) with a CDN in front.
- App: a static-first web front end that reads a JSON API or pre-built JSON files per era, so it can be hosted cheaply. For now it runs locally on the owner's computer with no password; it moves to its own domain once that is confirmed.
- Admin: a simple review screen for approving events, media and captions.

**Non-functional requirements**

| ID | Requirement |
| --- | --- |
| NF-1 | Respect every source's rate limits and terms; send a descriptive User-Agent with contact details |
| NF-2 | All runs are resumable: a crash mid-run continues from the last completed step |
| NF-3 | Manual edits are never overwritten by automated runs |
| NF-4 | Full refresh of events completes in under a day on one machine; media collection may run in batches over several days |
| NF-5 | The database can be exported to JSON for backup and for the app |
| NF-6 | Running locally costs nothing beyond the owner's computer; once hosted, cost stays under about US$20 a month at personal scale (storage plus hosting) |

## Coverage, milestones and risks

**Coverage report.** After every run the pipeline produces a grid of event counts by era × region and era × domain, with thin cells highlighted. Thin cells trigger gap-filling (channels D5 and D6). Starting targets, to tune once real data is in:

- Every inhabited continent has at least 8% of Tier 1 and 2 events.
- Events before 1500 CE make up at least 30% of Tier 1.
- Every domain in the scope table has at least 15 Tier 1 events.
- 95% of approved events have at least one approved media item; 100% of Tier 1 events do.

**Milestones**

1. **Event backbone:** broad Wikidata sweep (D1) with the exclusion list, significance scoring and tiers; export to JSON.
2. **Wider discovery:** timelines and year pages (D2), Vital Articles (D3), curated seed lists (D4), first coverage report.
3. **Media pipeline:** collectors for the sources above, quality and relevance scoring, licensing, storage.
4. **Captions:** drafted summaries and captions with source links; admin review screen.
5. **Timeline app v1 (local):** scroll, zoom, cards, filters, share links, content warnings.
6. **People layer:** discovery, scoring, media and captions for people; lifespan lane and person–event links in the app.
7. **Balance pass:** gap-filling (D5, D6) driven by the coverage report, plus manual additions.
8. **Teaching features:** presentation mode and saved paths.
9. **Hosting:** deploy to the confirmed domain.

**Risks**

| Risk | Effect | Mitigation |
| --- | --- | --- |
| Source bias toward Europe, North America and recent centuries | Lopsided timeline | Per-bucket ranking, coverage targets, gap-filling channels |
| Broad Wikidata queries time out | Missing events | Query by time slice, retry, smaller slices for dense centuries |
| Noise from the broad sweep (films, sports seasons, minor items) | Review workload | Editable exclusion list, score thresholds, auto-approve only complete Tier 1 and 2 |
| Wrong or missing licenses | Can't share safely | Reject unclear licenses; store attribution with every item |
| AI-drafted errors in captions | Misinformation in teaching | Source-bound drafting, draft status until approved |
| Little real imagery before photography | Weak visuals for early history | Artifacts, sites and later art, clearly labeled with their date |
| Distressing content | Unsuitable for some students | Sensitive flags and blur by default |

**Decisions**

- **People:** a separate people layer, linked to events (see Scope and Timeline app).
- **Size:** no cap; every event that passes review is included. Tiers decide what shows at each zoom level.
- **Language:** all captions and text are in English.
- **Hosting and access:** runs locally for now; moves to its own domain once confirmed. No password for now.

**Still open:** the domain name, and whether a password will be needed once the app is hosted.
