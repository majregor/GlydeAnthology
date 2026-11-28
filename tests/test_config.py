import pytest

from anthology.config import HttpSettings, expand_slices
from anthology.exclusions import ExclusionList


def test_shipped_exclusions_drop_known_noise(exclusions):
    assert exclusions.reason(["Q5"], "Ada Lovelace").startswith("excluded class Q5")
    assert exclusions.reason(["Q16521"], "Homo erectus") is not None
    assert exclusions.reason(["Q11344"], "oxygen") is not None
    assert exclusions.reason([], "2008 Haltemprice and Howden by-election") is not None
    assert exclusions.reason([], "2019–20 Premier League season") is not None
    # Works, inventions and processes pass: the list excludes, it does not include.
    assert exclusions.reason(["Q571"], "On the Origin of Species") is None
    assert exclusions.reason(["Q11016"], "printing press") is None
    assert exclusions.reason([], "Neolithic Revolution") is None


def test_exclusion_file_is_owner_editable(tmp_path):
    path = tmp_path / "exclusions.toml"
    path.write_text('[[class]]\nqid = "Q11424"\nlabel = "film"\n\n[[title_pattern]]\npattern = "^Miss "\n')
    ex = ExclusionList.load(path)
    assert ex.reason(["Q11424"], "Casablanca") == "excluded class Q11424 (film)"
    assert ex.reason([], "Miss World 1970") is not None
    assert ex.reason(["Q5"], "Someone") is None


def test_bad_exclusion_entries_are_reported(tmp_path):
    path = tmp_path / "exclusions.toml"
    path.write_text('[[class]]\nqid = "human"\n')
    with pytest.raises(ValueError, match="QID"):
        ExclusionList.load(path)


def test_shipped_settings_load(settings):
    assert settings.sweep.slices[0][0] <= -3_300_000
    assert settings.sweep.slices[-1][1] > 2026
    # Slices are contiguous: no year is skipped between them.
    for (a, b), (c, d) in zip(settings.sweep.slices, settings.sweep.slices[1:]):
        assert b == c
    assert set(settings.regions.values()) >= {"Africa", "Asia", "Europe", "North America", "South America", "Oceania"}
    assert len(settings.domains) == 15


def test_expand_slices():
    assert expand_slices([{"from": 0, "to": 250, "step": 100}]) == [(0, 100), (100, 200), (200, 250)]
    with pytest.raises(ValueError):
        expand_slices([{"from": 10, "to": 0, "step": 5}])


def test_user_agent_contact(monkeypatch):
    monkeypatch.delenv("ANTHOLOGY_CONTACT", raising=False)
    h = HttpSettings(user_agent="GlydeAnthology/0.1 (timeline)")
    assert h.full_user_agent() == "GlydeAnthology/0.1 (timeline)"
    monkeypatch.setenv("ANTHOLOGY_CONTACT", "https://example.org/contact")
    assert h.full_user_agent() == "GlydeAnthology/0.1 (timeline; https://example.org/contact)"
