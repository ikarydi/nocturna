"""Long-play mixes: fit checks, auto-order, tracklists, and compiling approved tracks."""

import subprocess

import pytest

from nocturna import mixes
from nocturna.mixes import Track

from .conftest import make_image, make_tone, needs_ffmpeg
from .test_api import ALL_DONE, upload

# ------------------------------------------------------------------ pure logic


@pytest.mark.parametrize("key, code", [
    ("C# minor", "12A"), ("F minor", "4A"), ("F major", "7B"), ("A minor", "8A"),
    ("C major", "8B"), ("Db minor", "12A"), ("Bb minor", "3A"), ("Ab major", "4B"),
    ("D min", "7A"), ("Em", "9A"), ("G", "9B"), ("8A", "8A"), ("12b", "12B"),
])
def test_camelot_table(key, code):
    assert mixes.camelot(key) == code


@pytest.mark.parametrize("key", [None, "", "H minor", "minor", "13A", "dorian"])
def test_camelot_unknown(key):
    assert mixes.camelot(key) is None


@pytest.mark.parametrize("a, b, ok", [
    ("F minor", "F minor", True),      # same key
    ("F minor", "Ab major", True),     # relative major (4A / 4B)
    ("F minor", "C minor", True),      # 4A -> 5A
    ("F minor", "Bb minor", True),     # 4A -> 3A
    ("B minor", "D minor", False),     # 10A -> 7A
    ("C# minor", "F minor", False),    # 12A -> 4A
    ("C# minor", "Ab minor", True),    # 12A -> 1A wraps round the wheel
    ("F minor", "C major", False),     # 4A -> 8B
])
def test_keys_compatible(a, b, ok):
    assert mixes.keys_compatible(a, b) is ok


def test_keys_unknown_is_none():
    assert mixes.keys_compatible("F minor", None) is None


def test_bpm_folding():
    assert mixes.bpm_step(120, 120) == 0
    assert mixes.bpm_step(62, 124) == pytest.approx(0)          # double time
    assert mixes.bpm_step(120, 62) == pytest.approx(0.032, abs=0.001)  # 120 vs 124 once folded
    assert mixes.bpm_step(60, 66) == pytest.approx(0.10)
    assert mixes.bpm_step(None, 90) is None


def t(i, key, bpm, lane="deep house", duration=400.0, lra=6.0, **kw):
    return Track(release_id=i, title=f"T{i}", catalog_no=f"NCT-{i:04d}", lane=lane, bpm=bpm,
                 key=key, duration_s=duration, lra=lra, **kw)


def test_fit_blocks_key_and_tempo_clashes():
    result = mixes.fit([t(1, "F minor", 62), t(2, "B minor", 64), t(3, "B minor", 90)])
    assert any("key clash" in b and "T1" in b for b in result.blockers)
    assert any("tempo jump" in b and "T3" in b for b in result.blockers)


def test_fit_blocks_mixed_lanes_and_unapproved():
    result = mixes.fit([t(1, "F minor", 62), t(2, "F minor", 62, lane="Infrared house",
                                                   approved=False)])
    assert any(b.startswith("one lane per mix") for b in result.blockers)
    assert any("not approved" in b for b in result.blockers)


def test_fit_blocks_too_short_and_duplicate():
    result = mixes.fit([t(1, "F minor", 62, duration=12), t(1, "F minor", 62)], crossfade_s=8)
    assert any("too short" in b for b in result.blockers)
    assert any("twice" in b for b in result.blockers)


def test_fit_warnings():
    tracks = [t(1, None, 62), t(2, "F minor", None), t(3, "F minor", 62, lra=18)]
    result = mixes.fit(tracks)
    assert not result.blockers
    text = " ".join(result.warnings)
    assert "key unknown" in text and "tempo unknown" in text
    assert "energy outlier" in text and "T3" in text
    assert "3 tracks" in text and "1 h or more" in text


def test_fit_names_a_track_that_fits_nobody():
    result = mixes.fit([t(1, "F minor", 62), t(2, "C minor", 62), t(3, "B minor", 62)])
    assert any("'T3'" in w and "fits no other track" in w for w in result.warnings)
    assert not any("'T1'" in w and "fits no other" in w for w in result.warnings)


