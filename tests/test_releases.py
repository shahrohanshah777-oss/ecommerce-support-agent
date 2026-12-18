"""deploy/releases.py: which image a rollback deploys (Phase 5)."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "deploy"))
import releases  # noqa: E402

RELS = [  # newest first, as releases() returns them
    {"tag": "v0.3.0", "sha": "c" * 40, "ref": "img@sha256:ccc"},
    {"tag": "v0.2.4", "sha": "b" * 40, "ref": "img@sha256:bbb"},
    {"tag": "v0.1.0", "sha": "a" * 40, "ref": "img@sha256:aaa"},
]


def test_a_named_release():
    assert releases.pick(RELS, tag="v0.2.4")["ref"] == "img@sha256:bbb"
    assert releases.pick(RELS, tag="v9.9.9") is None


def test_previous_is_relative_to_what_production_runs_not_the_newest_release():
    # After a manual rollback production runs v0.2.4 although v0.3.0 is the newest release:
    # "previous" must then be v0.1.0, and "running" must be v0.2.4.
    assert releases.pick(RELS, before_sha="b" * 40)["tag"] == "v0.1.0"
    assert releases.pick(RELS, sha="b" * 40)["tag"] == "v0.2.4"


def test_no_previous_for_the_oldest_release_or_an_unreleased_image():
    assert releases.pick(RELS, before_sha="a" * 40) is None
    assert releases.pick(RELS, before_sha="f" * 40) is None
