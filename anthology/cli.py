"""Command line: python -m anthology <command>."""

from __future__ import annotations

import argparse
import json
import logging
import sys
from pathlib import Path
from typing import Optional, Sequence

from . import admin, captions, claude, claude_code, coverage, db, discovery, export, reclassify, scoring, signals, wikidata
from .config import Settings, load_settings
from .exclusions import ExclusionList
from .httpclient import HttpClient, no_redirect_transport
from .media import build_sources, pipeline
from .media.rules import MediaRules


def make_client(settings: Settings) -> HttpClient:
    h = settings.http
    ua = h.full_user_agent()
    if ua == h.user_agent:
        logging.getLogger(__name__).warning(
            "no contact in the User-Agent; set [http] contact in config/settings.toml "
            "or ANTHOLOGY_CONTACT (Wikimedia asks for one)"
        )
    return HttpClient(
        ua,
        min_interval=h.min_interval_seconds,
        max_retries=h.max_retries,
        backoff_base=h.backoff_base_seconds,
        timeout=h.timeout_seconds,
    )


def clip_slices(slices: list[tuple[int, int]], lo: Optional[int], hi: Optional[int]) -> list[tuple[int, int]]:
    out = []
    for a, b in slices:
        a2 = max(a, lo) if lo is not None else a
        b2 = min(b, hi) if hi is not None else b
        if a2 < b2:
            out.append((a2, b2))
    return out


def write_report(settings: Settings, conn, run_id: int) -> Path:
    report = db.run_report(conn, run_id)
    settings.report_dir.mkdir(parents=True, exist_ok=True)
    path = settings.report_dir / f"run-{run_id}.json"
    path.write_text(json.dumps(report, ensure_ascii=False, indent=1))
    return path


def print_report_summary(report: dict) -> None:
    print(f"run {report['run_id']} ({report['channel']}): {report['status']}")
    for ch, data in report["channels"].items():
        c = data["counts"]
        print(f"  {ch}: {c['new']} new, {c['changed']} changed, {c['unchanged']} unchanged, {c['rejected']} rejected")
    if report["failed_slices"]:
        print(f"  failed slices: {', '.join(s['slice'] for s in report['failed_slices'])}")
    if report.get("unresolved"):
        print(f"  {len(report['unresolved'])} titles without a Wikidata item went to the review queue")


def write_coverage(settings: Settings, conn) -> None:
    path, report = coverage.write_coverage(conn, settings)
    missed = report["targets_missed"]
    print(f"coverage: {len(report['thin_cells'])} thin cells, {len(missed)} targets missed; {path}")


def run_media_command(args, settings: Settings, conn, media_dir: Path) -> int:
    rules = MediaRules.load(settings.config_dir / "media.toml")
    client = make_client(settings)
    try:
        r = pipeline.run_media(
            conn, build_sources(client), rules, settings.media, media_dir,
            limit=args.limit, tiers=args.tiers, redo=args.redo, refresh=args.refresh,
            dry_run=args.dry_run, progress=print,
        )
    except ValueError as exc:
        print(f"media: {exc}", file=sys.stderr)
        return 2
    if r.dry_run:
        for plan in r.plans:
            print(f"{plan.qid} {plan.title} (Tier {plan.tier}): would select {len(plan.selected)}")
            for item in plan.selected:
                print(f"  {item['file']} [{item['type']}, {item['license']}, {item['width']}x{item['height']}]")
            for reason, n in plan.rejected.items():
                print(f"  rejected {n}: {reason}")
        print(f"dry run: {r.processed} events, {r.selected} items would be selected, {r.failed} failed; "
              "nothing downloaded or stored (near-duplicates are only checked for files hashed earlier)")
    else:
        print(f"media: {r.processed} events, {r.selected} items selected, {r.downloads} downloads, "
              f"{r.failed} failed")
        write_coverage(settings, conn)
    return 1 if r.failed else 0


def run_media_override(args, conn, media_dir: Path) -> None:
    decision = {"approve": "approved", "reject": "rejected", "clear": None}[args.action]
    before = pipeline.override(conn, args.id, decision, media_dir)
    print(f"{args.action}: media {args.id} ({before['qid']}, {before['file']})")
    if decision == "approved":
        if before["rejected_reason"] and before["rejected_reason"] != db.OWNER_REJECTED:
            print(f"warning: the rules had rejected it: {before['rejected_reason']}")
        if not before["full_path"]:
            print("run `media` to download its files; it is exported once they are stored")
    else:
        print("run `media` to update this event's selection")