def test_fit_clean_long_mix_has_no_warnings():
    # 4A 4B 5B 5A 6A 5A 4A 4B 5B 5A: each step keeps the number or moves one on the same letter
    keys = ["F minor", "Ab major", "Eb major", "C minor", "G minor",
            "C minor", "F minor", "Ab major", "Eb major", "C minor"]
    tracks = [t(i, k, 62 + (i % 2), duration=420) for i, k in enumerate(keys, 1)]
    result = mixes.fit(tracks)
    assert not result.blockers and not result.warnings
    assert result.length_s == pytest.approx(10 * 420 - 9 * mixes.DEFAULT_CROSSFADE_S)


def test_auto_order_fixes_a_clashing_order():
    # The given order clashes; one clash-free order exists: 3A 4A 5A 6A 7A 8A 9A.
    tracks = [t(1, "F minor", 62), t(2, "E minor", 67), t(3, "C minor", 63),
              t(4, "Bb minor", 60), t(5, "A minor", 66), t(6, "D minor", 65),
              t(7, "G minor", 64)]
    assert mixes.fit(tracks).blockers
    order = mixes.auto_order(tracks)
    assert sorted(x.release_id for x in order) == list(range(1, 8))
    assert not mixes.fit(order).blockers
    assert order[0].bpm == 60  # eases in from the slowest track


def test_auto_order_large_mix_uses_greedy_and_two_opt():
    wheel = ["Bb minor", "F minor", "C minor", "G minor", "D minor", "A minor", "E minor",
             "B minor", "F# minor", "C# minor", "Ab minor", "Eb minor"]
    tracks = [t(i, k, 60 + i) for i, k in enumerate(wheel, 1)]
    shuffled = tracks[::3] + tracks[1::3] + tracks[2::3]
    assert mixes.fit(shuffled).blockers
    order = mixes.auto_order(shuffled)
    assert len(order) == 12
    assert not any("key clash" in b for b in mixes.fit(order).blockers)


def test_tracklist_timestamps():
    tracks = [t(1, "F minor", 62, duration=1800), t(2, "F minor", 62, duration=1800),
              t(3, "F minor", 62, duration=600)]
    lines = [line for _, line in mixes.tracklist(tracks, 8)]
    assert lines == ["0:00:00 T1 (NCT-0001)", "0:29:52 T2 (NCT-0002)", "0:59:44 T3 (NCT-0003)"]
    short = [line for _, line in mixes.tracklist(tracks[:2], 8)]
    assert short[1].startswith("29:52 ")  # under an hour: M:SS


def test_description_layout():
    tracks = [t(1, "F minor", 62, duration=300), t(2, "F minor", 62, duration=300)]
    text = mixes.description("Night Shift", "slow rain for late work", "dark ambient", tracks, 8,
                             ["Rain: J", "Rain: J", "Room tone: J"])
    assert text.startswith("Night Shift\n\nslow rain for late work\n\nTracklist\n0:00 T1")
    assert text.count("Rain: J") == 1 and "Room tone: J" in text
    assert text.endswith("Nocturna · dark ambient")


def test_build_filter_chains_crossfades():
    graph = mixes.build_filter(3, 8)
    assert graph.count("acrossfade=d=8:c1=qsin:c2=qsin") == 2
    assert "[s0][s1]acrossfade" in graph and "[x1][s2]acrossfade" in graph


# ------------------------------------------------------------------ desk end to end


def approved_track(client, tmp_path, title, key, bpm, lane="dark ambient", seconds=30, freq=220):
    rel = client.post("/api/releases", json={"title": title, "lane": lane, "musical_key": key,
                                             "bpm": bpm, "duration_s": 30}).json()
    rid = rel["id"]
    assert client.post(f"/api/releases/{rid}/run").json()["status"] == "review"
    take = tmp_path / f"take-{rid}.wav"
    subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi", "-i",
                    f"sine=frequency={freq}:duration={seconds}:sample_rate=48000",
                    "-af", "volume=0.3", "-ac", "2", str(take)], check=True)
    assert upload(client, rid, take).status_code == 201
    assert upload(client, rid, make_tone(tmp_path / f"rain-{rid}.wav", seconds=2, volume=0.05),
                  kind="human", source_type="own_recording", sound_title="Rain",
                  author="J").status_code == 201
    assert client.post(f"/api/releases/{rid}/export").status_code == 200
    client.put(f"/api/releases/{rid}/checklist", json={"items": ALL_DONE})
    r = client.post(f"/api/releases/{rid}/decision", json={"action": "approve", "actor": "J"})
    assert r.status_code == 200, r.text
    return rid


