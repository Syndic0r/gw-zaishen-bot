"""The bot following the owner-approved rotation file (rotation_live) and the file's validation
(zaishen.validate_rotation)."""

import json

import pytest

import rotation_live
import zaishen


@pytest.fixture(autouse=True)
def builtin_rotation():
    zaishen.apply_rotation()
    yield
    zaishen.apply_rotation()


def test_rotation_file_follow_reject_and_revert(tmp_path):
    path = tmp_path / "rotation.json"
    watcher = rotation_live.RotationFile(str(path))
    names = ["A", "B", "C"]
    doc = {"version": 1, "epoch": "2026-06-23", "cycles": {"combat": {"names": names, "anchor": 1}}}
    path.write_text(json.dumps(doc))
    changed, _ = watcher.poll()
    assert changed and zaishen.quest_for("combat", zaishen.EPOCH) == "B"
    assert "A" in zaishen.all_quest_names()  # autocomplete sees the new names

    bad = dict(doc, cycles={"combat": {"names": [], "anchor": 0}})
    path.write_text(json.dumps(bad) + " ")
    changed, message = watcher.poll()
    assert not changed and "rejected" in message
    assert zaishen.quest_for("combat", zaishen.EPOCH) == "B"  # the last good lists stay

    path.unlink()
    changed, _ = watcher.poll()
    assert changed and zaishen.CYCLES["combat"] == list(zaishen.BUILTIN_CYCLES["combat"])


@pytest.mark.parametrize(
    "doc",
    [
        {"version": 2, "epoch": "2026-06-23", "cycles": {"combat": {"names": ["A"], "anchor": 0}}},
        {"version": 1, "epoch": "2026-06-24", "cycles": {"combat": {"names": ["A"], "anchor": 0}}},
        {"version": 1, "epoch": "2026-06-23", "cycles": {}},
        {"version": 1, "epoch": "2026-06-23", "cycles": {"nope": {"names": ["A"], "anchor": 0}}},
        {"version": 1, "epoch": "2026-06-23", "cycles": {"combat": {"names": ["A"], "anchor": 1}}},
        {
            "version": 1,
            "epoch": "2026-06-23",
            "cycles": {"combat": {"names": ["A|B"], "anchor": 0}},
        },
        {"version": 1, "epoch": "2026-06-23", "cycles": {"combat": {"names": [" A"], "anchor": 0}}},
        {"version": 1, "epoch": "2026-06-23", "cycles": {"combat": {"names": "A", "anchor": 0}}},
        {
            "version": 1,
            "epoch": "2026-06-23",
            "cycles": {"combat": {"names": ["A"], "anchor": True}},
        },
    ],
)
def test_validate_rotation_rejects(doc):
    with pytest.raises(ValueError):
        zaishen.validate_rotation(doc)