def make_claude_http(settings: Settings) -> HttpClient:
    h = settings.http
    return HttpClient(
        h.user_agent,  # the Wikimedia contact address is not sent to Anthropic
        min_interval=settings.captions.min_interval_seconds,
        max_retries=h.max_retries,
        backoff_base=h.backoff_base_seconds,
        timeout=h.timeout_seconds,
        transport=no_redirect_transport,
    )


def run_captions_command(args, settings: Settings, conn, key: Optional[str]) -> int:
    cfg = settings.captions
    if args.dry_run:
        drafter = None
    elif cfg.backend == "claude-code":
        drafter = claude_code.ClaudeCodeClient(
            cfg.claude_code_model, command=cfg.claude_code_command,
            timeout=cfg.claude_code_timeout_seconds, min_interval=cfg.min_interval_seconds,
            extra_args=cfg.claude_code_args,
        )
    else:
        drafter = claude.ClaudeClient(key, make_claude_http(settings), cfg.model, cfg.max_tokens)
    try:
        r = captions.run_captions(
            conn, make_client(settings), drafter, cfg,
            limit=args.limit, tiers=args.tiers, redo=args.redo, refresh=args.refresh,
            old_prompt=args.redo_old_prompt, dry_run=args.dry_run, progress=print,
        )
    except ValueError as exc:
        print(f"captions: {exc}", file=sys.stderr)
        return 2
    totals = db.token_totals(conn)
    if r.dry_run:
        print(f"dry run: {r.drafted} events would be drafted, {r.skipped} skipped (no article), "
              f"{r.kept} kept as the owner's, {r.failed} failed; no Claude API call, nothing stored")
        print(f"expected tokens: about {r.input_tokens:,} input and {r.output_tokens:,} output "
              "(a draft that needs a retry costs about twice as much)")
    else:
        print(f"captions: {r.drafted} drafted ({r.flagged} need a check), {r.skipped} skipped (no article), "
              f"{r.kept} kept as the owner's, {r.failed} failed")
        print(f"tokens this run: {r.input_tokens:,} input, {r.output_tokens:,} output")
        if r.stopped:
            print(f"stopped early: {r.stopped}")
            print("run `captions` again once your Claude usage limit resets; it carries on from here")
    print(f"tokens recorded so far: {totals['input_tokens']:,} input, {totals['output_tokens']:,} output "
          f"in {totals['calls']} calls")
    return 1 if r.failed else 0


