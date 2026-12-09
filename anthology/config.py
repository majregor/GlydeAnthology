"""Load the owner-editable TOML configuration in config/."""

from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_CONFIG_DIR = REPO_ROOT / "config"

KINDS = ("moment", "process", "creation", "period")


@dataclass
class HttpSettings:
    user_agent: str = "GlydeAnthology/0.1 (personal history timeline)"
    contact: str = ""
    min_interval_seconds: float = 1.0
    max_retries: int = 4
    backoff_base_seconds: float = 2.0
    timeout_seconds: float = 70.0

    def full_user_agent(self) -> str:
        contact = os.environ.get("ANTHOLOGY_CONTACT") or self.contact
        if not contact:
            return self.user_agent
        if self.user_agent.endswith(")"):
            return f"{self.user_agent[:-1]}; {contact})"
        return f"{self.user_agent} ({contact})"


@dataclass
class SweepSettings:
    min_sitelinks: int = 30
    detail_batch_size: int = 50
    min_slice_years: int = 1
    slices: list[tuple[int, int]] = field(default_factory=list)


@dataclass
class ScoringSettings:
    w_languages: float = 0.4
    w_views: float = 0.3
    w_lists: float = 0.2
    w_links: float = 0.1
    bucket_weight: float = 0.5
    tier1_size: int = 500
    tier2_size: int = 5000


@dataclass
class SignalSettings:
    pageview_months: int = 24
    refresh_after_days: int = 30


@dataclass
class CoverageSettings:
    # A grid cell with fewer events than this is flagged as thin.
    thin_cell_min: int = 5
    # Every inhabited continent's share of Tier 1 and 2 events.
    min_region_share_tier12: float = 0.08
    # Share of Tier 1 events that start before `early_before_year`.
    min_early_share_tier1: float = 0.30
    early_before_year: int = 1500
    # Tier 1 events every domain should have.
    min_domain_tier1: int = 15
    # Regions that do not count as inhabited continents for the share target.
    uninhabited_regions: list[str] = field(default_factory=lambda: ["Antarctica"])
    min_media_share: float = 0.95     # approved events that need approved media


@dataclass
class ClassInfo:
    kind: str | None = None
    domain: str | None = None
    label: str = ""


@dataclass
class MediaSettings:
    tiers: list[int] = field(default_factory=lambda: [1, 2])
    statuses: list[str] = field(default_factory=lambda: ["auto_approved", "approved", "needs_review"])
    max_candidates: int = 25
    batch_size: int = 20
    min_long_side: int = 1200
    keep_tier1: int = 5
    keep_other: int = 1
    thumbnail_size: int = 320
    medium_size: int = 800
    full_size: int = 1600
    jpeg_quality: int = 85
    duplicate_distance: int = 6
    later_after_years: int = 10
    weight_trust: float = 1.0
    weight_resolution: float = 0.3
    weight_near_date: float = 0.3
    weight_relevance: float = 1.0
    variety_penalty: float = 0.35

    def sizes(self) -> dict[str, int]:
        return {"thumbnail": self.thumbnail_size, "medium": self.medium_size, "full": self.full_size}


@dataclass
class CaptionSettings:
    # "api": the Anthropic API with ANTHROPIC_API_KEY (paid per token).
    # "claude-code": the Claude Code command-line tool on the owner's
    # subscription, within its usage limits.
    backend: str = "api"
    model: str = "claude-haiku-5-5"
    claude_code_command: str = "claude"
    claude_code_model: str = "haiku"
    claude_code_timeout_seconds: float = 300
    claude_code_args: list[str] = field(default_factory=list)
    max_tokens: int = 1024
    min_interval_seconds: float = 1.0
    max_source_chars: int = 12000
    tiers: list[int] = field(default_factory=lambda: [1, 2])
    statuses: list[str] = field(default_factory=lambda: ["auto_approved", "approved", "needs_review"])
    # Sites trusted for learn-more links on top of museum, archive, library,
    # university and government addresses, which are recognized by name.
    museum_sites: list[str] = field(default_factory=list)
    archive_sites: list[str] = field(default_factory=list)
    encyclopedia_sites: list[str] = field(default_factory=list)
    primary_source_sites: list[str] = field(default_factory=list)


