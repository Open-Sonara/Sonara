"""Sonara Visualizer (Phase 44), what happens around its rows: two things of the library become one, the hourly tick, an
installed preset with a person's changes, themes that suggest one, and what an administrator's settings start."""

from __future__ import annotations

import uuid
from copy import deepcopy
from typing import Any

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.core.errors import Forbidden, ValidationFailed, VisualizerDisabled
from sonara.models import (
    TrackEq,
    User,
    VaultRecycleBin,
    VisualizerMark,
    VisualizerPreset,
    VisualizerRule,
    VisualizerTimeline,
)
from sonara.services import templates, themes
from sonara.services.library import duplicates
from sonara.services.metadata import editor, genres
from sonara.services.visualizer import catalog, config, presets, refs, tick
from tests import visualizer_helpers as v
from tests.visualizer_helpers import document

pytestmark = pytest.mark.integration


@pytest.fixture
def ana(db: Session) -> User:
    return v.make_user(db, "ana")


# --- two become one -----------------------------------------------------------------------------------------------------------


def _rule(db: Session, user: User, field: str, value: uuid.UUID) -> VisualizerRule:
    row = VisualizerRule(user_id=user.id, name="When it plays", conditions={"all": [
        {"field": field, "op": "in", "value": [str(value), "other"]}]}, action={"preset": "builtin:aurora"})  # fmt: skip
    db.add(row)
    db.commit()
    return row


def test_rules_follow_what_stays(db: Session, ana: User) -> None:
    old, new = v.song(db, "Alpha", artist="One"), v.song(db, "Alpha (copy)", artist="Two")
    rock, metal = v.genre(db, "Test rock"), v.genre(db, "Test metal")
    old_artist, new_artist = old.artist_links[0].artist, new.artist_links[0].artist
    left, right = v.make_album(db, "Left", old_artist), v.make_album(db, "Right", old_artist)
    rules = {"track": _rule(db, ana, "track", old.id), "artist": _rule(db, ana, "artist", old_artist.id),
             "genre": _rule(db, ana, "genre", rock.id), "album": _rule(db, ana, "album", left.id)}  # fmt: skip
    duplicates.merge_track_into(db, old.id, new.id)
    editor.merge_albums(db, ana, right, [left.id])
    editor.merge_artists(db, ana, new_artist, [old_artist.id])
    genres.merge_genres(db, metal, [rock.id])
    db.commit()
    db.expire_all()

    def names(what: str) -> list[str]:
        found: list[str] = rules[what].conditions["all"][0]["value"]
        return found

    assert names("track") == [str(new.id), "other"]
    assert names("artist") == [str(new_artist.id), "other"]
    assert names("album") == [str(right.id), "other"]
    assert names("genre") == [str(metal.id), "other"]


@pytest.mark.parametrize(
    ("made_for", "check"), [(200_000, False), (200_900, False), (205_000, True), (None, False)]
)
def test_a_timeline_goes_with_the_song(db: Session, ana: User, made_for: int | None, check: bool) -> None:
    old, new = v.song(db, "Alpha", duration_ms=made_for), v.song(db, "Alpha (copy)", duration_ms=200_000)
    row = VisualizerTimeline(
        user_id=ana.id, name="Lights", track_id=old.id, recording={"duration_ms": made_for}
    )
    db.add(row)
    db.commit()
    duplicates.merge_track_into(db, old.id, new.id)
    db.commit()
    db.refresh(row)
    assert row.track_id == new.id and row.needs_check is check


def test_a_songs_own_eq_stays_when_its_copy_goes(db: Session, ana: User) -> None:
    """It was lost: ``track_eq`` hangs on the track, and nothing took it along."""
    ben = v.make_user(db, "ben")
    old, new = v.song(db, "Alpha"), v.song(db, "Alpha (copy)")
    bands = [{"frequency": 100, "gain": 3, "q": 1}]
    db.add_all([TrackEq(user_id=ana.id, track_id=old.id, mode="layer", preamp_db=-2, bands=bands),
                TrackEq(user_id=ben.id, track_id=old.id, mode="replace"),
                TrackEq(user_id=ben.id, track_id=new.id, mode="layer", preamp_db=1)])  # fmt: skip
    db.commit()
    duplicates.merge_track_into(db, old.id, new.id)
    db.commit()
    db.expire_all()
    kept = {r.user_id: (r.track_id, r.mode, r.preamp_db, r.bands) for r in db.scalars(select(TrackEq))}
    assert kept == {ana.id: (new.id, "layer", -2, bands), ben.id: (new.id, "layer", 1, [])}


