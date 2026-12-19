# Milestone 4b: the admin review screen

The full requirements are in prd.md: see the Owner in "Users and use cases",
"Significance, deduplication and curation", "Summaries, captions and links",
"Media collection" and the Admin line under "Technology (suggested)".
Milestones 1 to 4a are built and merged in anthology/. The owner's database
now holds about 27,700 kept events, about 7,300 selected media items and a
drafted summary and caption for all 5,454 Tier 1 and 2 events, all waiting
for review. Build the review screen on top of this; do not restructure
discovery, scoring, media, captions or the export.

This is one connected change: the server, the pages and the actions all
depend on the same database functions, so build it as a single unit of work
rather than as separate parallel pieces.

## What to build

Add an `admin` command that starts a small local web server and prints its
address, for example http://127.0.0.1:8765, for the owner to open in a
browser. Use only the Python standard library for the server and plain
server-rendered HTML with a little vanilla JavaScript, so no new dependency
or build step is needed. It binds to 127.0.0.1 by default and only listens
elsewhere when the owner passes a host option, and then it prints a warning
that the screen has no password. Pages must work in a current desktop
browser, stay readable at narrow widths, and load quickly with thousands of
events: lists are paginated and images use the stored thumbnails.

The home page is a dashboard of the work waiting: events by status and tier,
captions by status, drafts that need a check, contested drafts, events with
no selected media, media waiting for a decision, open review-queue titles,
and the latest coverage report's missed targets. Each count links to the
list of those items.

The event list can be filtered by tier, status, era, domain, region, kind,
caption status, "needs a check", contested, "no media" and "no region", can
be searched by title or Wikidata ID, and is sorted by rank by default. Each
row shows the thumbnail of the lead image, title, display date, tier,
status, primary domain, regions and small badges for caption and media
state. Filters live in the address, so a filtered list can be bookmarked and
the browser's back button works.

The event page shows everything about one event and lets the owner act on
it. The facts section shows the title, display date, kind, domains,
regions, tier, status and parent event with links to Wikipedia and Wikidata,
and lets the owner change any of the fields that `override` can change
today, through the same database function, so the change is stored as a
manual override and later pipeline runs never overwrite it (NF-3). Fields
that are overridden are marked, and an override can be cleared. Approve and
reject buttons set the event's status the same way. The text section shows
the summary and caption with their word counts against the limits, the
"needs a check" reason, the contested flag, the credit line and the source
links, and lets the owner edit the summary and caption, change the contested
flag and approve the text, using the existing edit_text function, so the
text becomes the owner's and is never redrafted. The media section shows
each media item's thumbnail, type, date made and depiction label, license,
author, attribution, one-line caption, resolution, sensitive flag and status,
with buttons to approve or reject the item through the existing media
override function, to edit its one-line caption through the existing
function for that, and to open the full-size file. Rejected and unselected
candidates are listed underneath, collapsed, so the owner can promote one.
The learn-more links are listed. Every change shows what was saved, and
returns the owner to the same place on the page.

Reviewing thousands of events must be fast. The event page has "previous"
and "next" links that follow the list the owner came from, and keyboard
shortcuts for approve-and-next (event and text together), reject, next and
previous, shown on the page. The list offers a bulk action to approve the
events and texts currently selected on the page, after a confirmation that
says how many will change; there is no "approve everything" without a
filter.

A review-queue page lists the open titles that discovery could not match to
a Wikidata item (the existing review_queue table), with each title's source
page, and lets the owner mark a title as resolved or dismissed. Adding new
events by hand (channel D7) is out of scope here.

Every page escapes all text that comes from the database, Wikipedia,
Wikidata or Commons, because titles, descriptions and captions are written
by other people. Pages that change anything accept only POST requests that
carry a token created when the server starts and are checked to come from
the same origin, so another website open in the browser cannot make changes.
Media files are served read-only from the media folder, and a request for
any path outside it is refused. The server never runs the pipeline: no
sweep, media or captions work starts from the screen.

Document the command, its options and the keyboard shortcuts in README.md.

## Rules and acceptance

Do not read, run commands against, or modify data/, export/ or media/: they
hold the owner's real pipeline data. Use a temporary database (--db) and a
temporary media folder for any manual checks. Do not change the export
format. Tests must run offline: start the server on a free port, or call
its request handler directly, against a temporary database seeded with a
few events, texts, media items and review-queue titles, with small test
images.

The work is done when the tests show all of the following. The dashboard
counts match the seeded data and link to the matching lists. Filtering by
tier, status, "needs a check", contested and "no media", and searching by
title and by Wikidata ID, return the right events, and filters survive in
the address. Changing an event's domain or region on its page stores a
manual override that a following reclassify and score run leaves in place,
and clearing it removes it. Approving an event sets its status to approved
and survives a following score run. Editing a caption stores it as the
owner's text, and a following captions run with refresh does not redraft
it; approving the text marks it approved and clears its "needs a check"
reason. Rejecting a selected media item and approving a rejected candidate
are stored as media overrides that a following media run with refresh
keeps, and an edited media caption survives that run too. Approve-and-next
moves to the next event of the filtered list. The bulk action changes
exactly the chosen events after confirmation. A review-queue title can be
resolved and dismissed. A title containing a script tag is shown as text,
not run. A POST without the token, or from another origin, is refused and
changes nothing. A request for a media path outside the media folder is
refused. The server binds to 127.0.0.1 by default. All existing tests still
pass.