@needs_ffmpeg
def test_mix_end_to_end(client, tmp_path):
    a = approved_track(client, tmp_path, "Lamp Left On", "F minor", 62, freq=174)
    b = approved_track(client, tmp_path, "Window Light", "C minor", 64, freq=196)
    c = approved_track(client, tmp_path, "Low Tide", "Bb minor", 60, freq=233)

    # A clashing hand order is blocked; auto-order finds a clean one starting slow.
    r = client.post("/api/mixes", json={"title": "Night Shift", "brief": "rain for late work",
                                        "track_ids": [b, c, a], "crossfade_s": 4})
    assert r.status_code == 201, r.text
    mix = r.json()
    assert mix["kind"] == "mix" and mix["lane"] == "dark ambient"
    assert any("key clash" in x for x in mix["mix"]["blockers"])  # 5A -> 3A
    assert client.post(f"/api/releases/{mix['id']}/compile", json={}).status_code == 422
    assert client.post(f"/api/releases/{mix['id']}/run").status_code == 409

    mix = client.post(f"/api/releases/{mix['id']}/tracks/auto-order", json={"actor": "J"}).json()
    assert [x["release_id"] for x in mix["mix"]["tracks"]] == [c, a, b]
    assert not mix["mix"]["blockers"]

    r = client.post(f"/api/releases/{mix['id']}/compile", json={"actor": "J"})
    assert r.status_code == 200, r.text
    mix = r.json()
    assert mix["status"] == "review"
    take = [x for x in mix["assets"] if x["kind"] == "take"][-1]
    assert take["provenance"]["source"] == "compilation"
    assert [x["release_id"] for x in take["provenance"]["tracks"]] == [c, a, b]
    assert take["duration_s"] == pytest.approx(3 * 30 - 2 * 4, abs=0.5)
    delivery = [x for x in mix["assets"] if x["kind"] == "delivery"][-1]
    assert delivery["integrated_lufs"] == pytest.approx(-14, abs=1)
    assert "Tracklist\n0:00 Low Tide (NCT-" in mix["description"]
    assert "0:26 Lamp Left On" in mix["description"]
    assert mix["human_credits"] and mix["mix"]["stale"] is None

    # Approval: blocked by the checklist only; then changing the order makes it stale.
    client.put(f"/api/releases/{mix['id']}/checklist", json={"items": ALL_DONE})
    assert client.get(f"/api/releases/{mix['id']}").json()["approval_blockers"] == []
    mix = client.put(f"/api/releases/{mix['id']}/tracks",
                     json={"track_ids": [c, a], "actor": "J"}).json()
    assert any("compile again" in x for x in mix["approval_blockers"])

    # A track that is reopened is no longer approved, so the mix cannot be approved.
    client.post(f"/api/releases/{mix['id']}/compile", json={})
    client.post(f"/api/releases/{a}/decision", json={"action": "reopen", "actor": "J"})
    blockers = client.get(f"/api/releases/{mix['id']}").json()["approval_blockers"]
    assert any("not approved" in x for x in blockers)

    card = client.get(f"/api/releases/{mix['id']}/card").text
    assert "TRACKLIST" in card and "long-play mix of 2" in card
    record = client.get(f"/api/releases/{mix['id']}/provenance").json()
    assert [x["release_id"] for x in record["mix"]["tracks"]] == [c, a]