def _parse_value(text: str):
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        return text


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(prog="anthology", description="Glyde Anthology event pipeline")
    parser.add_argument("--config", type=Path, help="config directory (default: ./config)")
    parser.add_argument("--db", type=Path, help="database path (overrides settings.toml)")
    parser.add_argument("--media-dir", type=Path, help="media folder (overrides settings.toml)")
    parser.add_argument("-v", "--verbose", action="store_true")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("sweep", help="D1: broad Wikidata sweep")
    p.add_argument("--fresh", action="store_true", help="start a new run instead of resuming an unfinished one")
    p.add_argument("--from", dest="from_year", type=int, help="only sweep from this astronomical year")
    p.add_argument("--to", dest="to_year", type=int, help="only sweep up to (not including) this year")

    for name, help_text in (
        ("timelines", "D2: events linked from timeline articles and year and century pages"),
        ("vital", "D3: Wikipedia Vital Articles (levels 4 and 5)"),
        ("seeds", "D4: curated seed lists from config/seeds.toml"),
    ):
        p = sub.add_parser(name, help=help_text)
        p.add_argument("--fresh", action="store_true", help="start a new run instead of resuming an unfinished one")

    p = sub.add_parser("coverage", help="write the coverage report (era x region, era x domain, targets)")
    p.add_argument("--out", type=Path, help="directory for coverage.json and coverage.md (default: report dir)")

    p = sub.add_parser("queue", help="list candidates that could not be resolved to a Wikidata item")
    p.add_argument("--resolved", action="store_true", help="show entries that have since resolved instead")

    p = sub.add_parser("signals", help="fetch page views and inbound links")
    p.add_argument("--force", action="store_true", help="refresh even recently updated events")
    p.add_argument("--limit", type=int)

    p = sub.add_parser("reclassify", help="re-apply exclusions, class mappings and regions to stored events")
    p.add_argument("--dry-run", action="store_true", help="report what would change and write nothing")
    p.add_argument("--refresh-countries", action="store_true",
                   help="look up countries again for events without a region whose earlier lookup found none")

    sub.add_parser("score", help="compute significance, tiers and status")

    p = sub.add_parser("export", help="write per-era JSON for the app")
    p.add_argument("--out", type=Path)
    p.add_argument("--include-unreviewed", action="store_true")

    p = sub.add_parser("backup", help="dump the whole database to one JSON file")
    p.add_argument("path", type=Path, nargs="?")

    p = sub.add_parser("report", help="show a run report")
    p.add_argument("--run", type=int, help="run id (default: latest)")

    p = sub.add_parser("override", help="manually set a field; automated runs never overwrite it")
    p.add_argument("qid")
    p.add_argument("field", help=f"one of {sorted(db.OVERRIDABLE | {'start', 'end'})}")
    p.add_argument("value", nargs="?", help="JSON value (e.g. 1, \"approved\", [\"Asia\"])")
    p.add_argument("--clear", action="store_true", help="remove the override instead")

    p = sub.add_parser("media", help="collect, select and download images from Wikimedia Commons")
    p.add_argument("--limit", type=int, help="process at most this many events")
    p.add_argument("--tiers", type=int, nargs="+", choices=(1, 2, 3), help="tiers to process (default: 1 2)")
    p.add_argument("--redo", nargs="+", metavar="QID", help="process these events again")
    p.add_argument("--refresh", action="store_true", help="process every eligible event again")
    p.add_argument("--dry-run", action="store_true",
                   help="report what would be selected; download and store nothing")

    p = sub.add_parser("media-report", help="summarize media: coverage by tier, types, licenses, rejections")
    p.add_argument("--event", metavar="QID", help="list one event's items with their IDs instead")

    p = sub.add_parser("media-override", help="approve or reject one media item; later runs keep the decision")
    p.add_argument("id", type=int, help="media item ID (see media-report --event)")
    p.add_argument("action", choices=("approve", "reject", "clear"))

    p = sub.add_parser("captions", help="draft summaries and captions with the Claude API")
    p.add_argument("--limit", type=int, help="process at most this many events")
    p.add_argument("--tiers", type=int, nargs="+", choices=(1, 2, 3), help="tiers to process (default: 1 2)")
    p.add_argument("--redo", nargs="+", metavar="QID", help="draft these events again")
    p.add_argument("--refresh", action="store_true", help="draft every eligible event again")
    p.add_argument("--redo-old-prompt", action="store_true",
                   help="redo only the drafts made with an older prompt version")
    p.add_argument("--dry-run", action="store_true",
                   help="fetch sources and estimate tokens; no Claude API call, nothing stored")

    sub.add_parser("captions-report", help="summarize drafted text and token use")

    p = sub.add_parser("admin", help="review events, text and media in a local web page")
    p.add_argument("--host", default=admin.DEFAULT_HOST,
                   help="address to listen on (default: %(default)s, this computer only)")
    p.add_argument("--port", type=int, default=admin.DEFAULT_PORT, help="port (default: %(default)s)")

    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO if args.verbose else logging.WARNING, format="%(levelname)s %(message)s")
    settings = load_settings(args.config)
    key = None
    if args.command == "captions" and not args.dry_run:
        if settings.captions.backend == "claude-code":
            problem = claude_code.check_installed(settings.captions.claude_code_command)
            if problem:
                print(f"captions: {problem}", file=sys.stderr)
                return 2
        elif settings.captions.backend == "api":
            try:
                key = claude.api_key()  # checked before any work
            except claude.KeyProblem as exc:
                print(f"captions: {exc}", file=sys.stderr)
                return 2
        else:
            print(f"captions: unknown [captions] backend {settings.captions.backend!r}; "
                  'use "api" or "claude-code"', file=sys.stderr)
            return 2
    conn = db.connect(args.db or settings.database)
    media_dir = args.media_dir or settings.media_dir

    if args.command == "admin":
        conn.close()  # the server opens its own connection for each request
        try:
            return admin.serve(settings, args.db or settings.database, media_dir, host=args.host, port=args.port)
        except OSError as exc:
            print(f"admin: cannot listen on {args.host}:{args.port}: {exc}", file=sys.stderr)
            return 2

    if args.command == "sweep":
        exclusions = ExclusionList.load(settings.config_dir / "exclusions.toml")
        slices = clip_slices(settings.sweep.slices, args.from_year, args.to_year)
        result = wikidata.sweep(
            conn, make_client(settings), settings, exclusions,
            resume=not args.fresh, slices=slices, progress=print,
        )
        path = write_report(settings, conn, result.run_id)
        print_report_summary(db.run_report(conn, result.run_id))
        print(f"report: {path}")
        write_coverage(settings, conn)
        return 1 if result.slices_failed else 0

    if args.command in ("timelines", "vital", "seeds"):
        exclusions = ExclusionList.load(settings.config_dir / "exclusions.toml")
        cfg = discovery.load_discovery_config(settings.config_dir)
        runner = {
            "timelines": discovery.run_timelines,
            "vital": discovery.run_vital,
            "seeds": discovery.run_seeds,
        }[args.command]
        result = runner(conn, make_client(settings), settings, exclusions, cfg,
                        resume=not args.fresh, progress=print)
        path = write_report(settings, conn, result.run_id)
        print_report_summary(db.run_report(conn, result.run_id))
        print(f"report: {path}")
        write_coverage(settings, conn)
        return 1 if result.sources_failed else 0

    if args.command == "coverage":
        path, report = coverage.write_coverage(conn, settings, args.out)
        print(coverage.render_markdown(report, settings))
        print(f"coverage report: {path}")
        return 0

    if args.command == "queue":
        rows = db.review_queue(conn, "resolved" if args.resolved else "open")
        for r in rows:
            print(f"{r['channel']}\t{r['source']}\t{r['title']}\t{r['reason']}")
        print(f"{len(rows)} {'resolved' if args.resolved else 'open'} entries")
        return 0

    if args.command == "signals":
        r = signals.enrich(conn, make_client(settings), settings, force=args.force, limit=args.limit, progress=print)
        print(f"signals: {r.updated} updated, {r.failed} failed")
        return 0

    if args.command == "reclassify":
        exclusions = ExclusionList.load(settings.config_dir / "exclusions.toml")
        r = reclassify.reclassify(conn, make_client(settings), settings, exclusions,
                                  dry_run=args.dry_run, refresh_countries=args.refresh_countries,
                                  progress=print)
        print(f"{'would change' if r.dry_run else 'changed'} {r.changed} of {r.events} events: "
              f"{r.excluded} newly excluded, {r.unexcluded} no longer excluded, "
              f"{r.kind_changed} kinds, {r.domain_changed} domains, {r.region_changed} regions; "
              f"{r.skipped_overrides} with manual overrides skipped; {r.requests} requests")
        for line in r.examples:
            print(f"  {line}")
        if not r.dry_run:
            print("run `score` to refresh tiers and statuses")
        return 0

    if args.command == "score":
        r = scoring.score_all(conn, settings.scoring)
        print(f"scored {r.scored} events; tiers {dict(sorted(r.tiers.items()))}; statuses {dict(r.statuses)}")
        write_coverage(settings, conn)
        return 0

    if args.command == "export":
        index = export.export_app(conn, args.out or settings.export_dir, include_unreviewed=args.include_unreviewed,
                                  media_dir=media_dir)
        print(f"exported {index['counts']['events']} events to {args.out or settings.export_dir}")
        return 0

    if args.command == "backup":
        path = args.path or settings.database.with_suffix(".backup.json")
        export.export_backup(conn, path)
        print(f"backup written to {path}")
        return 0

    if args.command == "report":
        run_id = args.run
        if run_id is None:
            row = conn.execute("SELECT MAX(id) AS id FROM runs").fetchone()
            if row["id"] is None:
                print("no runs yet")
                return 1
            run_id = row["id"]
        report = db.run_report(conn, run_id)
        print_report_summary(report)
        return 0

    if args.command == "override":
        if args.clear:
            db.clear_override(conn, args.qid, args.field)
        else:
            if args.value is None:
                parser.error("override needs a value (or --clear)")
            try:
                db.set_override(conn, args.qid, args.field, _parse_value(args.value))
            except ValueError as exc:
                parser.error(str(exc))
        conn.commit()
        print(f"{'cleared' if args.clear else 'set'} {args.field} on {args.qid}")
        return 0

    if args.command == "captions":
        return run_captions_command(args, settings, conn, key)

    if args.command == "captions-report":
        print(captions.render_report(captions.captions_report(conn)))
        return 0

    if args.command == "media":
        return run_media_command(args, settings, conn, media_dir)

    if args.command == "media-report":
        if args.event:
            for m in db.media_for(conn, args.event):
                detail = m["rejected_reason"] or ("low resolution" if m["low_resolution"] else "")
                print(f"{m['id']}\t{m['status']}\t{m['type']}\t{m['license']}\t{m['file']}\t{detail}")
        else:
            print(pipeline.render_report(pipeline.media_report(conn, settings.media)))
        return 0

    if args.command == "media-override":
        try:
            run_media_override(args, conn, media_dir)
        except ValueError as exc:
            parser.error(str(exc))
        return 0

    return 2


if __name__ == "__main__":
    sys.exit(main())
