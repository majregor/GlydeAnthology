# Milestone 4a: drafted summaries and captions

The full requirements are in prd.md: see "Summaries, captions and links"
(CT-1 to CT-5) and the Text and Link entities under "Data model and
architecture". Milestones 1 to 3a are built and merged in anthology/. Extend
them; do not restructure discovery, scoring, media or the existing export.
The admin review screen is Milestone 4b and is out of scope here, but store
everything so that screen can show, edit and approve it.

This is one connected change: the text table, the drafting step, the media
captions and the export all depend on each other, so build it as a single
unit of work rather than as separate parallel pieces.

## What to build

Every eligible event gets a short summary of one or two sentences and under
40 words saying what happened, and a detailed caption of 120 to 250 words
giving context, what happened, why it mattered and what it led to, written
for a curious general reader at about secondary-school level with no
unexplained jargon (CT-4). Eligible means Tier 1 and Tier 2 events whose
status is auto_approved, approved or needs_review, the same set the media
step uses, with a command-line option for other tiers later.

Drafts are written by the Claude API from the event's sources only (CT-1).
For each event, fetch the plain text of its English Wikipedia article (the
lead and the first sections, capped at a configurable length) together with
the revision ID, and combine it with the facts the database already holds:
title, kind, display date, domains, regions and the parent event. Send these
to the model with instructions to use only facts found in the sources and
never add any (CT-2), to say plainly when dates, numbers or interpretations
are disputed and give the main views (CT-3), and to answer in a fixed JSON
shape holding the summary, the caption and whether the event is contested.
Check every answer before storing it: the word limits must hold, and every
year and number in the draft must appear in the source text or the stored
facts. A draft that fails a check is retried once with the problem
explained; if it fails again it is stored with a "needs check" flag and the
reason, never silently dropped. Events with no English Wikipedia article are
skipped and listed in the report.

Call the Anthropic Messages API over HTTPS with the standard library, as the
rest of the pipeline does, so no new dependency is needed. Read the API key
only from the ANTHROPIC_API_KEY environment variable; never write it to
config, logs, the database or the repository, and stop with a clear message
when it is missing. The model name, maximum tokens, request pacing and the
source text cap go in config/settings.toml, with a fast, inexpensive Claude
model as the default and a prompt version number stored with every draft so
drafts from an older prompt can be found and redone. Handle rate limits and
overload answers with backoff, as the HTTP client already does for
Wikimedia. Record the input and output tokens of every call, and have both
the dry run and the report print the token totals, so the owner can estimate
the cost before a full run.

Store text in a new table following the PRD's Text entity: the event, the
summary, the caption, the contested flag, the source links it was drafted
from (the Wikipedia article URL with its revision, and the Wikidata item),
the status (draft or approved), any "needs check" reason, the model, the
prompt version, token counts, who last edited it (the pipeline or the owner)
and timestamps. Text the owner has edited or approved is never overwritten
by a later run (NF-3); text in draft can be redone with an option. Because
the drafts are based on Wikipedia text, which is CC BY-SA, every caption
carries a credit line naming and linking the article it was based on.

Each selected media item also gets a one-line media caption, built without
AI from what is already stored: a short description from its Commons
metadata, cleaned of markup and trimmed, then the depiction label where
there is one (such as "painted 1851, 75 years after the event"), then the
attribution. The learn-more list for each event holds two to five links:
Wikipedia and Wikidata as today, plus up to three trustworthy external pages
from the item's "described at URL" (P973) statements, preferring museums,
archives, libraries and universities, each stored with its kind
(encyclopedia, primary source, museum or archive).

Add a `captions` command that works like `media`: it processes eligible
events not done yet and is resumable after a crash (NF-2), with options to
limit the number of events, choose tiers, redo specific events, redo all
drafts made with an older prompt version, and a dry run that fetches the
sources and reports how many events would be drafted and the expected token
use without calling the Claude API. One event's failure never stops the run.
Add a short captions report: events with a draft, approved, flagged as
needing a check or contested, events skipped for lack of an article, and
token totals.

The app export gains, on each event, the summary, the caption, its status
and contested flag, the credit line and its source links, and on each media
item its one-line caption; the learn-more links replace or extend the
existing links list without removing fields. All changes to the export are
additions: existing fields keep their names and meaning. Document the
command, the settings and the API key requirement in README.md, including
how to run a small trial first.

## Rules and acceptance

Do not read, run commands against, or modify data/, export/ or media/: they
hold the owner's real pipeline data. Use a temporary database (--db) for any
manual checks. Never call the real Claude API or put a real key anywhere:
tests and manual checks use a fake API that answers like the real one. Tests
must run offline, with fake Wikipedia, Wikidata and Claude API responses.

The work is done when the tests show all of the following. For a fake event
with an article, a valid answer is stored as a draft with the summary under
40 words, the caption between 120 and 250 words, the article's URL and
revision and the Wikidata item as sources, the credit line, the model,
prompt version and token counts. An answer that is too long, or that
contains a year or number not in the sources, is retried once with the
problem stated, and when the retry also fails it is stored flagged as
needing a check with the reason. A contested answer sets the contested
flag. An event without an English article is skipped and reported. Running
`captions` twice drafts nothing the second time; text edited or approved by
the owner survives a redo; drafts with an older prompt version can be redone
by option. With no ANTHROPIC_API_KEY set the command stops with a clear
message before any work, and the key never appears in the database, logs or
output. The dry run makes no Claude API call and reports the expected token
use. One event whose API call fails is recorded and the run carries on.
Media captions combine description, depiction label and attribution;
learn-more lists hold two to five links with kinds. The export includes the
new text fields and media captions while the existing export tests still
pass, and all existing tests still pass.