# --- the tick --------------------------------------------------------------------------------------------------------------------


def test_marks_of_presets_that_are_gone(db: Session, ana: User) -> None:
    kept, binned = refs.to_row(v.make_preset(db, ana).id), uuid.uuid4()
    db.add(
        VaultRecycleBin(entity_type="visualizer_preset", entity_id=str(binned), owner_id=ana.id, label="Old")
    )
    names = [kept, catalog.default_ref(), refs.to_row(binned), refs.to_row(uuid.uuid4()), "builtin:gone"]
    for name in names:
        v.mark(db, ana, name, favorite=True)
    v.set_settings(db, enabled=False)  # also while it's off
    assert tick.run()["marks.prune"] == 2
    db.expire_all()
    assert set(db.scalars(select(VisualizerMark.preset_ref))) == set(names[:3])


def test_a_step_that_fails_leaves_the_others_alone(db: Session, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(tick, "_steps", dict(tick._steps))

    @tick.step("test.broken", order=1)
    def _broken(db: Session, now: Any) -> int:
        raise RuntimeError("no")

    assert tick.run()["test.broken"] == -1 and "marks.prune" in tick.run()
    v.set_settings(db, enabled=False)
    assert "test.broken" not in tick.run()


# --- installed presets -------------------------------------------------------------------------------------------------------------


def _package(value: dict[str, Any], version: str = "1.0.0", **more: Any) -> dict[str, Any]:
    return {"id": "io.github.someone.night", "kind": "visualizer_preset", "name": "Night", "version": version,
            "minimum_sonara_version": "1.0.0", "content": value, **more}  # fmt: skip


def _install(
    db: Session, user: User, value: dict[str, Any], version: str = "1.0.0", **more: Any
) -> dict[str, Any]:
    done = templates.apply(db, user, templates.validate(_package(value, version)), **more)
    db.commit()
    return done


def test_an_update_keeps_what_the_person_changed(db: Session, ana: User) -> None:
    value = document("Night")
    done = _install(db, ana, value)
    assert done["kind"] == "visualizer_preset" and done["name"] == "Night" and done["lost"] == []
    row = db.get_one(VisualizerPreset, uuid.UUID(done["preset_id"]))
    assert (row.origin, row.ref, row.ref_version) == ("template", "io.github.someone.night", "1.0.0")
    assert row.base == row.document and row.overrides is None
    mine = deepcopy(row.document)
    mine["scene"]["layers"][0]["opacity"] = 0.5
    mine["controls"][0]["label"] = "More"
    presets.update(db, ana, done["preset_ref"], version=1, document=mine)
    db.commit()
    assert presets.get(db, ana, done["preset_ref"]).row.overrides  # type: ignore[union-attr]

    newer = document("Night", description="Better.")
    newer["controls"] = []
    again = _install(db, ana, newer, "2.0.0")
    assert again["preset_id"] == done["preset_id"] and again["lost"] == ["controls.amount.label"]
    db.refresh(row)
    assert row.ref_version == "2.0.0" and row.description == "Better." and row.version == 3
    assert row.document["scene"]["layers"][0]["opacity"] == 0.5 and row.base is not None
    assert row.base["scene"]["layers"][0]["opacity"] == 1 and row.document["controls"] == []


def test_two_changes_that_make_no_preset_together(db: Session, ana: User) -> None:
    """The person moved a layer's number by the beat, the new version has another layer under that id."""
    done = _install(db, ana, document("Night"))
    mine = deepcopy(db.get_one(VisualizerPreset, uuid.UUID(done["preset_id"])).document)
    mine["scene"]["mappings"][0]["id"] = "mine"
    presets.update(db, ana, done["preset_ref"], version=1, document=mine)
    newer = document("Night")
    newer["scene"]["layers"][0]["id"] = "other"
    newer["scene"]["mappings"], newer["controls"] = [], []
    again = _install(db, ana, newer, "2.0.0")
    assert "scene.mappings.mine" in again["lost"]
    row = db.get_one(VisualizerPreset, uuid.UUID(done["preset_id"]))
    db.refresh(row)
    assert row.document == row.base and row.overrides is None


def test_who_can_install_what(db: Session, ana: User, monkeypatch: pytest.MonkeyPatch) -> None:
    with pytest.raises(ValidationFailed):
        templates.validate(_package(v.HOSTILE["a layer nobody has"]))
    # Every kind of the Visualizer is installable now; an overlay's file is checked as an overlay.
    with pytest.raises(ValidationFailed, match="has to be an object"):
        templates.validate(_package(document(), kind="visualizer_overlay"))
    manifest = templates.validate(_package(document("Night")))
    with pytest.raises(Forbidden):
        templates.apply(db, v.make_user(db, "rob", role="restricted"), manifest)
    v.set_preferences(db, ana, enabled=False)
    with pytest.raises(VisualizerDisabled):
        templates.apply(db, ana, manifest)
    assert db.scalar(select(VisualizerPreset)) is None


# --- themes ----------------------------------------------------------------------------------------------------------------------------


def _theme(minimum: str = "1.16.0", **now_playing: Any) -> dict[str, Any]:
    colors = dict.fromkeys(("background", "surface", "surface_alt", "text", "text_muted", "accent", "accent_text",
                            "border", "danger", "success", "warning", "focus"), "#101010")  # fmt: skip
    return {"id": "io.github.someone.dusk", "name": "Dusk", "version": "1.0.0", "minimum_sonara_version": minimum,
            "modes": {"dark": colors},
            "components": {"now_playing": now_playing}}  # fmt: skip


def _refused(**now_playing: Any) -> str:
    minimum = str(now_playing.pop("minimum", "1.16.0"))
    with pytest.raises(ValueError, match="visualizer") as failed:
        themes.ThemeManifest.model_validate(_theme(minimum, **now_playing))
    return str(failed.value)


def test_a_theme_can_say_what_the_visualizer_begins_with() -> None:
    found = themes.ThemeManifest.model_validate(_theme(visualizer_preset="builtin:aurora", visualizer_palette="theme",
                                                       visualizer_transition="crossfade"))  # fmt: skip
    assert found.components.now_playing.visualizer_preset == "builtin:aurora"
    suggested = {
        **_theme(visualizer_preset="io.github.someone.night"),
        "suggests": [{"id": "io.github.someone.night"}],
    }
    themes.ThemeManifest.model_validate(suggested)
    assert "isn't in suggests" in _refused(visualizer_preset="io.github.someone.night")
    assert "1.16.0 or later" in _refused(visualizer_palette="theme", minimum="1.15.0")
    assert _refused(visualizer_preset="https://example.com/x.json")
    assert themes.DEFAULT_COMPONENTS["now_playing"]["visualizer_preset"] is None


def test_a_theme_can_hide_scrollbars_from_1_16_1() -> None:
    hidden = {**_theme("1.16.1"), "components": {"effects": {"scrollbars": "hidden"}}}
    assert themes.ThemeManifest.model_validate(hidden).components.effects.scrollbars == "hidden"
    with pytest.raises(ValueError, match=r"1\.16\.1 or later"):
        themes.ThemeManifest.model_validate({**hidden, "minimum_sonara_version": "1.16.0"})
    with pytest.raises(ValueError, match="scrollbars"):
        themes.ThemeManifest.model_validate(
            {**hidden, "components": {"effects": {"scrollbars": "invisible"}}}
        )
    assert themes.DEFAULT_COMPONENTS["effects"]["scrollbars"] == "default"


# --- the server's settings ---------------------------------------------------------------------------------------------------------------


def test_who_watches_the_settings_is_told(db: Session, ana: User, monkeypatch: pytest.MonkeyPatch) -> None:
    from sonara.services import settings_changes

    seen: list[tuple[bool, bool]] = []
    monkeypatch.setattr(config, "_watchers", {})
    config.on_saved(lambda db, before, after: seen.append((before.displays, after.displays)))
    assert config.settings(db).displays is True
    settings_changes.save_group(db, "visualizer", {"displays": False}, actor=ana)
    db.commit()
    assert seen == [(True, False)] and config.settings(db).displays is False
    settings_changes.save_group(db, "visualizer", {"displays": False}, actor=ana)
    assert len(seen) == 1  # nothing changed