@needs_ffmpeg
def test_mix_refuses_other_lanes_and_unapproved(client, tmp_path):
    a = approved_track(client, tmp_path, "Lamp Left On", "F minor", 62)
    b = approved_track(client, tmp_path, "Crescent", "C# minor", 120, lane="Infrared house")
    mix = client.post("/api/mixes", json={"title": "Mixed up", "track_ids": [a, b]}).json()
    assert any(x.startswith("one lane per mix") for x in mix["mix"]["blockers"])
    r = client.post(f"/api/releases/{mix['id']}/compile", json={})
    assert r.status_code == 422 and "one lane per mix" in r.json()["detail"]

    draft = client.post("/api/releases", json={"title": "Not yet", "lane": "dark ambient"}).json()
    r = client.post("/api/mixes", json={"title": "Nope", "track_ids": [a, draft["id"]]})
    assert r.status_code == 422 and "not approved" in r.json()["detail"]
    r = client.post("/api/mixes", json={"title": "Nested", "track_ids": [a, mix["id"]]})
    assert r.status_code == 422 and "is a mix" in r.json()["detail"]


@needs_ffmpeg
def test_loop_video_renders_long_upload(tmp_path):
    from nocturna import video

    loop = tmp_path / "loop.mp4"
    subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi", "-i",
                    "testsrc2=s=512x512:r=24:d=2", "-pix_fmt", "yuv420p", str(loop)], check=True)
    sound = make_tone(tmp_path / "mix.wav", seconds=7)
    out = tmp_path / "long.mp4"
    video.render_loop(loop, sound, out)
    probe = subprocess.run(["ffprobe", "-v", "error", "-show_entries",
                            "stream=codec_type,width,height:format=duration", "-of", "json",
                            str(out)], capture_output=True, text=True, check=True).stdout
    assert '"width": 1920' in probe and '"height": 1080' in probe
    import json
    assert float(json.loads(probe)["format"]["duration"]) == pytest.approx(7, abs=0.6)


@needs_ffmpeg
def test_loop_upload_is_measured(client, tmp_path):
    a = approved_track(client, tmp_path, "Lamp Left On", "F minor", 62)
    b = approved_track(client, tmp_path, "Window Light", "C minor", 64)
    mix = client.post("/api/mixes", json={"title": "Night Shift", "track_ids": [a, b]}).json()
    loop = tmp_path / "loop.mp4"
    subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi", "-i",
                    "testsrc2=s=512x512:r=24:d=3", "-pix_fmt", "yuv420p", str(loop)], check=True)
    r = upload(client, mix["id"], loop, kind="loop")
    assert r.status_code == 201, r.text
    asset = r.json()
    assert asset["width"] == 512 and asset["duration_s"] == pytest.approx(3, abs=0.2)
    assert any("upscaled" in w for w in asset["qc_warnings"])
    assert make_image  # cover helper stays available for publishing tests


def test_tempo_is_a_warning_not_a_blocker_for_beatless_lanes():
    lane = "Dark ambient - sleep and focus"
    result = mixes.fit([t(1, "D minor", 60, lane=lane), t(2, "F major", 55, lane=lane),
                        t(3, "D minor", 50, lane=lane)])
    assert not any("tempo jump" in b for b in result.blockers)
    assert sum("tempo jump" in w and "not blocking" in w for w in result.warnings) == 2
    # keys still block in a beatless lane
    clash = mixes.fit([t(1, "D minor", 60, lane=lane), t(2, "B major", 60, lane=lane)])
    assert any("key clash" in b for b in clash.blockers)
    # and a lane with a beat still blocks on tempo
    assert any("tempo jump" in b for b in mixes.fit([t(1, "F minor", 120), t(2, "F minor", 134)]).blockers)
    assert mixes.beatless(t(1, "C", 60, lane=lane)) and not mixes.beatless(t(1, "C", 60))


def test_allow_clashes_turns_lane_and_key_clashes_into_warnings():
    lane = "Dark ambient - sleep and focus"
    tracks = [t(1, "D minor", 60, lane=lane), t(2, "F major", 62, lane=lane),
              t(3, "C# minor", 120, lane="Infrared house")]
    strict = mixes.fit(tracks)
    assert any(b.startswith("one lane per mix") for b in strict.blockers)
    assert any(b.startswith("key clash") for b in strict.blockers)
    loose = mixes.fit(tracks, allow_clashes="closer chosen by J")
    assert not loose.blockers
    assert any(w.startswith("key clash") and "closer chosen by J" in w for w in loose.warnings)
    assert any(w.startswith("one lane per mix") for w in loose.warnings)
    # other blockers are never overridden
    unapproved = [*tracks[:2], t(3, "C# minor", 120, lane="Infrared house", approved=False)]
    assert any("not approved" in b for b in mixes.fit(unapproved, allow_clashes="x").blockers)


