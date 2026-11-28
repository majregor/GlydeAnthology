import pytest

from anthology import db
from anthology.config import DEFAULT_CONFIG_DIR, load_settings
from anthology.exclusions import ExclusionList


@pytest.fixture
def settings():
    return load_settings(DEFAULT_CONFIG_DIR)


@pytest.fixture
def exclusions():
    return ExclusionList.load(DEFAULT_CONFIG_DIR / "exclusions.toml")


@pytest.fixture
def conn():
    c = db.connect(":memory:")
    yield c
    c.close()
