# Milestone 3a: media from Wikimedia Commons

The full requirements are in prd.md: see "Media collection" (MC-1 to MC-12)
and the Media entity under "Data model and architecture". Milestones 1 and 2
are built and merged in anthology/. Extend them; do not restructure the
discovery, scoring or export code.

This is one connected change. The storage, the collector, the selection and
the export all depend on the same new media table, so build it as a single
unit of work rather than as separate parallel pieces.

## Scope of this run

Collect still images for events from **Wikimedia Commons only**. Other
sources (Library of Congress, museums, Europeana, NASA, Openverse) come in
Milestone 3b, and image-text relevance scoring (CLIP, MC-5) and video clips
(MC-8) come in Milestone 3c. Design the collector so another source can be
added later as one more module, without changing the storage, selection or
export code.

Collect for Tier 1 and Tier 2 events whose status is auto_approved, approved
or needs_review (about 5,500 events in the owner's database). About 1,000 of
them have the region "Global" and many have no coordinates; that is expected.
A command-line option should allow other tiers later.

## What to build

The pipeline gets a media table that follows the PRD's Media entity: the
event's Wikidata ID, type, source ("commons"), source page URL, original file
URL, stored file paths for each size, width and height of the original, date
the media was made and its precision, license name and URL, author,
ready-to-display attribution text (MC-1), the reason a candidate was
rejected, a sensitive flag, a quality score, and a status. Media status is
candidate, selected or rejected, and a manual decision by the owner is never
overwritten by a later run, in the same way manual event overrides work
today. Re-running must not duplicate media: key items by source and file.

Candidates for an event come from, in order of trust: the Wikidata item's
image (P18), its locator or detail map (P242), the lead image and other
images of its English Wikipedia article, and files in its Commons category
(P373). Cap the number of candidates fetched per event (configurable,
default 25), and batch API calls where the APIs allow it. Use the existing
polite HTTP client, User-Agent and rate limit. Read each file's metadata
with the Commons imageinfo API and its extmetadata (license short name and
URL, artist, credit, date taken or created, categories, description, size,
MIME type).

A candidate is rejected, with the reason recorded, when its license is not
public domain, CC0, CC BY, CC BY-SA or CC BY-NC of any version, or is
unclear (MC-2); when it is smaller than 1200 px on the long side, unless
nothing better exists for that event, in which case it is kept and flagged
as low resolution (MC-3); when it is a near-duplicate of a higher-resolution
item for the same event, found with a perceptual hash (MC-4); and when it is
an icon, logo, flag, coat of arms, signature or other small decorative file
(by size, MIME type, file name and categories; keep the list editable in
config). Video and audio files are skipped in this run.

Each kept item is classified as photograph, artwork, map, document or
artifact (MC-7) from its categories, file name, metadata and where it came
from (P242 means map). Its date made is parsed from the metadata, and when
it was made well after the event the item gets a label such as "painted
1851, 75 years after the event" (MC-6). For events before 3000 BCE,
artifacts, sites and reconstructions are preferred and labeled as such
(MC-12). Items are flagged as sensitive (MC-10) when the event is war,
genocide, massacre, terrorism, disaster or similar, or when the file's
categories mention dead bodies, wounds, executions or atrocities; keep the
category keywords in config so the owner can extend them.

Selection keeps the best items per event: 3 to 5 for Tier 1 and at least 1
for every other event (MC-11). Without CLIP yet, rank by the source's trust
order above, resolution, whether the image is dated near the event, and
variety of type (for example one map and one artwork rather than five
similar photos). Leave room for 3c to add a relevance score into the ranking.

Selected items are downloaded through Commons' own resized thumbnail URLs,
never the full original files (some are huge TIFFs), and stored locally in
a media folder that git ignores, in three web sizes (MC-9): thumbnail,
medium and full. Defaults: 320, 800 and 1600 px on the long side, JPEG, all
configurable. The media folder's location goes in config/settings.toml next
to the other paths. Object storage is out of scope; it comes with hosting.
Rejected and unselected candidates keep their metadata but no files.

Add a `media` command: it processes eligible events that have not been done
yet (resumable after a crash, as the sweep is), with options to limit the
number of events, choose tiers, redo specific events or refresh everything,
and a dry run that fetches metadata and reports what would be selected
without downloading. One event's failure never stops the run. Add a short
media report: events with and without selected media by tier, items by type
and license, rejections by reason, and sensitive counts. Also add a way for
the owner to reject or approve a single media item by its ID.

The app export gains a `media` list on each event (a new field; existing
fields stay unchanged): type, file paths of each size relative to the
export, width, height, date made, depiction label, license, license URL,
author, attribution text, source URL and the sensitive flag. Only selected
or owner-approved items are exported. The coverage report's media target
("95% of approved events and every Tier 1 event have approved media"),
currently shown as not measured, is now measured.

Pillow and imagehash become the project's first runtime dependencies:
declare them in pyproject.toml under dependencies. Document the new
command, config options and storage folder in README.md, including a rough
disk estimate.

## Rules and acceptance

Do not read, run commands against, or modify data/ or export/, or the new
media folder: they hold the owner's real pipeline data. Use a temporary
database (--db) and a temporary media folder for any manual checks. Keep the
export JSON format backward compatible: new fields may be added, but existing
fields must not be renamed or removed. Tests must run offline, with fake
Wikidata, Wikipedia and Commons API responses and small test images
generated with Pillow.

The work is done when the tests show all of the following. For a fake event
with a P18 image, a map (P242), article images and a Commons category, the
right candidates are fetched, and the best ones are selected and stored in
three sizes with full license and attribution text. A file with no clear
license, or one that is not accepted (such as "fair use" or GFDL only), is
rejected with that reason; a 900 px image is rejected when a larger one
exists, and kept with a low-resolution flag when it is the only one. Of two
near-identical images at different sizes, only the larger is kept. A
painting dated 1851 for an event in 1776 is labeled "painted 1851, 75 years
after the event", a P242 map is classified as a map, and a war event's media
is flagged as sensitive. Running `media` twice adds no duplicate media and
downloads nothing the second time, and an owner's reject or approve survives
a refresh. An event whose API call fails is recorded and the run carries on.
The dry run downloads no files. The export includes the selected media with
attribution, the coverage report measures the media target, and all
existing tests, including the export tests, still pass.