@dataclass
class Settings:
    database: Path
    export_dir: Path
    report_dir: Path
    http: HttpSettings
    sweep: SweepSettings
    scoring: ScoringSettings
    signals: SignalSettings
    domains: dict[str, str]
    regions: dict[str, str]
    country_regions: dict[str, str]
    classes: dict[str, ClassInfo]
    config_dir: Path
    coverage: CoverageSettings = field(default_factory=CoverageSettings)
    # Region for events with no country, continent or coordinates anywhere on
    # Wikidata (religions, inventions, sports, the Internet). "" turns it off.
    global_region: str = "Global"
    media_dir: Path = REPO_ROOT / "media"
    media: MediaSettings = field(default_factory=MediaSettings)
    captions: CaptionSettings = field(default_factory=CaptionSettings)


def expand_slices(blocks: list[dict]) -> list[tuple[int, int]]:
    """Turn [{from, to, step}] blocks into contiguous [start, end) slices."""
    slices: list[tuple[int, int]] = []
    for block in blocks:
        start, stop, step = int(block["from"]), int(block["to"]), int(block["step"])
        if step <= 0 or stop <= start:
            raise ValueError(f"invalid slice block: {block}")
        cur = start
        while cur < stop:
            nxt = min(cur + step, stop)
            slices.append((cur, nxt))
            cur = nxt
    return slices


def _read(path: Path) -> dict:
    with open(path, "rb") as fh:
        return tomllib.load(fh)


def load_settings(config_dir: Path | str | None = None) -> Settings:
    cdir = Path(config_dir) if config_dir else DEFAULT_CONFIG_DIR
    raw = _read(cdir / "settings.toml")
    classes_raw = _read(cdir / "classes.toml")
    root = cdir.parent

    paths = raw.get("paths", {})
    http = HttpSettings(**raw.get("http", {}))
    sweep_raw = dict(raw.get("sweep", {}))
    slices = expand_slices(sweep_raw.pop("slices", []))
    sweep = SweepSettings(slices=slices, **sweep_raw)
    scoring = ScoringSettings(**raw.get("scoring", {}))
    signals = SignalSettings(**raw.get("signals", {}))
    coverage = CoverageSettings(**raw.get("coverage", {}))

    domains = dict(classes_raw.get("domains", {}))
    classes: dict[str, ClassInfo] = {}
    for qid, info in classes_raw.get("classes", {}).items():
        kind = info.get("kind")
        domain = info.get("domain")
        if kind is not None and kind not in KINDS:
            raise ValueError(f"classes.toml: {qid} has unknown kind {kind!r}")
        if domain is not None and domain not in domains:
            raise ValueError(f"classes.toml: {qid} has unknown domain {domain!r}")
        classes[qid] = ClassInfo(kind=kind, domain=domain, label=info.get("label", ""))

    def _path(key: str, default: str) -> Path:
        p = Path(paths.get(key, default))
        return p if p.is_absolute() else root / p

    return Settings(
        database=_path("database", "data/anthology.db"),
        export_dir=_path("export_dir", "export"),
        report_dir=_path("report_dir", "data/reports"),
        http=http,
        sweep=sweep,
        scoring=scoring,
        signals=signals,
        domains=domains,
        regions=dict(classes_raw.get("regions", {})),
        country_regions=dict(classes_raw.get("country_regions", {})),
        classes=classes,
        global_region=str(classes_raw.get("global_region", "Global")),
        config_dir=cdir,
        coverage=coverage,
        media_dir=_path("media_dir", "media"),
        media=MediaSettings(**raw.get("media", {})),
        captions=CaptionSettings(**raw.get("captions", {})),
    )