def test_per_boundary_crossfades():
    tracks = [t(1, "D minor", 60, duration=100), t(2, "D minor", 60, duration=100),
              t(3, "D minor", 60, duration=100)]
    assert mixes.fades(8, 3) == [8.0, 8.0]
    assert mixes.mix_length(tracks, [8, 20]) == 272
    assert mixes.starts([100, 100, 100], [8, 20]) == [0, 92, 172]
    assert "acrossfade=d=8:" in mixes.build_filter(3, [8, 20]) and "acrossfade=d=20:" in mixes.build_filter(3, [8, 20])
    with pytest.raises(ValueError):
        mixes.fades([8], 3)


def test_auto_order_keeps_the_closer_last():
    lane = "Dark ambient - sleep and focus"
    tracks = [t(1, "F major", 62, lane=lane), t(2, "D minor", 50, lane=lane),
              t(3, "A minor", 60, lane=lane), t(4, "C# minor", 120, lane="Infrared house")]
    order = mixes.auto_order_keeping_closer(tracks, keep_closer=True)
    assert order[-1].release_id == 4 and sorted(x.release_id for x in order[:-1]) == [1, 2, 3]


@needs_ffmpeg
def test_mix_override_and_closer_compile_end_to_end(client, tmp_path):
    a = approved_track(client, tmp_path, "Lamp Left On", "F minor", 62)
    b = approved_track(client, tmp_path, "Crescent", "C# minor", 120, lane="Infrared house")
    mix = client.post("/api/mixes", json={"title": "Night Hours", "track_ids": [a, b], "crossfade_s": 4,
                                          "allow_clashes": "Crescent as closer, J's call",
                                          "closer_crossfade_s": 6}).json()
    m = mix["mix"]
    assert m["blockers"] == [] and m["allow_clashes"] == "Crescent as closer, J's call"
    assert m["crossfades_s"] == [6.0] and m["closer_crossfade_s"] == 6
    assert any("allowed for this mix" in w for w in m["warnings"])
    r = client.post(f"/api/releases/{mix['id']}/compile", json={})
    assert r.status_code == 200, r.text
    detail = r.json()
    take = [x for x in detail["assets"] if x["kind"] == "take"][-1]
    assert take["provenance"]["crossfades_s"] == [6.0] and detail["mix"]["stale"] is None
    # turning the override off blocks again; removing the closer goes back to the mix crossfade
    r = client.put(f"/api/releases/{mix['id']}/tracks",
                   json={"track_ids": [a, b], "allow_clashes": "", "closer_crossfade_s": -1}).json()
    assert any(x.startswith("one lane per mix") for x in r["mix"]["blockers"])
    assert r["mix"]["crossfades_s"] == [4.0] and r["mix"]["stale"]


def test_long_credit_lists_are_grouped_so_attribution_fits():
    from types import SimpleNamespace as NS

    def fs(i, author, by):
        return NS(kind="human", provenance={
            "source_type": "freesound", "author": author, "title": f"Sound {i} with a long descriptive name",
            "license": "CC BY 3.0" if by else "CC0 1.0", "needs_credit": by,
            "source_url": f"https://freesound.org/people/{author}/sounds/{i}/"})

    tracks = [NS(assets=[fs(t * 100 + i, "MTG" if i % 2 else "TEDAgame", bool(i % 2)) for i in range(20)],
                 title=f"T{t}", catalog_no=f"NCT-{t}", lane="dark ambient", bpm=60, musical_key="D minor",
                 status=NS(value="approved"), latest_asset=lambda kind: None, duration_s=540, id=t)
              for t in range(9)]
    mix = NS(tracks=tracks, title="Night Hours", brief="", mix_options={}, mix_crossfade_s=8)
    lines = mixes.compact_credits(mix)
    assert lines == ["TEDAgame via Freesound: 90 sounds (CC0 1.0)",
                     "MTG via Freesound: 90 sounds, CC BY 3.0 (https://freesound.org/people/MTG/)"]
    text = mixes.auto_description(mix)
    assert len(text) <= mixes.DESCRIPTION_MAX and "MTG via Freesound" in text
