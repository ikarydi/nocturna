# Long-play mixes

Nyx's YouTube channel lives on 1–3 hour themed mixes. A mix is a release of kind `mix`: it
goes through the same review, checklist, cover, provenance card, package and YouTube steps as a
track. Its music comes only from **approved** tracks.

## Flow

1. **New long-play mix** (dashboard, left column): title, theme, crossfade (default 8 s), tick
   the approved tracks. One lane per mix.
2. The mix panel shows the running order with start times, BPM, key (with its Camelot code),
   length and loudness range, plus:
   - **Blockers** (must fix before compiling): tracks from more than one lane, a key clash
     between neighbours, a tempo jump between neighbours, a track that is not approved or has
     no delivery file, a track too short for the crossfade, a track listed twice.
   - **Warnings** (worth a look): unknown key or tempo, fewer than 10 tracks, under 1 hour,
     a loudness-range outlier, a track whose key fits no other track in the mix.
3. **Auto-order** finds a running order with no clash, easing in from the slowest track
   (every order is tried up to 7 tracks; greedy plus 2-opt above). Reorder by hand with the
   arrows, add or remove tracks; nothing is built until you press compile.
4. **Compile mix + export** joins the tracks' delivery files (already at -14 LUFS, so they are
   level-matched) with equal-power crossfades, registers the result as a take with provenance
   source `compilation`, then exports the master and the -14 LUFS / -1 dBTP delivery. A draft
   mix moves to review. The description is filled with a timestamped tracklist and the
   tracks' human-layer credits (kept up to date on recompile unless you rewrite it).
5. Review as usual. Approval also requires: every track still approved, the compile matching
   the current running order, crossfade and each track's latest delivery ("compile again"
   otherwise), and every track having a human layer.

## Fit rules

| Check | Rule |
|---|---|
| Key | Neighbours share a Camelot number (same key or relative major/minor) or sit one step apart on the same letter (e.g. 4A–5A, 12A–1A). |
| Tempo | Neighbours within 6 % after folding half/double time (62 and 124 BPM are a match). |
| Lane | One lane per mix. |
| Crossfade | Each track at least 2 × crossfade + 5 s long. |

The key and BPM come from the release fields. Generated tracks do not always land in the key
they were prompted with, so check the key by ear (or analysis) before relying on it and correct
the release's key field if needed.

## Looping video

Upload a short seamless loop (`.mp4`, `.mov`, `.m4v`) to a mix as **Looping video**. The long
YouTube render then encodes the loop once to 1920×1080 at 24 fps (fixed GOP) and repeats it
under the full mix with `-stream_loop`, copying the video stream, so a 3-hour mix renders in
minutes. Square loops sit centred on night black like the still cover; wide loops are cropped
to fill 16:9. Without a loop the still cover is used, as for tracks.

## API

- `POST /api/mixes` `{title, brief, track_ids, crossfade_s, actor}`
- `PUT /api/releases/{id}/tracks` `{track_ids, crossfade_s?, actor}`
- `POST /api/releases/{id}/tracks/auto-order` `{actor}`
- `POST /api/releases/{id}/compile` `{actor}`
- `GET /api/releases?kind=track|mix`
- `GET /api/releases/{id}` includes a `mix` block (tracks, start times, blockers, warnings,
  whether the compile is stale).
