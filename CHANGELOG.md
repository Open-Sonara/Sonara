# Changelog

All notable changes to Sonara are documented here. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the project uses [Semantic Versioning](https://semver.org/).

## [Unreleased]

### Added
- **Choose a version's original yourself**: the Original recording card on a track page has **Choose the original** for people who review versions. Pick a track in your library (the version is linked to it at once, confirmed in your name), search your enabled services with your own words and pick any result (Sonara's automatic checks don't filter what you see there), or paste a link to the track on a service. A recording you choose becomes the confirmed candidate, listed first, and searches stop replacing it. `POST /tracks/{id}/original/lookup`, `POST /tracks/{id}/original/choose`.
- **This is the original** on every candidate, not only the best one (before, only the best candidate could be confirmed). When only the title was known, the card then names the chosen artist and says it was chosen by a person (`identity: person`).

### Changed
- **Search puts a result's own name first**: a song, album or artist named exactly what you typed comes first, then names that start with it, then names that contain it, and only then songs found through an artist's or album's name. Searching "broken" now lists a song called "Broken" before the songs of every artist with "Broken" in their name (before, those could fill the list and leave the song out).
- **What you play most rises in search**: within that order, songs, albums and artists you play a lot come first, and one played a lot can come before an exact match you never played. Plays are personal.
- **Top result**: the search page shows the best match at the top (a song, album or artist named what you typed, or the one you play most) with a play button; `GET /search` returns it as `top`.

### Fixed
- **Your own music videos play first**: the music video button played the YouTube video even when you had a local or uploaded copy, because a track's first confirmed video stayed its default. A video file confirmed for a track (uploaded for it, matched from the videos folder, confirmed in review, or a downloaded copy of the YouTube video) now takes the default over a YouTube, Vimeo or Dailymotion video. A service video you set as the default again stays the default. For videos linked before this change, use **Set as default** once in the track's Videos panel.
- After downloading a YouTube video, its row said nothing about the copy and still offered Download. It now shows **Local copy** and the Download button is gone.
- A person's confirmed original was dropped by the next weekly search when that search ranked another candidate first. Searches now keep a confirmed candidate and only check whether it has reached the library.
- Artists without a picture of their own showed a placeholder in "Fans also like", in Your Library and among recently played, while their page showed one of their album covers. These lists now show the same cover as the artist's page.

## [1.5.0] - 2026-12-01

### Added
#### Phase 33 — Completing §48 (recording relationships)
- **Merging duplicates keeps what Sonara knows about the recording**: the merged track's version types, credits, links to songs, the recordings it was made from and the ones made from it, similarity evidence, a song's original recording, the review history and the local fingerprint database move to the kept track in the same step. A person's decisions win over detection (a type someone confirmed or rejected, a credit someone set); a link the kept track already has is combined, the stronger decision winning; links that would point the kept track at itself or make a derivation loop are dropped and listed in the merge's review entry. A nightcore edit of the merged copy is an edit of the kept track afterwards.
- **Merges keep the other release**: when the merged copy was on another album (the single and the album, a deluxe edition), that album keeps the recording as an appearance, with its disc and track number. Album pages list them under **Also on this album**, marked with the album they belong to, and an album that only has appearances stays in the library (`track_releases`, `GET /albums/{id}` → `appearances`).
- **Duplicate classes**: each duplicate group says what it is — identical files, re-encoded copies, quality variants (lossless and lossy, a much lower bitrate, another sample rate or bit depth), similar details only — and related groups say whether they're another mastering, edits of the same performance (nightcore, sped up, remix…), other performances (live, acoustic, cover…), other versions or different recordings (`duplicate_class`). The duplicates page shows the class with a line about it.
- **Different masterings are told apart by sound**: two copies whose fingerprints match but whose local analysis measures another loudness (1.5 LU or more), loudness range (2 LU or more) or peak are another mastering: a related group of their own, never merged automatically or by hand. Before, an untitled remaster that sounded alike could be merged automatically.
- **Merges that need a person**: groups whose recordings someone confirmed as different versions, or as recordings of different songs, carry a warning on the duplicates page and in the merge dialog. Automatic actions and **Keep suggested copies** leave them alone; merging one by hand still works. The merge dialog lists what a merge keeps and moves.
- **Credits remember where they came from**: detected credits keep their origin (the title, the source title, tags or MusicBrainz) with a confidence and the text they were read from (`confidence`, `evidence` on credits).
- **Downloads credit their uploader**: YouTube and SoundCloud downloads, subscription downloads included, get an `uploader` credit for the channel or account that posted them.
- The Inbox's report says when a file was imported as another version of a library track, with a link to it.
- The built-in "Unreleased recording" version type, found in titles such as "(Unreleased)", "(Unreleased Version)", "[Leaked]" or "- Leak". A custom type someone already made with the slug `unreleased` becomes the built-in one in place and keeps its name and recordings.
- Keywords for custom version types: words or phrases (plain text, never patterns) that let detection find your own types in titles, such as "(Vaporwave)". Titles that mention new keywords are detected again.
- Version types from modules: a module with the new `versions:write` permission can add its own types (the manifest's `version_types`) and suggest version types for tracks (`PUT /tracks/{id}/version-types/module`). Its suggestions are kept as its own, and your decisions always win. A module's types stay with their recordings when it's switched off (hidden from pickers and browsing until it's back) and go only when it's removed with its data.
- More matching signals: the same ISRC or MusicBrainz recording id links recordings whatever their titles; a MusicBrainz work id or ISWC in a file's tags links it to that composition; MusicBrainz "remix of", "edit of", "DJ-mix of" and "mash-up of" links become links to the recordings in your library (several for a mash-up); and a mashup title that names its songs ("A x B", "A vs. B", "A / B") suggests a link to each.
- Recordings compared by sound after undoing a speed or pitch change: the background pass slows a nightcore edit back down (or speeds a slowed one up, or shifts a pitched one back) and compares it with the original, so edits that fingerprints miss are found and confirmed. The audio can also suggest that an untitled re-upload is a nightcore, daycore, sped-up or slowed edit. Up to 40 pairs a pass by default (Settings → Versions → Sound comparisons per pass); files in remote libraries follow their location's download rules.
- Every source behind a version type is kept and shown ("How these were found" on the track's versions), and what Sonara measured between two recordings (fingerprints, tempo and key, the sound comparison) is shown in plain words on other versions, in the compare dialog and in the review queue.
- Genre suggestions from versions: a confirmed nightcore or other same-performance edit suggests its original's genres, and piano, orchestral, music box, lo-fi and chiptune versions suggest the genres they imply (when that genre exists). Nothing changes until you add or dismiss them.
- Song genres in smart playlists ("Song genre", the composition's genres, separate from each recording's own) and on genre pages ("Songs whose composition is …").
- Where a recording came from: the source title (such as a video title) is shown and can be edited on the track's versions, downloads keep the start of their description for detection, and a file the Inbox renamed after identifying it keeps its own title as its source title.
- Last.fm tags of a recording ("nightcore", "cover", "slowed and reverb"…) count as weak evidence for its version types: a type found only there is a suggestion.
- **Missing originals**: a new page (Library → Missing originals, `/library/missing-originals`, also linked from Versions and from a version's Original recording card) lists every cover, remix, nightcore or other version whose original isn't in the library: the version and its performing artist, the original artist and where that comes from, how the recordings relate (made from the original, or another performance), the best candidate found on your services with its confidence, whether an authorized source is known, and your wishlist entry. Filter by status (open, candidate found, not found yet, on a wishlist, being acquired, rejected, ignored, in the library) and version type, search by title or artist, select rows and act on them together: add to wishlist, request, find an authorized source, search the services again, not this one (for you), and for people who review versions confirm the original, reject the candidate and ignore. "Always acquire originals of this type" sets an automatic override in one click. Preview the original (the service's preview) and play the version.
- **What Sonara knows about each missing original is kept** (`missing_original_records`): who and what the original is and where that came from, the best candidate (by service and id, so it survives new searches), its confidence and evidence, and, when established, the earliest known recording, the best-known one (found on the most services) and the direct source a version was made from. Rejections are kept per candidate and version: for everyone when someone who reviews versions rejects it, for one person when they dismiss it.
- **Who the original is, from more than the title**: MusicBrainz's link to the recording a remix or edit was made from (title, artist, ISRCs, first release), a credited cover artist (a nightcore of a cover looks for that cover, its direct source), the credited original artist, or the version's own artist for versions artists make of their own songs. When only the title is known, candidates are shown as possible matches (at most 50%) and nothing happens automatically.
- **Stronger checks before a candidate counts**: its length must fit the kind of version (a nightcore at 1.25× runs about 0.8 times the original's length; slowed versions are longer; 8D audio keeps the length), the version's own ISRC rules a candidate out, an ISRC from MusicBrainz confirms one, and a release after the version counts against it. Each candidate lists why it matches.
- **The original is linked when it arrives**: when a requested original reaches the library (by its download or any import that matches the wishlist entry), the version is linked to it (made from it, and performing the same song), confirmed when a person confirmed the candidate or the match is confident, otherwise waiting in Version review. A search that finds the original already in the library links it the same way. Versions acquired by reverse discovery are linked to their original when they arrive.
- **Find versions on services** on any track page: searches now for covers, nightcore, remixes and other versions of the song (your reverse discovery types, else common ones), shown under "Other versions on services".
- **Reverse discovery covers every version type** ("music box", "mashup", "extended mix", "demo", "medley", types from modules…), offers only versions that name the original artist, ranks them by how much you play the original, the artists and genres you play and your Discover feedback, and can request the best ones automatically (Settings → Discovery → "Request the best ones automatically"; at most three per refresh, within your limits and the storage quota).
- **Other Versions in groups** on a track page: original recordings, covers, remixes, nightcore and speed edits, acoustic, live, instrumental arrangements and other related recordings, with counts, and each version says it's in your library, whether it's saved for offline, and when its file is unavailable or archived.
- **Administrator defaults and caps** (Settings → Discovery, server): the original mode and per-type modes for people who haven't chosen their own, the lowest confidence automatic actions may use, and the most automatic requests of originals and other versions per person per day and per week. People's own settings can ask for more care, never less.
- **A weekly limit** next to the daily one for automatic requests of originals and other versions.
- Sonara Flow events (for workflows, modules and webhooks): `track.original_discovered` (a candidate for a version's original was found, or the original arrived) and `track.alternative_version_discovered` (reverse discovery found a new version).
- API: `GET /library/missing-originals`, `POST /library/missing-originals/actions`, `POST /tracks/{id}/versions/search`; `POST /tracks/{id}/original/action` also takes `confirm`, `reject`, `ignore`, `unignore`; `GET /tracks/{id}/original` returns the record (`record_status`, `identity`, `established`, `confirmed`, `earliest`, `best_known`, `direct_source`, `last_searched_at`); discovery preferences gain `auto_per_week`, `reverse_acquire`, `original_defaults`, `limits`; settings group `discovery` gains `default_original_mode`, `default_original_overrides`, `min_confidence_floor`, `max_auto_per_day`, `max_auto_per_week`.
- Rewind: a favorite cover artist card (who performed the covers you played most, credited like artist statistics) and a favorite remix card (the remix you played most, with its remixers).
- Rewind: version insights can be turned off one by one under Rewind → Your Rewind (`preferences.rewind.hidden_cards`); saved Rewinds keep them, so turning one back on shows it again.
- Lyrics: the order of lyrics sources is a setting (Settings → Lyrics → Which lyrics win): synced lyrics still beat plain text, and among them the source higher in the list wins.
- Lyrics: lrc.red as an optional source, off by default. Its terms ask every app for a contact email address (sent with each request) and for lrc.red to be credited wherever its lyrics are shown: Sonara links "From lrc.red" in the lyrics panel and the chooser, never writes its lyrics to .lrc files and never shares them to LRCLIB, even when retimed by hand.
- Lyrics: a speed edit's original lyrics can be only suggested instead of kept automatically (`retimed_lyrics: suggest`). The lyrics chooser offers them with how they were retimed ("plays 1.25 times as fast as the original, by their measured tempo").
- Lyrics: when a nightcore, sped up or slowed edit is linked to its original in the library, the original's own stored lyrics are retimed to it (with its timing correction), by the two recordings' measured BPM when both have it, else by their lengths.
- Folders for version types (Settings → Server → Library): give covers, nightcore edits and other versions their own folder template, used for organizing, downloads and the Inbox when it's the track's main version type.
- Sonara Flow triggers: Alternative recording imported, Original recording discovered, New alternative version discovered, Recording relationship established, Recording relationship needs review (also events for modules and event webhooks).
- Sonara Flow conditions: Versions of its song, Relationship confidence (%), Related recording is available.
- Sonara Flow actions: Link recordings (as a suggestion for review, or confirmed by the workflow's owner), Assign recording version, Create relationship review (sends automatic links and types back to the versions review queue), and "Search the music services now" on Find covers, nightcore versions and remixes.
- Smart playlists sorted at random keep versions of one song apart when "separate versions" is on, as the players' shuffle does; smart playlists without version rules keep only the preferred version of a song when you prefer a kind of version.

#### Other additions
- `GET /artwork/{id}/public-link`: a signed link to a cover that works without signing in, so Sonara Desktop's Discord status can show the album cover (Discord loads the picture itself). Absolute when `SONARA_PUBLIC_URL` is set.

### Changed
- **An uploader is no longer taken for the performer**: a YouTube download whose title and metadata name no artist was credited to the channel that uploaded it; it's now "Unknown Artist", so recognition and version detection take a look, and the channel is credited as the uploader. An artist's own "- Topic" or VEVO channel, and the artist yt-dlp reports, still name the performer. A nightcore (or other edit) upload that names no original artist is no longer credited to the channel either. YouTube playlist imports, subscriptions and catalog lookups leave the artist empty in that case. Existing tracks keep their artists and tags.
- **The Inbox imports other versions of library tracks**: a file that sounds like a library track but says it is another version of it (a remaster, a clean, radio or extended edit…, by its title and tags) is imported as its own recording instead of being quarantined or skipped as "already in the library". Copies of the same version are still duplicates.
- **"Detect again" no longer removes MusicBrainz credits**: a detection pass only removes credits of the sources it checked again, and a local pass (or one that can't reach MusicBrainz) keeps what MusicBrainz said. Credits detected before were all recorded as coming from the title; the update relabels the ones only MusicBrainz gives and marks MusicBrainz-tagged recordings for detection again, so the next pass with MusicBrainz enrichment brings back credits an earlier "Detect again" removed (it runs in the background, a few hundred tracks per pass).
- Links someone reviewed stay protected after that person's account is deleted, and the review history outlives the recordings it's about.
- The credits dialog says what's true: uploaders and source channels have roles of their own and aren't made a download's performer.
- Text alone never confirms a link between recordings any more. A cover that names the original artist in its title ("Song (X cover)") used to be linked automatically; it's now a confident suggestion in the review queue until a fingerprint, a tempo or sound comparison, the same ISRC or MusicBrainz recording, or you confirm it.
- A version type whose title evidence goes away (a corrected title) but that another source still backs (a Last.fm tag, a module, the audio) stays as a suggestion instead of disappearing.
- **The "Missing originals" acquisition rule follows each person's preferences**: it acquires only where their mode for the version type is "Acquire", for established originals reaching their minimum confidence (never below the server's floor), within their daily and weekly limits, never a candidate rejected or dismissed, and never for versions or candidates of a type they excluded in their version preferences. Before, it acquired every candidate (including title-only guesses) for anyone who allowed automatic acquisition.
- **Dismissing an original candidate hides it for you and stops it**: before, the candidate stayed on the track page and could still be acquired automatically.
- **Every version is searched for its original in turn**: the hourly pass searches versions never searched first, then the ones searched longest ago, `originals_per_run` at a time (the setting was ignored before, and versions beyond the 500 most recent were never searched).
- **The daily limit counts acquisitions when they were requested**, not when the wishlist entry was made, and also counts the originals rule's requests.
- Automatic original modes (ask, wishlist, acquire) act only on established originals: a candidate found by its title alone (original artist unknown) is suggested, never wishlisted or acquired automatically, unless someone confirms it.
- Until you change your original modes, the administrator's defaults apply; "Restore defaults" in Settings → Discovery goes back to them.
- "Minimum confidence to acquire" is now "Minimum confidence to act automatically".
- Recordings Sonara acquired by itself (any automatic request) no longer start an original search or seed reverse discovery.
- Artist statistics credit the actual performance: a nightcore or sped-up edit confirmed as made from its original now counts for the original's performers, not the channel that uploaded it (its editor), and a recording's performer or cover-artist credits win over its tags. This changes artist statistics for past periods too, and the Rewinds of running periods, all time and custom ranges (saved Rewinds stay as they were until regenerated); it also affects Rewind's top and rising artists, new favorites, the favorite-artists playlist and the quiz.
- Rewind counts songs across versions by confirmed links only, like statistics (suggested links waiting for review no longer count), and a mashup counts for each song it performs.
- Rewind's "most versions" card is now personal: the song with the most versions you played or liked in the period (it used to be the library's song with the most versions).
- Rewind's version mix shows the share of your listening time (it used to be the share of plays).
- The `{original_artist}`, `{performing_artist}`, `{editor}`, `{remix_artist}`, `{version_type}` and `{composition_id}` folder placeholders now come from the track's confirmed versions, credits and song, with the title only filling gaps; `{composition_id}` is no longer always empty. Organizing plans that use them can change; nothing moves until a file is organized.
- Downloads of edits fill `{original_artist}` and `{editor}` from what the upload says.

### Removed
- The server's unused `versions.prefs.spread()` (the player keeps versions apart in shuffle itself).

## [1.4.0] - 2026-11-30

### Added
#### Phase 32 — Lyrics, sound and videos
- **Change lyrics, previewed against the song**: people who edit metadata choose **Change lyrics** in the lyrics side panel, the full lyrics view or a track's menu and see every lyrics the song could use: what's stored now, the file's tags and `.lrc` sidecar, and LRCLIB's records (the exact match and the search results, not just the one an automatic lookup picks), each with its source, whether it's synced word by word, by line or plain, whether its length matches the song, and its first lines. Listing saves nothing. Picking one shows it following the song as it plays, clearly marked as a preview (a song that isn't playing starts after asking, with the queue carrying on after it); the official lyrics don't change.
- **Fix the timing before confirming**: in the preview, move the lines 10 ms, 100 ms or 1 s earlier or later (buttons, or `[` and `]` with Shift for 1 s and Alt for 10 ms), reset with `0`, or tap as a line starts (`T` or the Tap button) and the offset becomes the difference. **Use these lyrics** says what it replaces ("replaces the lyrics edited by hand", "replaces the lyrics from LRCLIB"…) and keeps them with the offset; **Sync it yourself** opens the sync editor with the candidate's text and timings; plain lyrics can be kept as plain or synced in the editor.
- `GET /tracks/{id}/lyrics/candidates` and `POST /tracks/{id}/lyrics/choose` (`metadata.edit`; demo guests refused like lyric lookups). LRCLIB's answers are cached for a track for 10 minutes and go through the lookups' throttle; with LRCLIB off or unreachable the file's lyrics are still listed. A chosen record is fetched by its id when it's no longer cached. Chosen lyrics are locked like a hand edit (lookups and rescans leave them alone; Reset to file goes back) and keep where they came from: LRCLIB's lyrics stay LRCLIB's (never shared back, still reportable) unless the person retimed them by hand, which makes them a hand edit. Audited as `lyrics.choose`.
- **The sync editor shows that holding does something**: the word being held fills up while the key (or the big button) is down, the button says which word is being marked, and a live timeline under the lines shows the song's waveform around the playhead (a time ruler when the song has no waveform yet), the playhead, the word being drawn as it's held, and the words already marked with their text (start markers when tapping or syncing by line). Finished lines are announced to screen readers, not every word.
- **Fixing marks in the sync editor**: select a word or line on the timeline or in the list, move it or its start and end by 10 or 100 ms (buttons; arrow keys on the mark and on its edges, with Shift for 100 ms), drag its edges on the timeline, replay just its line from a second before (playback stops after it), pan or zoom the timeline and click it to seek. A boundary two tapped words share moves for both, and marks never pass their neighbours. Undo covers every fix.
- **Advanced equalizer**: the equalizer is now parametric. It has up to 16 bands, each a peak, low or high shelf, low or high pass, or notch, with a frequency (20 Hz–20 kHz), a gain (±24 dB where the type has one) and a Q. Bands can be added, removed, reordered and switched off. The 10-band graphic EQ stays the default view ("Graphic") and is the same model (a low shelf, eight peaks and a high shelf), so EQs saved before keep working. In browsers, shelves have a fixed slope (Q 0.71), and the editor says so instead of offering a Q that wouldn't be heard.
- **Response curve editor**: the curve uses the same biquad formulas the browser plays. Drag a band to change its frequency and gain (the graphic view keeps frequencies fixed), scroll over it to change its Q, or focus it and use the keyboard (arrows, Page Up/Down, Shift for bigger steps). Every value can also be typed exactly. While music plays, the music's spectrum shows behind the curve (not with reduced motion). When a song's EQ is added on top of the default, a dashed line shows the two together.
- **EQ preamp, auto gain and A/B**: an EQ preamp (separate from normalization's), a warning with a one-click "Lower the preamp" when boosts can clip, **auto gain** that lowers the level by the curve's highest point so nothing goes over 0 dB, and an on/off switch to compare with no EQ at all (in the player's sound menu too).
- **Presets**: the built-in presets as before, plus presets you save, rename and delete (`/me/eq-presets`, up to 100). **Import** Equalizer APO / AutoEq "Parametric" text (`Preamp:` and `Filter n: ON PK|LSC|HSC|LP|LPQ|HP|HPQ|NO … Fc … Gain … Q …`, also `BW Oct` and kHz). Every line that can't be read is listed with the reason, and the rest is imported. Shelf Qs that browsers can't play are noted. You can also import Sonara's own JSON files, and keep an import as a preset. **Export** downloads a JSON file or copies Equalizer APO text.
- **A song's own EQ**: any song can have its own EQ, used **on top of the default** (both in series) or **instead of the default**. You choose per song and can change it later. Open it from the player's sound menu while the song plays ("Give this song its own EQ" / "Edit this song's EQ"), from the song's menu (Equalizer for this song…) or from Settings → Playback → Songs with their own EQ, which lists them with Edit and Remove. "Use the default for this song" removes it. The sound menu says whether the playing song uses the default EQ or its own, and how. Kept on the server per person (`/me/track-eq`, migration 0051), so it follows you to every device. Deleting a song or a person removes it, and the data export includes presets and songs' EQs.
- **Each song keeps its own sound through crossfades**: the audio engine now runs one chain per deck (default EQ → the song's EQ → auto gain's trim). The outgoing and incoming songs each keep their EQ while they overlap. Changes while a song plays glide (`setTargetAtTime`); adding, removing or retyping bands crossfades between two filter chains, so nothing clicks. Songs' EQs are fetched ahead (the current and the next song in one request), cached and asked again after ten minutes. When Sonara can't be reached, songs play with the default EQ.
- The default EQ is stored in `preferences.playback.eq` and checked on save like presets and songs' EQs. Players from before Phase 32 (Sonara Desktop until it syncs) still read and write the 10 graphic gains, and a save from them no longer drops a parametric EQ they didn't change.
- **The song keeps playing into its music video, and back** (32e): opening the playing song's video no longer pauses it. The video starts muted at the matching moment (the same recording: the song's position plus the link's sync offset; a different version: from the start). Once it really plays (its time moves with the clock and frames are shown, not just "can play"), it's unmuted while still silent and lined up within about 40 ms of the song (a seek, then short speed nudges of at most 10 %, for videos from Sonara); then the song crossfades into the video's sound over 0.4 s and its deck pauses silently. The player bar keeps saying "playing", its time and the lyrics follow the video, and play, pause, seek and next control the video. If the video fails or stalls before it takes over, the song simply keeps playing (and the usual message says why).
- **Back to the song without a gap**: Back to audio (or Esc, or the video button) starts the song muted at the video's moment, lines it up and fades it in while the video fades out. A video of a different version resumes the song where it was when the video took over; Next goes on with the queue instead. At the video's end the queue goes on without a gap, crossfaded when you crossfade songs (the next song is buffered while the video ends); repeat one plays the video again; "sleep after this song" stops there.
- **The video sounds like the song**: its sound goes through the player's sound chain, so the volume, mute, equalizer, normalization (the song's) and the chosen output device apply to it and the level doesn't jump at the handoff. The video's own mute button is the player's mute. Watching a video of the same recording counts as listening to the song. A video streamed directly from storage needs CORS on its bucket for this, and plays through Sonara otherwise (`proxy=1`), like songs.
- **YouTube, best effort**: YouTube's player starts muted (`mute=1`), is lined up with seeks to within about 150 ms, and takes over once it says it's unmuted, its volume fading in while the song fades out; if YouTube keeps it muted, the song carries on and the video plays muted beside it. Vimeo and Dailymotion keep pausing the song when they open (their players aren't driven here), and so do videos of another track opened from its Videos panel.
- If the browser refuses sound for the video (no click on the page yet), the song carries on and the video plays muted beside it until you unmute it or press play on it; anything you do on the video before it took over (play, unmute, move its position) makes it take over at once, and pausing it pauses the song.
- The video stage says "Syncing with the song…", "Switching to the video…" or "Back to the song…" over the picture while that happens, and exposes the handoff's phase as `data-handoff` (`loading`, `syncing`, `fading`, `video`, `returning`, `ending`; `off` without a handoff).

### Changed
- The lyrics panel's source line says **· Chosen** for lyrics someone picked from another source (they're locked like a hand edit).
- The sync editor's review step plays a line and stops after it instead of playing on, and its nudges moved into the shared fixing controls (start, end, the whole mark, or everything).
- The Sonara registry and the official and community module directories are the Sonara project's by default, even without `docker-compose.yml`, and Settings → Modules → Directory shows them as Official. Forms for a directory that's off start from the official values ("Fill in the official values" on every directory). An address variable set to nothing still turns its directory off, and a directory set in the environment takes its keys from its own variables only. `docker-compose.yml` now passes all three; the community directory is `community.json` in Sonara-Registry (signed with the official key), not `registry.json`. `GET /modules/directories` adds `source: default`, `environment_source`, each directory's `default` and the `defaults` map.

## [1.3.1] - 2026-11-30

### Fixed
- Search failed with “An unexpected error occurred.” for anyone with recording version preferences (prefer originals or chosen versions, hidden versions, explicit or clean, versions shown separately): the search asked Postgres to round a floating-point rank to two places, which it can’t. It rounds a numeric rank now.

## [1.3.0] - 2026-11-30

### Added
#### Phase 31 — Sonara Storage
- **Storage providers and locations** (foundation): media can live on S3-compatible services (Amazon S3, Cloudflare R2, Backblaze B2, Wasabi, MinIO, Garage, Google Cloud Storage's XML API with HMAC keys, others) and on SMB/CIFS or NFS shares mounted into the container, next to the server's own disks. A provider is an account or endpoint with its credentials; a location is a bucket and prefix, or a folder, with its mode, quota, priority, tier, media types, streaming mode, limits, prices and health. Every library root now has a location ("This server" for folders), so a server without remote storage works exactly as before. API under `/api/v1/storage` (see docs/API.md, "Storage"); permission `storage.manage` (administrators); migration 0049 creates all the storage tables and gives each existing library root its location.
- **Connection tests** before a location can be enabled: the endpoint, the credentials, listing, writing, reading back and a ranged read of a test object, a temporary link fetched with a Range header, a server-side copy and cleanup. What the provider really supports (checksums, versioning, CORS, multipart, conditional writes) is detected and stored; S3-compatible services aren't assumed to behave alike. Tests of a provider and location that aren't saved store nothing.
- **Credentials stay on the server**: entered keys are encrypted with Sonara's secret key, or read from environment variables or secret files (Docker/Kubernetes) when used and never stored. No response, log line, audit entry or error shows them (validation errors on storage routes don't repeat what was sent). Credentials rotate safely: add one, test it, activate it, and the old one retires.
- **Safe endpoints**: https only, every resolved address checked, cloud metadata and loopback addresses always refused, private networks only when both the storage setting and the provider allow them; a private CA certificate can be trusted (TLS checks are never turned off). New settings group `storage`; `SONARA_STORAGE_LOCAL_BASES`, `SONARA_STORAGE_SECRET_PATHS` and `SONARA_STORAGE_ALLOW_LOOPBACK` (development and tests only) in `.env.example`.
- **Provider outages don't spread**: each location has a circuit breaker; after repeated failures Sonara stops waiting on that provider and answers at once, checks it again with growing pauses, and tells administrators when it becomes unavailable and when it recovers (events `storage.provider_unavailable` and `storage.provider_recovered`). Locations are probed every few minutes (`storage.health`), with 30 days of health history.
- **Usage counting**: requests and bytes per location per day (`storage.usage_flush`), stored bytes refreshed daily with a quota warning (`storage.quota_exceeded`), stale multipart uploads cleaned up daily. Seven new storage events reach Sonara Flow, modules and event webhooks (module protocol regenerated).
- **Remote music libraries**: a library can live in a bucket. Add it with a tested, enabled storage location (`POST /library/roots` with `storage_location_id`); it's read-only when the location is, and only a writable one can be managed. Scans list the bucket page by page and read each file's tags with a few ranged requests, so only a small part of every file is downloaded; `.lrc` lyrics and folder covers are found in the same listing. Incremental scans skip unchanged objects (size, ETag, modification time) without reading them, keys registered as copies of other files never become new tracks, and a listing that fails, or comes back empty while the library has files, never marks anything missing. Requests follow the location's rate and concurrency limits. `library.scan_object` updates one object at a time (for provider event notifications); the scheduled scan covers remote libraries too.
- **Remote files everywhere audio is used**: analysis and fingerprints download a file to a staging folder for the moment, within the location's "fetch for analysis" choice and the daily background download budget, and try again later when they can't; recognition, compilations and quiz clips work the same way. Downloads, the Inbox and compilation parts upload new files to a remote library (verified, then cataloged from the local copy), after storage routing chose the library; the Inbox never downloads library files to compare checksums, and undoing an import brings a moved file back before its object goes. Organizing inside a managed remote library copies on the server, verifies, switches the catalog entry (same ids) and deletes the old object, with its `.lrc`. Duplicate merges back up a remote file (verified) before it leaves the library, and restoring puts it back. Playlist exports with absolute paths write `storage://<location>/<key>` for remote files, and M3U imports match them. Flow's file check asks the storage instead of the disk. New music videos go where storage routing sends videos.
- **Bucket notifications**: a location that holds a library gets an event address (`POST /storage/locations/{id}/events?token=…`) for MinIO, Ceph or Amazon S3 (also through SNS, whose subscriptions are confirmed only for Amazon's own addresses). New and removed objects are picked up with a single-object scan instead of waiting for the next scan. The token is checked in constant time, bodies are limited to 1 MB, and wrong tokens and floods are slowed down.
- **Playing music from remote storage**: songs on S3-compatible locations play and seek like local files. They stream through Sonara with range requests (seeking, resuming after a dropped connection, `HEAD`, `If-Range`), reading only a few chunks ahead of the player, or, for locations set to stream direct, the player is sent a short-lived link to the file after Sonara has checked it may play it (`proxy=1` keeps the stream on Sonara). Copies are tried in order: the copy preferred for streaming, this server's cache, the primary copy, other copies; a location that's down is skipped at once, so a cached or replicated song keeps playing during an outage and other songs never wait for it. When no copy can be read the stream says so (`503 media_unavailable`, or `409 media_archived` with the restore state) and nothing is marked missing. Transcodes of remote files are made from the cache or a temporary download, and a new version of the file gets a new transcode. Parts of compilations, Rewind quiz clips and music videos on storage locations work the same way.
- **Direct streaming, set up entirely from the web**: choosing direct or automatic streaming for a location is all it takes. The web server now sends the pages' Content Security Policy itself and adds the storage addresses those locations use (asked from `GET /storage/media-origins` with the visitor's session at each page load; the gateway keeps the same policy for everything else), so nothing has to be set in the environment; the optional `SONARA_CSP_MEDIA_ORIGINS` (web and gateway, passed by `docker-compose.yml`) adds more addresses. The location's Streaming tab sets the bucket's CORS rule for the addresses people open Sonara from (this page's address filled in, more can be added; `SONARA_PUBLIC_URL` is added when set but no longer needed), and its direct playback check (`POST /storage/locations/{id}/direct-check`, a short-lived link to a short silent WAV) tells whether the browser can play from the provider, what's missing, and when a reload is all that's left.
- **Where a song is stored**: `GET /tracks/{id}/storage` (administrators) lists a track's primary copy, its other copies with their state, verification and restore status, and its cache entry. On servers with remote storage, track lists say whether each song can be played now (`availability`: available, cached, unavailable right now, archived, missing), with one query per page; servers that store everything locally don't send it and make no extra query. `/stream-info` adds how the stream is delivered (local, cached, proxied or direct) for the player to recover from failed streams.
- **The storage cache** (Settings → Storage → Cache): remote music is kept on this server when it's played, pinned, prefetched or transcoded, so it plays without another download and keeps playing while its provider is down. Pinned files are never removed to make room; otherwise the least recently or least often used files go first, within a size limit and a minimum of free disk space, and files nobody used for a while expire. A copy is used only while it matches the file at the provider, downloads are checked before they're used, one file downloads once even when several requests want it, and the cache folder is checked against its index after a restart. It's never scanned as a library.
- **Cache policies** download ahead of time: frequently played and recently played music, favorites (one person's or everyone's), a playlist, an artist or an album, by priority, within each location's daily background download limit. Pin or unpin a track, an album, an artist or a playlist; see every cached file with its reason, size and use, and evict files by hand. Administrators get a notification (and Sonara Flow the `storage.cache_threshold_reached` event) when the cache is almost full.
- **Routing rules** decide where content goes: place new audio (lossless rules before audio rules), archived duplicates and compilation originals, artwork, backups, downloads in progress and the transcode cache (these two only on local folders) on a location; copy files to another location right after they're imported or on a schedule; or move them on a schedule (tiering, e.g. "not played in 30 days → cold storage"). Conditions use Flow's operators over format, bitrate, size, lossless, genre, artist, album, library, recording version, play count, last played (periods in seconds), favorite, custom tags, age, where a file is stored and its tier, and the destination's free space. A location is skipped while it's disabled, unavailable, read-only, full or doesn't take that content. Rules can be previewed against the library and run now. `GET /storage/rules/fields`, `/storage/rules`.
- **Migrations** move music between locations without rebuilding the library: tracks and files keep their ids, so playlists, likes and history don't notice. Each file is copied (server-side when the provider can), verified by SHA-256 (never by a multipart ETag), switched in one transaction, checked by reading the new copy, and its original kept (or deleted when asked, only once the copy is verified and never on read-only locations). Estimates show what's needed and whether it fits; jobs can be scheduled, paused, resumed, cancelled, have failed files tried again, and be rolled back while the originals are there. A destination that goes down pauses the job instead of failing it. A library is created on the destination when it has none. `/storage/migrations`.
- **Replication** keeps extra copies of files on other locations (secondary, backup or replica) without ever creating another song; readers fail over to them, and one can be preferred for streaming. Copies can be deleted (audited) and archived ones restored. `/storage/replications`, `/storage/copies/{id}`, `POST /tracks/{id}/storage/restore`.
- **Integrity checks** verify stored copies with the provider's SHA-256, a read-back or the size, on request or a daily sample (`storage.integrity_sample`); failures are marked, reported (`storage.integrity_failed`) and tell administrators, and nothing is deleted. `/storage/integrity`.
- Artwork routed to a location is uploaded in the background and served from a local read cache; backups routed to a location are uploaded after they're written (without the secret key unless `storage.remote_backups_include_secret_key`), downloaded and restored from there (`sonara restore --backup-id`), and pruned there too; the backup setting `keep_local_copy` (off) also keeps the file in the backup folder. Archived duplicates are put back from their location. The activity button gains "Storage jobs" (what moves or copies now, with progress, and integrity checks that failed). Periodic `storage.jobs` (every minute) starts due jobs and rule runs, polls restores and hands stalled jobs to another worker.
- **Storage adapters from modules**: a Sonara module can provide a kind of storage (the manifest's `storage` section, with the new module permission `storage:adapter`; the `storage_integration` capability is now supported). Its adapters appear next to the built-in flavors while the module is enabled and allowed, with a settings form from the adapter's `config_schema`: secret settings are stored encrypted in the provider's credential and never shown again, the others are the provider's options. Sonara signs every call, sends the location's settings with it, streams reads and uploads through itself (with a checksum the module verifies), and treats the module like any other provider: connection tests, circuit breaker, usage counts and limits. A module that is switched off, paused or no longer allowed makes its locations unavailable at once (never their files missing), and a module whose adapters are in use can't be removed. The official WebDAV, SFTP and Azure Blob Storage modules use this; the module protocol (`docs/module-protocol-v1.json`) has a new `storage` section.
- **Usage and estimated costs** (`GET /api/v1/storage/usage`): per location and day, stored data, uploads, downloads, class A and B requests, cache hits and misses, replication and migration traffic, with costs estimated from the prices you enter on each location (per GB stored per month, per GB downloaded and uploaded, per 1,000 requests of each class; minimum storage days shown as a note), a month-to-date estimate and a projection for the month. Always labelled estimated: Sonara counts for itself and never reads a provider's bill. Includes the cache hit ratio.
- **Cost and traffic warnings**: a monthly cost warning and a daily download limit per location notify administrators once per crossing (checked hourly by `storage.costs`). With "restrict background work", the location's prefetching, replication, migration, integrity sampling and downloads for analysis pause until it's back under its limits (a new day, a new month, or higher limits); playback is never restricted.
- **Storage reports** (`POST /api/v1/storage/reports`): a JSON and a CSV file with every location, 30 days of usage and estimated costs, health, cache and job summaries, without credentials, downloadable by administrators.
- **Sonara Flow storage nodes**: triggers for the seven storage events now describe their payloads (`trigger.location.name` and so on); conditions "Stored on location" (`track.storage_locations`), "Cached locally", "Has a verified copy elsewhere" and the lowest free space among locations (`system.storage_free_bytes`); "Not played within a period" is `listening.last_played` with "not in the last"; the check "Storage location has space" for one location; and the system actions move, copy and replicate media to a location, cache, pin and evict cached media, verify integrity, restore archived media, pause acquisitions and generate a storage report (all need `storage.manage`, all simulated in test runs). Exporting a workflow removes its storage locations, like other ids.
- **Storage settings** (Settings → Storage, for people with "Manage storage", `storage.manage`), with its own sub-navigation (Overview, Providers, Cache, Usage and costs, Rules, Migrations, Replication, Integrity):
  - **Overview:** every storage location with its provider and type, purpose (music library or general storage), tier, health (healthy, degraded, unavailable or not checked yet, with the error and since when), used space against its quota, whether it's enabled and its last test; alerts for unavailable locations, exceeded quotas and paused background work; the `storage` settings (private network endpoints with what turning them on risks, health checks and the wait before retrying an unavailable location, signed link lifetime, temporary download space and daily download budget, scan rate, daily integrity sample, read-back verification, and whether remote backups include the secret key). A server with only library folders says "Music is stored on this server".
  - **Add a storage location**, a wizard: choose this server (a folder or a Docker-mounted SMB/CIFS or NFS share), an S3 service (Amazon S3, Cloudflare R2, Backblaze B2, Wasabi, MinIO, Garage, Google Cloud Storage through its S3 interface, other S3-compatible), a module's storage, or a provider already added; the connection and credentials from the type's own fields (an access key and secret, environment variable names, or secret files; a custom CA, timeouts and retries under Advanced); the bucket (chosen from a list when the provider allows), prefix, purpose and access; a connection test that shows each step with its result, time and detail, the detected capabilities, problems and warnings; tier, priority, quota, the content it accepts (content that can't be stored there is explained, not offered), streaming through Sonara or directly (with what each means), signed link lifetime, storage class (marking classes that need a restore), limits, caching and optional prices and warnings ("Estimated costs use your prices; Sonara can't see your bill"). Saving creates the provider and the location switched off and tests it; Enable needs a passing test, and a library location can then be added as a music library. Secrets go in password fields, are never shown again and are never kept in the browser.
  - **A location's page:** health with a response-time history (7 or 30 days, failed checks marked, also as a table), usage with Refresh usage, capabilities, Test again, Enable and Disable; its settings; streaming, with "Check direct playback", which loads a tiny test file from a signed link in this browser and tells a Content Security Policy block (with the exact `SONARA_CSP_MEDIA_ORIGINS` value for the gateway) from a missing CORS rule (with "Configure CORS" where the provider allows it); provider event notifications (an address shown once, and how to set up MinIO, other S3 servers and Amazon S3 through SNS); and deleting it, which names what still uses it.
  - **Providers:** each account with its type, locations and active credential (only the last characters of an access key, or the names of variables and files); its connection settings; credential rotation (add a new credential, test it, activate it; the old one is retired and can then be deleted). The built-in "This server" is read-only.
  - **Cache:** used space against the limit, free disk space, files, pinned, downloading and the 7-day hit ratio; Prefetch now and "Evict everything not pinned"; policies (frequently played, favorites, a playlist, an artist, an album, recently played) with search pickers; the cached files with search, a pinned filter, Pin, Unpin and Evict; the `storage_cache` settings, including least recently or least frequently used eviction.
  - **Usage and costs** over 7, 30 or 90 days per location: stored, uploaded and downloaded data, write and read requests, cache hit ratio, replication and migration traffic, estimated cost per day, month to date and for the whole month (always labelled as estimates), warnings and limits, and whether background work is paused; "Download a storage report".
- **Library folders** on storage locations: "Add a library" offers a folder on this server (as before) or a storage location (enabled locations not holding another library, with a link to add one) to people who manage storage. Each folder shows where it's stored (on this server, or remote with the provider type, the location and its health); a remote folder shows its location instead of a path and isn't reported as a missing folder. The home page, the acquisition destination and the user restrictions show remote folders the same way.
- **Routing rules** (Settings → Storage → Routing rules, `storage.manage`): rules that place new content on a storage location, keep a copy of it on another one, or move existing content there on a schedule (how tiering works, for example music nobody played in a year to cold storage). Each rule has a content type (content that can't be routed, such as lyrics files, analysis data and waveforms, is listed with the reason instead of offered), conditions built from all/any/not groups over format, size, plays, last played and the other storage fields (sizes with units, periods for "within the last"), a destination with its tier, the kind of copy, a schedule, and for moves whether to delete the source (off by default, with a warning). Rules are checked from the top and reordered with arrows; Preview shows how many files match, their size and examples; Run now creates the job and links to it.
- **Migrations** (Settings → Storage → Migrations): a history filtered by state, and a "New migration" wizard: choose tracks, albums, artists, playlists, library folders, storage locations or everything (optionally only files that match conditions), the destination, how copies are checked, whether to delete the source (off by default; not offered for read-only storage) and when to start. Sonara estimates first (files, size, by source, room on the destination, files already there, problems, examples) and nothing moves until you press Start or the scheduled time comes. A migration's page follows its progress live, with Pause, Resume, Cancel and Roll back where they apply (each explained before it runs), and lists its files with their errors. The source is removed only after the new copy is verified, and only when the migration was set to.
- **Replication** (Settings → Storage → Replication): the same history, wizard and pages for keeping extra copies, as secondary copies, backups or read replicas. Copies never show up as separate songs.
- **Integrity** (Settings → Storage → Integrity): checks and failures in the last 7 days, the last check, results filtered by result and location, and "Verify now" for a location or for some music, everything or a random sample.
- **Storage on the track page** (administrators): whether the track can be played now, its primary copy and every other copy with location, tier, kind, state and when it was last verified; prefer a copy for streaming, remove an extra copy (never the primary), restore an archived copy for a number of days (restore status only when the provider reports it); whether it's in the server cache, with Keep in the server cache and Remove from the server cache; Move to storage… and Copy to storage….
- **Storage menu**: track, album, artist and playlist menus, and the toolbar for selected tracks, have a Storage submenu for administrators: Keep in the server cache, Remove from the server cache, Move to storage… and Copy to storage… (pick a destination and options; the migration or replication opens on its page for its estimate).
- **Unavailable music** stays in track lists: a track stored on a location that can't be reached right now is dimmed and marked "Unavailable" ("Stored on a location that’s unavailable right now"), an archived one "Archived" ("Archived: restore it to play"). Playing one skips to the next track with a message saying why. Tracks kept in the server cache play normally and aren't marked. Servers that store everything locally show nothing new.
- **Playing remote music**: when a direct stream from storage fails before it plays (the gateway's content security policy or the bucket's CORS blocks it), the player tries once more through Sonara (`proxy=1`) from the same position; when one fails after it started (its signed address expired), the player asks Sonara for a fresh address and carries on where it was. Offline downloads always go through Sonara. The player's audio elements now load in CORS mode, because they feed Web Audio (normalization, the equalizer, visualizers): streams from Sonara itself are unaffected, and direct streaming from a bucket needs that bucket's CORS (Configure CORS on the location page), otherwise it falls back to `proxy=1`.
- **Activity**: a "Storage jobs" row for administrators while migrations or replications run or wait (the running one by name with its progress, for example "Moving 1,204 files to Archive · 34%") or integrity checks failed in the last day.

#### Other additions
- **Module directories set on the website**: Settings → Modules → Directory → Directory addresses sets the Sonara registry (with a "Fill in the Sonara registry" button), the official and the community directory, with their signing keys and the official key, instead of `SONARA_REGISTRY_URL`, `SONARA_REGISTRY_PUBLIC_KEY`, `SONARA_OFFICIAL_PUBLIC_KEY`, `SONARA_OFFICIAL_MODULES_URL`, `SONARA_COMMUNITY_MODULES_URL` and their keys. Those variables still work as starting values (`docker-compose.yml` sets the official registry there); a directory set on the page replaces them without a restart, and "Use the server's setting" goes back. Addresses and keys are checked before they're saved, changes are audited, and a new key is checked at once instead of after the six-hour cache. `GET /modules/directories`, `PUT` and `DELETE /modules/directories/{kind}` (`system.manage`).
- Explicit songs show an "E" next to their title in the player bar, the mobile mini player, the side panel's Now playing and the full-screen player, as in track lists.
- The audio engine can play on a chosen audio output (speakers, headphones, an audio interface), also when the sound goes through the equalizer. Sonara Desktop offers the choice in its Settings and Connect menu; the choice stays on that computer, and an output that's unplugged falls back to the default until it's back. The web UI doesn't offer a choice of its own yet.
- **Sonara Desktop** support. In the new desktop app ([Open-Sonara/Sonara-Desktop](https://github.com/Open-Sonara/Sonara-Desktop), Windows first), the web UI registers with Sonara Connect as a desktop device named after the computer, and tells the app what's playing for its tray menu and taskbar buttons, whose play/pause, next and previous work like the player bar's (also while controlling another device). The app is called "This computer" in the device menu, and wherever the web UI would say "this browser" it says "this computer" or "this app". A desktop app that connected before its server had this version, and so was registered as "Chrome on Windows", replaces that device with its own. In a browser nothing changes.
- **API keys on the website** (Settings → Integrations → API keys, administrators): the keys for Last.fm, AcoustID, AudD, ACRCloud, Jamendo, TIDAL (with its catalog country), SoundCloud, the MusicBrainz contact and the single sign-on client secret are entered on the page instead of in `.env`, each with what it enables and where to get one. They also appear where they're used: Recognition, Single sign-on and TIDAL's settings, and services that are "Not set up" link to them. Secrets are stored encrypted with Sonara's secret key and never shown again (Saved, with Replace and Remove). Environment variables still work and win; the page shows such a key as set by the server's environment. Before, these keys could only come from environment variables, which `docker-compose.yml` didn't pass to the containers. `GET`/`PUT /settings/service-keys`; stored in `system_settings` (`service_keys`), no migration. `SONARA_TIDAL_COUNTRY` no longer defaults to `US` in the configuration (an empty country still means US).
- **Activity** in the top bar, next to the notifications: one button for what Sonara is doing in the background. It shows how many things are in progress, and its panel has a row each for downloads (how many are downloading, queued, waiting or to approve, the one downloading now with its progress), library scans (the library being scanned and the files checked, or when the last scan finished), your imports, subscription syncs and compilation imports, Inbox sorting, automations (with the approvals waiting for you) and backups. Each row opens its page. Everyone sees only what they may see elsewhere: downloads for people who can request them, scans for people who can start them, backups for administrators. Downloads and scans always have a row; the others show up while something runs, waits or failed in the last day. `GET /me/activity`.

### Changed
- `docker-compose.yml` turns the Sonara registry on: the official modules, themes and templates (Listening Journal, Shazam recognition, Spectrum, Midnight, Nocturne, Paper, Ultraviolet, the layout, smart playlist, organization and workflow templates) show up in Settings → Modules, Settings → Themes and the template galleries, marked Official, with nothing installed automatically. Before, the compose file didn't pass `SONARA_REGISTRY_URL`, `SONARA_REGISTRY_PUBLIC_KEY` or `SONARA_OFFICIAL_PUBLIC_KEY` to the containers, so a stack (Portainer included) couldn't turn the registry on even with them set. An empty `SONARA_REGISTRY_URL=` turns it off; a registry of your own needs its address and `SONARA_REGISTRY_PUBLIC_KEY`. Servers still on 1.1.0 list the nine workflow templates as entries they couldn't read (1.2.0 and newer show them, or say they need a newer Sonara).

### Fixed
- SoundCloud no longer shows as "Limited" in Music services once its app credentials are set.
- A recently played playlist without a picture of its own shows the mosaic of its albums' covers on Home, as in Your Library, instead of an empty cover.
- When a song ended, the player could start it over: at the end of the queue it then paused and played it many times a second, freezing the page, and otherwise it played next to the next song. The audio engine no longer restarts a song that has ended (the browser reports its last position just before it says the song ended), and a late "play" or "pause" event from the audio element no longer flips the player when the element has changed since.

## [1.2.0] - 2026-11-29

### Added
#### Phase 29 — Sonara Flow
- **Sonara Flow**, the automation engine: workflows are graphs of triggers, conditions, logic, data transformations and actions that run in the background on their own worker queue (`flow`), so playback never waits for them. Workflows are personal (they act as you), shared with people or roles to view, run or edit (they still act as their owner), or system workflows for administrators. Each has an autosaved draft and immutable published versions; every run uses the version it started on. API under `/api/v1/flow` (see docs/API.md, "Sonara Flow"); tables in migration 0047, and migration 0048 for one-folder scans, the `automation` scan trigger and `download_jobs.automatic`.
- **Triggers:** every Sonara event, each with an optional filter checked before anything is recorded. Library: track discovered, imported, removed, identified or not identified, metadata updated (also for undo, album and artist edits and recognition), genre assigned, duplicate detected, analysis completed, missing file detected, original recording missing, alternative recording discovered, new album, new artist, scan started or completed. Acquisition: download requested, started, completed or failed, approval requested, playlist sync completed, new entries of monitored playlists, new authorized sources for wishlist entries. Playback: track started, completed, skipped or paused, queue finished, playback moved to another device, listening milestones (a track's 10th, 25th … 1000th play; 1, 10 … 10000 hours of listening). You: track liked, track disliked ("Don't recommend"), playlist created or changed, track added to a playlist, artist followed, preferences changed (which ones, never their values). System: Sonara started, scheduled maintenance finished, storage running low, backup completed, integration unavailable, module installed or updated, background job failed. The 31 new hook events reach modules and event webhooks too (module protocol regenerated). Also schedules (every few minutes, hourly, daily, weekly, monthly, once, or cron, in a time zone; missed runs after downtime run once; the trigger's settings show its next and last run), manual runs on a track, album, artist or playlist, signed incoming webhooks (`POST /flow/hooks/{token}`; publishing shows each new address once, with a copy button, and the trigger's settings make a new one that stops the old), and API requests with a key that has the new `flow:run` scope ("Run workflows" in Settings → Developer).
- **Conditions** with nested and/or/not, case-insensitive text matching and safe `*`/`?` patterns, on music metadata (genre and parent genres, subgenre, mood, activity, language, release year, recording version, explicit, custom tags), audio (BPM, key, codec, bitrate, sample rate, bit depth, file size, audio quality from hi-res lossless to low-quality lossy, fingerprint and metadata confidence), the library (exists locally, is a version, original exists, music video, duplicates, album complete, in a playlist, in a library folder, which details are missing), listening (play and skip count, last played, favorite, rating, listening time, frequently played artist; your own, or server totals in system workflows) and the system (free disk space, download queue, workers, available music services, time, day, permissions). **Expressions** (`{{ track.title | upper }}`, `{{ trigger.track.bpm }}`, `{{ system.free_bytes }}`) in a small language of Sonara's own, never Python or JavaScript, with limits so hostile input can't run code or hang. Tracks, albums, artists, playlists, downloads, devices, subscriptions, people and library folders resolve from events, read only when used.
- **Logic:** If/else, Switch, Filter, For Each (items at once, up to a limit), Parallel (branches at once), Merge (wait for all or the first), Wait, Wait Until, Approval (people with a permission or chosen people decide, in the notification center; it expires if nobody does), Stop and Sub-workflow; Set variable and text, pick, list, math and date transformations.
- **Actions** run Sonara's own services, with the same checks as doing it by hand: every action declares the permission it needs and where it may be used (scans, file moves, the Inbox quarantine, pausing downloads and backups only in system workflows), test runs say what each action would do without changing anything, and system workflows name the person whose playlists, devices or wishlist an action uses ("For whom").
  - Library: scan every library, one library or one folder of it; identify a recording by its sound; fingerprint, analyze and refresh metadata; assign genres and moods; add and remove tags; update and lock metadata fields (locked fields are left alone unless a step may change them, and every change is in the metadata history); organize a file or move it to another managed library (verified move, nothing deleted, never into read-only libraries); flag a recording for the metadata review; move a file the Inbox left behind into quarantine.
  - Discovery (find the original recording, other versions, music videos, related artists, similar tracks and an album's missing tracks; add to wishlist), whose lists feed For Each. Acquisition (queue an authorized acquisition by link, search or wishlist entry; request approval; retry; cancel; change priority; pause and resume the queue; synchronize a subscription): downloads requested by workflows are marked automatic and never skip the authorized sources, even for an administrator's workflow; whether they wait for approval follows the person they're for, as if that person asked; they count toward the workflow's daily acquisition limit.
  - Playlists (create, add and remove tracks, refresh a smart playlist, duplicate, export to the data folder, create a folder, set or reset the cover from a track's artwork; only the owner's playlists or ones they may edit) and playback through Sonara Connect on the owner's own devices (start a track, list, album or playlist, add to queue, play next, pause, resume, volume, shuffle, repeat, transfer).
  - Notifications (in-app; Discord and generic webhook messages through your stored webhooks, chosen by id; administrator alerts; manual review requests) and system actions (library report, audio integrity checks, backups, integration health re-checks, "less like this" feedback, run another workflow). No email action: Sonara has no email sending.
- **Runs are durable:** every step is stored, waits and approvals hold no worker, a restart picks up interrupted steps, failures retry with growing pauses, and a failure can follow the node's error output instead of failing the run (a workflow's settings choose whether a failure after the last retry stops the run or lets other branches finish). Test runs simulate actions and change nothing.
- **Protection against runaway automation:** events caused by a workflow don't start workflows unless that's turned on, and then a chain stops at a maximum depth or when a workflow would start again in its own chain; duplicate events start one run; hourly run limits, cooldowns, concurrency, per-run limits on actions, time and loop items, and daily acquisition limits; a workflow that fails 5 times in a row or keeps hitting its hourly limit is suspended and its owner told; warnings when workflows could start each other in a loop; an emergency stop. Run history is kept 30 days (failures 60).
- New permissions "Use automations" (`flow.use`: administrators, library managers and standard users) and "Manage automations" (`flow.manage`: administrators); settings group `flow` (limits, on/off, emergency stop); notification category "Automations"; demo guests can't use Flow. Events delivered to modules and event webhooks carry `origin` when a workflow caused them.
- **Export and import:** a workflow exports as `<name>.sonara-flow.json` without its secrets, this server's ids (webhooks, devices, playlists, people, folders, library roots, subscriptions, other workflows) or anything about its owner; the file lists what it needs (permissions, modules) and what has to be chosen again. Importing checks the file strictly and creates the workflow switched off and unpublished, with a review: the permissions it uses (and which you lack), what it can't undo (its "permanently delete" and "change locked metadata" options are turned off), what it sends outside Sonara, missing modules and the fields to fill in. Imported workflows never run before you review, publish and turn them on (`GET /flow/workflows/{id}/export`, `POST /flow/import`).
- **Workflow templates** (`/flow/templates`): the registry gets the template kind `workflow` (its content is a workflow file), listed with the official ones (signed with the Sonara project's key, "Signed" badge) first, with their tags and the permissions and modules they need (missing modules are named, with a link to Modules for administrators). "Use" makes your own switched-off copy and shows the same review as an import before opening it (`GET /flow/templates`, `POST /flow/templates/{id}/use`); without a registry the page says so. The official templates live in Open-Sonara/Sonara-Templates; `uv run python -m sonara.services.flow.portable FILE` checks workflow files against a server's nodes.
- **Module nodes:** modules can add workflow triggers and actions (manifest section `automation`, permissions `automation:triggers` and `automation:actions`): a module starts workflows with its own events (`POST /api/v1/modules/self/automation/events`, rate-limited; events about a person only for people who share their activity with modules), and workflows call its actions with signed requests, with a timeout, retries and a size limit; in test runs only actions that support dry runs are called. Their nodes disappear (with a reason) while the module is disabled. The module protocol description (`docs/module-protocol-v1.json`) has the details.
- **Flow** (`/flow`, in the account menu and on Music management, for people with `flow.use` or `flow.manage`): "Mine" (including the workflows you shared, marked "Shared by you"), "Shared with me", and for `flow.manage` the system's and "Everyone's", with search. Each row shows its trigger, whether it's on, its last run, runs and failures in the last 24 hours, "Suspended" with the reason, "Draft changes not published", loop warnings and where it came from (template, import, registry). Its menu opens the editor, runs it (asking for the track, album, artist or playlist when its manual trigger needs one), shows its history, duplicates, exports, shares, changes its limits, suspends or resumes it, and deletes it; turning it on, suspending and sharing are offered to its owner and Flow administrators only. "New workflow" offers the rule builder, a blank canvas, a template or a file. A banner says when Flow is turned off or stopped for the whole server.
- Flow **run history** (`/flow/runs`, and `/flow/<id>/runs` for one workflow): every execution with its state, trigger, start, running time, steps and failed steps, test runs and chain depth, filtered by state, loading older ones as you scroll and refreshing while something runs.
- One **execution** (`/flow/runs/<id>`): its state and reason, the version it ran, its trigger, the execution that started it and the ones it started, its running time without waits, and a timeline of steps (state, attempt, For Each item, running time, error code and message, what a test run would have done, when a wait wakes, a Wait Until gives up or an approval expires) with each step's output in a collapsible viewer. Cancel while it runs; Retry after it failed, was cancelled or timed out. It refreshes while it's going.
- Flow **approvals** (`/flow/approvals`): what waits for your decision, with the workflow, step, message and when it was asked and expires; approve or reject with a note. An "All" tab lists earlier requests. Flow notifications open the approvals page, the execution or the workflow's history.
- **Share** a workflow with people or roles to view, run or edit it; it always acts with its owner's permissions, removing every share makes it personal again, and a copy of a shared workflow is a personal one (shares aren't copied). A workflow's **settings** set its cooldown, runs per hour, whether events caused by workflows can start it (with a loop warning), time limit, action steps, acquisitions per day, how many run at once, the default retry and what happens after the last retry, next to the server's defaults and limits.
- **Settings → Flow** (for `flow.manage` or `system.manage`): Flow on or off for the server, an **emergency stop** that stops every workflow (after a confirmation), and the server-wide limits and defaults.
- **Run workflow** in track menus and on album, artist and playlist pages: the manual workflows for that kind of item, with a link to the execution once it starts.
- **Workflow editor** (`/flow/[id]`, the page's full width): a canvas to build automations from triggers, conditions, logic, actions, variables, delays, approvals, sub-workflows and module steps. Drag steps in from the searchable list (unavailable ones are shown with the reason; module steps carry their module's name), connect their ports (only compatible ports, no loops), zoom and pan with a minimap, snap to the grid, select several (Shift+click or Shift+drag), copy, cut, paste (also into another workflow), duplicate, delete, undo and redo every change, arrange automatically, group steps (rename, collapse to one box, ungroup) and add sticky notes. Each step shows its settings in short, its problems and its last result. Keyboard shortcuts (press ? for the list), a keyboard way to connect steps from each step's menu, and full-screen editing. The draft saves itself as you work ("Saving…", "Saved"); if it was changed elsewhere meanwhile you choose between loading the newer version and keeping yours, and Sonara warns before you leave with unsaved changes. The Flow pages pass an automated accessibility check.
- The settings panel builds each step's form from the step type: pickers that search your tracks, albums, artists, playlists, folders, people (yourself included; "For whom" in system workflows, and an Approval's deciders as a list of people), roles, library folders, devices, genres, moods, version types, events, workflows, stored webhooks and your subscriptions; secrets that are never shown again; a schedule's cron expression read out with its next run times; a condition builder (nested all / any / not, operators that fit the field, a picker for fields whose values name items, an expression escape); and **values from the workflow**: type `{{` for what's available at that step (the trigger's data, earlier steps' results, variables, the loop's item, the run and the owner) and the filters. Also the workflow's variables, per-step retries, publishing (with the problems to fix), turning the workflow on, test runs from any of its triggers (each step's result on the canvas and a list of what every step would have done) and warnings, including workflows that could keep triggering each other.
- **Rule builder** (`/flow/new`): When (a trigger) → Only if (conditions, optional) → Then (actions in order), saved as a normal workflow; workflows of that shape can be edited as a rule again. `/flow/new` also starts a blank canvas, or links to the templates.

#### Other additions
- Subscriptions: a default schedule for new subscriptions (Settings → Subscriptions), which can also be applied to every existing one at once, and **Sync all now** on the Subscriptions page. Each subscription can still have its own schedule (`POST /subscriptions/sync-all`, `GET /subscriptions/defaults`, `POST /subscriptions/apply-schedule`).
- Your Library shows where what's playing came from, as Spotify does: the playlist, album or artist has its name highlighted, with a speaker while it plays (on the cover when the sidebar shows icons only).
- The queue: right-click a song (or press the menu key, or long-press) for Play now, Play next and Remove from queue, and the song's own actions: start radio, go to the artist or album, add to a playlist, like, rate, edit and more.
- Duplicates: pick several groups (or every one shown) and resolve them at once: each keeps its suggested copy, the best quality, and the backup folder option applies to all of them; or keep both. Each group can still be resolved on its own. Every copy has a play button, in the list and when choosing which to keep, to hear which sounds better (`POST /library/duplicates/resolve`).
- Your Library: **dividers**, lines to group your entries. Add one from + → "Add divider" (at the top), or from an entry's menu → "Add divider below", then drag it where you want it; its menu removes it. They show in your own order (`POST /me/library/dividers`).
- YouTube subscriptions link each entry's video to its track whenever they sync, so **Sync now** links the videos of entries from before: the songs downloaded from them play their video in sync, and songs the subscription matched in your library get it as their music video. The sync history says how many were linked.
- Your Library: right-clicking the list outside an entry offers what + does: create a playlist, smart playlist, folder or divider, import, subscribe, add a shortcut.

### Changed
- Settings → Modules: registry entries of a type or template kind this version doesn't know (a newer Sonara's, such as Sonara Flow's workflow templates on older servers) are counted as "need a newer version of Sonara" instead of being listed as entries that couldn't be read.
- Duplicates: "Merge…" is now "Resolve…", and its dialog asks which copy to keep ("Keep this copy").
- Administrators can download from any source they ask for (songs, music videos, wishlist and original requests, their imports and subscriptions) without authorizing it first. Settings → Acquisition → "Administrators can download from any source" turns it off. Everyone else, and automatic downloads, still need an authorized source.
- Rows that scroll sideways, Your Library's filters and tab strips too wide for the window, scroll with the mouse wheel.
- Track lists: the playing track's bars move while it plays (and rest when paused, or with reduced motion), and its button pauses and resumes it instead of starting it over.
- Your Library: dragging entries is quicker and steadier. A move shows at once instead of after the server answers and the list reloads, the drop marker no longer flickers as the pointer crosses a row, the list redraws only when the drop place changes, and the dragged row is dimmed a frame later so Chrome doesn't cancel the drag. The server builds the library once per move instead of three times.
- CI: the end-to-end tests start with the other checks instead of after them, and on GitHub's runners they run in four parts at once, each against its own stack (about 15 minutes for a run instead of 30). Self-hosted runners still run them as one job.

### Fixed
- A phone controlling another device could show a different song name than that device: each browser's queue keeps copies of songs, saved for days, and showed them even after the song was renamed, re-credited or got a cover. The queue is read again when Sonara opens and each song as it starts, and a remote always shows the library's current details.
- The duplicates page was slow with a large library: choosing each group's suggested copy read every track in the library (fingerprints included) once per group. A page of groups is now read in a few queries, and automatic decisions only read the tracks they compare.
- Editing a song's details shows at once in the player, the queue and the side panel (they kept the old title, artists and cover until the song played again), and in Your Library, Home's shelves and statistics. Saving on the album or artist page the song just left (which disappears when it's left empty) goes to the song's page instead of an error.
- Track lists: the Play button stayed on a row after clicking it, until you clicked somewhere else (the row kept focus). Play, the like button, selection boxes and the queue's controls now show on hover or keyboard focus only.

## [1.1.0] - 2026-11-29

### Added
- Duplicates: the copies a merge doesn't keep can move to a **backup folder** Sonara doesn't scan, for merges you make (the dialog asks) and automatic decisions (Settings → Duplicates → "Move the other copies out of the library", with any rule, not only "keep the best"). The duplicates page lists them under **Backed up**, with where each one was, and **Put back in the library** returns a file to its place and scans the library. The folder is Sonara's quarantine folder unless you choose one (Settings → Duplicates → Backup folder); it must be outside every library, inbox folder and the downloads folder, and Sonara checks again before each move. `GET /library/duplicates/backups`, `POST /library/duplicates/backups/{id}/restore`, settings `move_files` and `backup_folder` (migration 0046).
- Nightcore, sped up, slowed and daycore versions get synced lyrics even when LRCLIB has none for them: the original's lyrics (word timings too) are retimed by how much faster or slower the version plays, worked out from the two lengths. The lyrics panel says so; nudge the timing or sync it yourself if it drifts, and the version's own lyrics replace them once LRCLIB has some.
- **Share lyrics with LRCLIB** (Phase 28, part 3): lyrics you synced (or that came with your files) can be published to lrclib.net, the free lyrics database many players read, with their word timings, straight from the lyrics panel. Wrong lyrics that came from LRCLIB can be reported there too. It's off until an administrator turns it on (Settings → Lyrics), and needs the new permission "Share lyrics with LRCLIB" (administrators and library managers have it). Sonara asks before sharing because LRCLIB keeps everything published; only the song's title, artist, album and length go with the lyrics. Sending takes a few seconds in the background (LRCLIB asks for a proof-of-work token), and the panel shows how it went.
- **Sync lyrics yourself** (Phase 28, part 2): "Sync word by word" in the lyrics panel (or the sync button in the full lyrics view) opens an editor for the song playing in this browser. Check the text, then press a key of your choice as each line or word starts, or hold it while each word is sung (letting go marks the end); on a phone, use the big button. Slow the song to half or three-quarter speed (only while syncing), undo with Backspace, sync again from any line, and calibrate once per device for your reaction time and audio delay (Bluetooth headphones add a lot): eight clicks to tap along with, or type the delay. A review step lets you move a line, a word or everything by 10 or 100 ms with a live preview before saving. The result is saved as your edit, with word timings.
- Songs downloaded from YouTube get their video: it's linked to the track straight away, confirmed and in sync, since the audio came from it. YouTube's auto-generated "- Topic" uploads are left out (they're a still image of the cover). A song without any cover gets the video's thumbnail, squared and with letterbox bars trimmed; a cover in the file, from the Cover Art Archive or picked by you replaces it. Songs downloaded earlier catch up in the background.
- Nightcore, sped up, slowed and other edit uploads are credited to the song they were made from: "「Nightcore」 Sweet but Psycho - Ava Max" becomes "Sweet but Psycho (Nightcore)" by Ava Max, with the channel credited as the editor, read from the video's title and description ("Artist ➥ …", "Song: …", "Original: Artist - Song"). Version detection marks it as a nightcore edit and original-recording discovery looks for the original. They used to be credited to an artist called "Nightcore"; edits downloaded that way are credited again in the background, as long as nobody changed their title or artist since (the file's tags are rewritten, so only in libraries Sonara manages).
- **Lyrics word by word** (Phase 28, part 1). The current line fills in word by word as it's sung, in the side panel, the full lyrics view and the full-screen player. Word timings come from LRCLIB, which now keeps them (its Lyricsfile format), from enhanced LRC (`<mm:ss.xx>` before each word) in a file's tags or `.lrc`, or from your own edit. LRCLIB lyrics timed by line are checked again every 30 days in case someone has synced them word by word since; the ones already stored are checked once soon after updating (migration 0044). For lyrics timed by line you can turn on an estimate (Settings → Playback → Lyrics, or the sliders button in the full view): it sweeps across each line at a steady pace and is labelled as a guess. Both choices are personal. API: `lines[].words` and `word_synced` on lyrics.
- Spotify playlists can go into playlist folders. On Settings → Integrations, choose where new playlists go: no folder, one of yours, a new folder, or **by playlist name**. That last one puts playlists named after a month into a folder named without the month, so "November 2026 Playlist" and "December 2026 Playlist" both go into "2026 Playlist". Each row shows where it will go. Tick several playlists, or all of them, to import or monitor them in one go. Monitoring several uses one set of subscription settings, and each playlist keeps its own name and folder. New subscriptions and an import's **Create playlist** have a folder field too. API: `folder_id` / `folder_name` on `POST /imports/spotify`, `POST /imports/{id}/apply` and `POST /subscriptions`.
- Playback picks up where you left it: reopening Sonara (after closing the browser, for example) restores the track you were on and the position in it, paused; and an album or playlist's **Play** becomes **Resume** while it's what you're listening to, continuing from the track you were on (song 156 of 500 stays song 156) instead of starting over. Shuffle still starts afresh.
- The full lyrics view (`/lyrics`): the current song's lyrics large in the main area, with the sidebar and side panel still there. The current line stands out and you can click any line to jump to it. It follows the song (scroll by hand to pause that), and "Current line" takes you back. Everything is yours to choose (Settings → Playback → Lyrics, or the sliders button in the view): what the lyrics button opens (the side panel as before, or this view), the background (a colour from the artwork, the theme's, or your own; text stays readable), text size, alignment, dimming of lines already sung and following the song. The side panel's lyrics have a "Full view" link.
- **Phase 27, completing §40–47** (an audit of the extended specification against the code found parts that weren't built, didn't work or weren't true; migrations 0039–0043):
  - Inbox: watched folders, each with its own mode, file operation, default library and schedule (Settings → Inbox). Continuous mode reacts to filesystem events (watchfiles, in the scheduler process; network shares and "polling" are checked every minute, and the page says which). Music videos are recognized by their video stream and filed into the music videos folder with a `music_video` template; audio-only .mp4/.m4a stay audio. Files of one album folder share album decisions (album artist or Various Artists, discs, year, genre, destination). MusicBrainz fills album details by recording id or ISRC before routing; album type comes from release-type tags; an `album` template. Uncertain recognitions go to quarantine as "Uncertain details", where an administrator picks a match; unsupported files can be left or quarantined. The preview shows the space needed per destination, whether files stay on one filesystem, and the free space.
  - Rewind: Complete the Timeline asks about songs too; Reverse Rewind asks about artists, minutes, days listened and peak month; Hard picks closer choices and Expert the most similar artists and sound. The listening personality can be hidden. A time zone setting (Settings → Profile), any week can be picked, and share cards go to the share sheet or the clipboard.
  - Discover: Like, Dislike, Hide genre and Add to playlist (as a reference that fills in once the song is imported) on suggestions, and More/Less now change the ranking. Reasons name the real signal (an artist you said you like, hearted, recently discovered, sounds like your favorites); skips count against an artist. New sections: Albums You Haven't Heard, Similar to Your Favorite Songs, Rediscover Your Favorite Era and Music in a language you chose (the last three need Last.fm); release periods you chose rank higher. ListenBrainz and MusicBrainz relationships suggest artists. Only services that can suggest music are offered as sources. Find source runs in the background, lists every source found and calls only authorized ones available. A storage quota for automatic acquisitions (`discovery.auto_acquire_quota_gb`) and creator-catalog rules. Music videos of suggestions from MusicBrainz links. Wishlist entries resolve as soon as matching music is imported.
  - Compilations: album tracklists with lengths ("1. Title 3:42"), boundaries from transitions and changes in the sound (continuous mixes flagged), tracklists from modules (`tracklists` capability, `get_tracklist`). Songs without an artist become "Unknown Artist" and are queued for recognition, unless "Every song is by the album artist" is ticked.
  - Your Library: followed artists, a Recently played section, album year and length, Edit details for albums and artists, Liked Songs and the wishlist can be added back, tracks and albums can be dropped on Liked Songs, every entry can be reordered and dragged into or out of the pins, menus work when the sidebar is collapsed. On phones, track and collection menus are bottom sheets.
  - Modules: settings panels (Settings → Module settings), music video modules used in video matching (`get_music_videos`), permissions `library:scan`, `inbox:upload` (`POST /inbox/uploads`), `analysis:write` (kept next to Sonara's own analysis, conflicts shown) and `notifications:read` (`notification.created`); service accounts receive the events their grants cover over `/api/v1/ws` and `/api/v1/events`; the manifest's `network` field is shown; "Remove module data" also removes identifiers, suggestions, recognition candidates and analysis results. Deprecated API endpoints will carry `Deprecation`, `Sunset` and `Link` headers.
  - Widgets: the embeddable page follows the event stream and polls only as a fallback.
- `server/scripts/demo_library.py` makes a library of made-up music (synthesized tracks, covers, fictional artists, synchronized lyrics) for demo servers, screenshots and tests that need real audio.
- One-time imports ask what to do with the tracks you don't have: only check your library, look for them (you review what was found), or download the confident matches from authorized sources (YouTube playlist imports download their own missing videos). It runs once when matching finishes, and the notification says what was found and queued. API: `after_match` on every import route; link previews say whether the link can also be followed as a subscription (`subscribable`), and the page offers "Subscribe instead".
- The module protocol description (`docs/module-protocol-v1.json`) states more of the manifest rules, and the SDKs check them: which groups show content and which take blocks only (Rewind cards), refresh and component height limits, what a static module can't have, and the asset content types and path pattern.

### Changed
- Settings → Integrations: Spotify's and TIDAL's settings (the Spotify app, your account and its playlists) open from a **Settings** button on the service's row under Music services, instead of filling the top of the page. Links that need your account ("connect Spotify first") open them directly, and so does coming back from signing in.
- Adding a library folder that overlaps one you already have (a downloads folder inside your music folder, for example) explains why and how to add a separate folder next to it, instead of "overlaps an existing library root".
- Lyrics stored with word timings keep them: they used to be dropped when lyrics were read. The `.lrc` Sonara writes next to the audio (`lyrics.write_sidecar`) still has line timings only, so every player can read it.
- Horizontal rows ("Fans also like", Home's mix shelves) have back and forward buttons at their ends instead of a scrollbar; touch, trackpads and the keyboard still scroll them.
- **Modules need a shared secret to be activated** (Phase 27). The SDKs refuse unsigned activations, which anyone reaching a fresh module first could send. Give Sonara the module's `SONARA_MODULE_SECRET` when registering it (or later on its Connection tab, `PUT /modules/{id}/secret`), or copy Sonara's secret into the module. `SONARA_INSECURE_ACTIVATION=1` restores the old behaviour for local development only.
- Rewind quiz questions are served one at a time and timed by the server; a challenge's leaderboard counts each person's first attempt, and retakes are practice. Rewind playlists of a finished period stay as they were until the report is regenerated.
- The Imports page explains its two kinds: "Import once" (copies a playlist as it is today) and "Subscriptions" (keep following a playlist, channel or feed on a schedule).
- The web app uses pnpm 12.23 (was 9.15). The web image copies pnpm from pnpm's own image, because pnpm 12 is a native program that Corepack can't install, and CI uses `pnpm/action-setup@v6`. Contributors need pnpm 12: `npm install -g pnpm@12`.

### Fixed
- Looking for a source on YouTube found nothing it could use ("No authorized source was found for it" when requesting an original, a wishlist entry or a Discover suggestion, and imports that found no sources): YouTube Music's search results name neither the artist nor the length, so no hit could score high enough, and they filled the list before regular YouTube was searched. Both are searched now; YouTube Music hits are completed from the regular results or looked up (two at most), so the official audio still comes first.
- Rewind quizzes no longer reveal answers to the browser: choices carry labels only, and clips and covers come from quiz-scoped addresses (clips are cut to their seconds, without tags). Every question has exactly one right answer: duplicate songs and artists are merged, a cover never sits next to the same cover or title, and listening-time ranges don't share boundaries. The most active listening day appears for all time and long ranges.
- Compilations: the original is archived or removed only after every song was made and verified (never after a cancelled or partly failed run, or while another import's virtual tracks play it), and "remove" deletes only a file the import's own download created, never one the library already had. Turning virtual tracks into files replaces them (playlists, likes and history move), so songs aren't listed twice. "Allow compilation imports" and "Default way to make tracks" take effect. Boundaries from album lengths are marked uncertain. Uploaders are no longer taken for artists. Playing part of a compilation as its own stream failed whenever FFmpeg was installed.
- Inbox: an unusable library falls through to the next rule, then the default; restore in copy mode no longer creates "name (2)"; cleanup only removes folders the run emptied; files with old timestamps must be seen twice before they count as complete; the template preview fills genre and language; "Unsupported" and "Uncertain details" quarantine reasons are produced; album-type rules can match soundtracks and compilations; the reflink text is accurate.
- Discover: settings that did nothing (Languages, Periods, More/Less like this, sources that can't suggest music) now work or are explained; a dismissed wishlist entry no longer shows "On your wishlist"; "Find source" no longer reports unauthorized hits as available.
- Your Library: "Edit details…" on albums and artists opened nothing.
- Modules: `settings_panels` and the `music_videos` capability were accepted but did nothing; the Python SDK's mock server didn't send events.
- The web player says it can play WAV and Ogg Vorbis, so those files stream as they are instead of being transcoded (which failed on servers without FFmpeg).
- Recording versions: tempo evidence for a sped-up or slowed edit now needs the measured tempo (two songs of different lengths no longer count as one sped up from the other) and has to agree with the title ("Nightcore" on a slower recording is no evidence). Before, a "(Nightcore)" title next to a longer song by the same artist could be linked and confirmed automatically. Sped up and slowed edits are described as "The tempo changed", since only nightcore and daycore change the pitch too.
- Users: the list stays on screen while a search loads, instead of flashing to a placeholder and closing a menu that was open.
- Three end-to-end tests failed on CI: the users menu closed as the search finished, Uncategorized assumed some tracks had no genre (every track in CI's library has one), and the nightcore edit was confirmed by the tempo bug above.

## [1.0.6] - 2026-11-29

### Added
- Downloads: pick several (or a whole tab, even beyond the loaded page) and retry, approve, cancel or remove them at once (`POST /downloads/bulk`).

### Fixed
- Playback no longer replays the same track forever with repeat off. Chrome reports position 0 when an Ogg/Opus file ends (the format Sonara transcodes WAV and other formats the browser can't play to), so the player took a finished track for one it couldn't decode, reloaded it and played it again from the start. It now judges by how far the track got.

## [1.0.5] - 2026-11-29

### Added
- Downloads → **Clear all** (`acquisition.manage`): stops running downloads and empties the list. Files in the library stay, and subscriptions with automatic downloads queue what they still miss at their next sync.
- Playlists → **Hide unavailable**: leaves out tracks that aren't in the library, such as a subscription's tracks still waiting for their download (`GET /playlists/{id}/entries?available=true`). Those rows now say "not in the library" instead of "no longer in the library".

### Fixed
- Downloads: one entry per source. Asking for something that already failed or finished brings that entry back instead of adding a copy, so a subscription syncing again (or "Retry failed") no longer piles up the same download many times.
- The Downloads list keeps a steady order: downloads queued together (a playlist's) no longer swap places on every refresh. Each tab asks the server for its own downloads and shows the server's totals, so a playlist of hundreds of tracks no longer hides most of them from "Finished".
- A finished download starts the next queued one at once instead of waiting up to a minute, and the background check only sends as many downloads as can start (the worker log no longer fills with "deferred").

## [1.0.4] - 2026-11-29

### Fixed
- Downloads of WAV and AIFF files, such as the Internet Archive's WAV originals, no longer fail with "Unexpected error: TypeError" when Sonara tags them: their ID3 tags are written directly. A tag that can't be written never fails a download. Splitting compilations into WAV tracks had the same problem.

## [1.0.3] - 2026-11-29

### Changed
- The Internet Archive's open-license rule is a setting: Settings → Acquisition → "Internet Archive: openly licensed items only" (`archive_open_license_only`, on by default). Turned off, any item from an authorized source downloads and the administrator is responsible for having the right to copy it. The demo playlist's own item (`SONARA_DEMO_PLAYLIST`) is always allowed, because the operator chose it.

### Fixed
- When YouTube refuses the server ("Sign in to confirm you're not a bot", common for servers in data centres), downloads and link previews say so plainly and are marked "Not available from the source" instead of an unexpected error. yt-dlp's advice to pass browser cookies isn't shown: Sonara doesn't sign in to YouTube.
- Internet Archive links to an item's file list (`archive.org/download/<item>`, where "Download options" leads) are recognized, like its `archive.org/details/<item>` page.

## [1.0.2] - 2026-11-28

### Fixed
- Worker processes open their own database connections. They used to inherit the parent's, so tasks running side by side could share one connection and fail ("connection in transaction status INTRANS", "server closed the connection unexpectedly").
- A failing music service or module answers `424` instead of `502`, so the reason reaches the browser behind proxies such as Cloudflare, which replace `502` answers with their own page. The web app showed "The Sonara server is not reachable right now" instead of, for example, why YouTube refused a playlist.
- Creating a library folder Sonara isn't allowed to write to says so and points at PUID/PGID, instead of failing with a server error.
- A live-updates connection that the browser or a proxy already closed no longer logs an error.

## [1.0.1] - 2026-11-28

### Fixed
- The Compose deployment didn't start when `SONARA_SECRET_KEY` was left blank in `.env`, which is the default. Compose passes blank settings as empty strings, and the server refused the empty key as too short. Blank settings now count as unset. This also stops a blank `SONARA_SETUP_TOKEN` from making the setup wizard ask for a token.

## [1.0.0] - 2026-11-28

The first release: everything below, from the server foundation (Phase 1) to customizing everything (Phase 26).
Highlights: library scanning, tagging and streaming with transcoding; playlists, imports from Spotify exports and
other services, and authorized acquisition; categorization by genre, mood, language and era; discovery (home,
radio, mixes, smart playlists, external discovery and a wishlist); the advanced player with lyrics,
gapless/crossfade and Sonara Connect; audio recognition, duplicate tiers and the Inbox; Rewind; music videos;
recording versions, covers and credits; the compilation importer; sharing, notifications, webhooks, statistics,
two-factor sign-in and single sign-on; modules with SDKs, and one signed registry of modules, themes and
templates; themes and a customizable interface; a public demo mode; backups, maintenance mode, an installable web
app with offline listening, measured performance at 300 000 tracks and an independent security review of the
core (Phases 1–10). Upgrading from development builds: see Sonara-Docs INSTALLATION.md (the default layout moved
under `/data`).

### Added
- GitHub releases: pushing a version tag publishes the multi-arch images (`:X.Y.Z`, `:X.Y`, `:latest`) and the
  release, with its notes taken from this file. CI and image builds can run on the project's own machines
  (`.github/runner/`, switched on with the repository variable `CI_RUNNER=self-hosted`).
- The demo playlist (`SONARA_DEMO_PLAYLIST`, `SONARA_DEMO_PLAYLIST_MAX_TRACKS`): a demo server subscribes its administrator to a playlist link with automatic downloads authorized from that playlist only, shows the playlist to every guest (linked from the guest banner) and tells administrators what's missing when it can't. Subscriptions also follow Jamendo, Internet Archive and SoundCloud playlists and artists.
- Web (Phase 26): every theme component variant with personal overrides (Settings → Appearance → Customize), module slots, seek bar markers, the new blocks, sandboxed custom components with the bridge, required modules in the theme administration, and demo mode (Try the demo, the guest banner, labelled restrictions).
- Sonara's default seek bar is a slim line (`seek_bar.style` defaults to `plain`); waveforms are a theme's choice. Session responses carry `features`; `GET /albums?ids=` and `GET /artists?ids=` look up to 50 by id; registry releases may state their `runtime`; `typography.heading_weight` can be null (Sonara's own).
- Web (Phase 25): installed themes in Settings → Appearance (applied before first paint, with Sonara's colors for a missing mode), a contrast check for custom accents that offers a readable shade, Administration → Themes (upload with the contrast report, the registry, switch off, remove), a Templates page with previews and Apply, theme background images, and the waveform progress bar (on by default, an accessible slider). "Templates" and "Themes" can be pinned to Your Library.
- Phase 26, customize everything (backend):
  - Themes choose the variant of every part (`components`: seek bar, player bar, Now Playing, sidebar, cards, buttons, track rows, headers, page background, typography, effects, icons), add optional tokens (`sidebar`, `player`, `panel`, `glow`, `waveform_played`, `waveform_rest`, contrast-checked) and backgrounds for the page, sidebar, player, side panel and sign-in page (`fit`, `opacity`). `docs/theme-schema-v1.json` is the format as JSON Schema.
  - Modules put content in 18 places of the web app (`frontend.slots`, with the place's context: an album, a track, what's playing), add seek bar markers, use new blocks (`chips`, `properties`, `progress`, `callout`, `albums`, `artists`, `input`, `columns`), and can provide Home (`home: "module:<id>:<item>"`).
  - Custom components (`ui:custom_code`, granted by an administrator): a module's own HTML, CSS and JavaScript for a seek bar, a visualizer, artwork, a background or embedded pages. Files are listed with checksums in the manifest, downloaded once and served by Sonara in a sandbox without network access (`/modules/{id}/ui-assets/…`); components talk to Sonara through a postMessage bridge with declared capabilities.
  - Static modules (`runtime: "static"`): interface-only modules without a service.
  - Themes can require modules (`requires`) and suggest templates; the registry previews a theme's requirements and installs them with it (`with_requirements`).
  - Migration 0038.
- Demo mode (`SONARA_DEMO_MODE=true`): a public demo where visitors press "Try the demo" and get a temporary guest account (`POST /auth/demo`). Guests play the library and use everything personal; they can't upload, use download sources, make Sonara contact addresses, share or publish anything, change account security, use paid recognition or change what other people see (`403 demo_restricted`). A guest and its data are deleted after `SONARA_DEMO_GUEST_HOURS` (default 3) or when it signs out; `SONARA_DEMO_MAX_GUESTS` and `SONARA_DEMO_GUESTS_PER_IP` bound bursts. Public registration closes; the operator's accounts are unaffected.
- Web (Phase 24): the simple sidebar style (logo, main pages, then a plain list of playlists) chosen in Settings → Sidebar and layout; the TIDAL account card with your TIDAL playlists to import; SoundCloud's limited mode without app credentials and its authorized sources; recognition modules shown by name with "Open on Shazam" links.
- Recognition candidates carry `provider_name`; the gateway allows TIDAL and SoundCloud artwork.
- Phase 25, one registry (backend):
  - The Sonara registry (`SONARA_REGISTRY_URL`, registry_version 2) lists modules, themes and templates in one index. An entry is official only when it carries an `official_signature` made with the official key (`SONARA_OFFICIAL_PUBLIC_KEY`); official releases must be signed too. The older official and community directories are still read.
  - Themes are data: color tokens for dark and light mode, a radius, a font and checked images, refused when they fail WCAG contrast checks. Administrators install them (`/themes`, `/registry/themes/{id}/install`); everyone picks one (`theme_id`).
  - Templates from the registry (layouts, smart playlists, widgets, folder naming, Inbox rules) are previewed and applied with Sonara's own validation and permissions (`/registry/templates/{id}/apply`).
  - New repositories: Sonara-Themes (official themes) and Sonara-NAS (deployment files for Unraid, Synology, TrueNAS, Portainer and Raspberry Pi).
  - The Nocturne theme (ink-black, a violet glow, a lavender accent) and the Nocturne layout template (simple sidebar, Now Playing on the right) in the registry.
  - Audio analysis records waveform bars (analyzer version 2; existing analyses are redone in the background); `GET /tracks/{id}/waveform` serves them for a waveform progress bar.
- Web (Phase 23):
  - "Identify a song" in the top bar records a few seconds after you allow the microphone, stops it at once, and shows the match (play it, open it, or add it to the wishlist).
  - Recognition shows the paid services' state and the day's usage, with their settings.
  - Jamendo, the Internet Archive and feeds in the music services, imports (own sources), subscriptions and downloads; authorized sources per service.
  - Vimeo and Dailymotion in the player, a captions menu and caption uploads for local videos, and the hardware transcoding setting.
  - A Python example in the developer guide.
- Phase 24:
  - Recognition modules granted the new `recognition:audio` permission receive a 15-second clip with each request and are asked about microphone recordings, before the paid services.
  - A "simple" sidebar style (`left.style`), with the main pages and a plain list of playlists, and a Simple Sidebar layout preset.
  - TIDAL (`SONARA_TIDAL_CLIENT_ID`/`_SECRET`): catalog search and link imports through TIDAL's developer platform, metadata only. People can connect their TIDAL account (`/integrations/tidal`) to list and import their own playlists, private ones included.
  - SoundCloud (`SONARA_SOUNDCLOUD_CLIENT_ID`/`_SECRET`): search, link imports and downloads of tracks their artists made downloadable; without an app, single track links are described through oEmbed. Download requests can carry an API token, which is never sent on to another host.
- Phase 23, completing §36–39 (backend):
  - Recognition can ask AudD (`SONARA_AUDD_API_TOKEN`) and ACRCloud (`SONARA_ACRCLOUD_*`) with a 15-second clip when Sonara's database and AcoustID weren't conclusive, within a daily limit (`paid_daily_limit`).
  - Listeners can identify music playing nearby: `POST /recognition/listen` takes a few seconds recorded in the browser, sends them to AudD or ACRCloud and keeps nothing.
  - Jamendo (`SONARA_JAMENDO_CLIENT_ID`), the Internet Archive and RSS/Atom/podcast feeds are music services: search, link import, previews, feed subscriptions, and downloads through the authorization policy (Jamendo only where the artist allows it, the archive only with a Creative Commons or public-domain license, feeds from their enclosures). Unrecognized links are tried as feeds.
  - Authorizations can cover single tracks (`scope_type: "track"`) and whole services other than YouTube (`provider`).
  - Captions for local and uploaded videos: sidecar `.vtt`/`.srt` files, embedded subtitle streams and uploads (`/videos/{id}/captions`).
  - Vimeo and Dailymotion videos can be linked to tracks and play in their own players.
  - Video matching starts with the YouTube videos MusicBrainz links to the recording (confirmed when official), and also weighs the album.
  - Hardware-accelerated video transcoding (`hardware_acceleration`: NVENC, Quick Sync, VA-API with `SONARA_VIDEO_VAAPI_DEVICE`, VideoToolbox) with a software fallback; `GET /videos/hardware`.
- Web (Phase 22): module directories in Administration → Modules.
  - A status for each directory, official and community.
  - Module cards with Official or Community and review badges, release details, and filters.
  - An install confirmation that explains what happens. Installed modules link to their directory entry.
- `GET /modules/registry/{id}/preview` shows what a directory release asks for before it's installed. `GET /modules/registry` includes `server_version`.
- Web (Phase 21):
  - Discover shows "In your library" and "New to you" sections, with reasons, sources, previews and feedback.
  - A wishlist page, following artists, the original-recording card and other versions on services.
  - Discovery settings, and acquisition rules for administrators.
- `GET /tracks/{id}/playlists?editable=`: the playlists that hold a track.
- Web (Phase 20): the compilation importer.
  - An imports page and an editor with a timeline whose markers can be dragged or moved with the keyboard, a chapter table, tracklist pasting and boundary detection.
  - A processing dialog for virtual tracks or split files, and a report.
  - The player plays virtual tracks as spans of the original, with gapless playback and crossfade.
  - Compilation settings.
- `docs/module-protocol-v1.json`: a machine-readable description of the module protocol (permissions, events, capabilities, interface keys, block types, the signature format with a test vector), generated from the server and checked by its tests, for the SDKs to test against.
- Web (Phase 19): module administration in Settings → Modules:
  - add a module by manifest or address, review it, decide permissions, enable and disable;
  - settings forms built from the module's schema, health and reload, updates, connection details, log, deliveries, and removal.
  - Module extensions appear in the sidebar, on Home and in the management center, in track, album, artist and playlist menus, on Imports and Discover, as custom fields, as Rewind cards, in the right panel, and as themes.
  - "Share my activity with modules" is in the privacy settings, and event webhooks are in the developer settings.
- SDKs, mock server, example module and community module directory (Phase 22):
  - **Python SDK** (`sdk/python`):
    - the API client (typed errors, retries, pagination) and resumable event streams;
    - the module toolkit: signature checks, hooks, UI pages, actions, provider and recognition operations, `on_configure`, `NotFound` for 404 answers, `/manifest.json`, and an HTTP server that needs only the standard library;
    - UI blocks, manifest checks, JSON logging, `SonaraHarness`, `MockSonara`;
    - the `sonara-registry` tool for checksums, Ed25519 keys and signatures.
  - **TypeScript SDK** (`sdk/typescript`): the same API client, events, module toolkit, UI blocks, manifest types, logging, harness and mock server for Node 20+. The client and events also work in browsers. No runtime dependencies.
  - **Example module** (`examples/sonara-example-module`): Listening Journal, with a sidebar page, a dashboard card, track actions, hooks, a JSON-file music service, tests and a non-root Dockerfile.
  - **Community module directory:**
    - an optional `registry.json` with releases, checksums, supported versions, security review status and categories;
    - two directories, official and community, each with its own address and Ed25519 key; modules count as official only when they come from the official directory and its signature is verified, and a module in both is taken from the official one;
    - administrator-chosen installs and updates, checked against the checksum and signature, that wait switched off for permission review;
    - update flags every six hours (`modules.registry`). Nothing is installed automatically.
  - Module pages can declare `page_actions` for their `button` blocks.
  - New: `GET /modules/registry`, `POST /modules/registry/refresh`, `POST /modules/registry/{id}/install`, `SONARA_OFFICIAL_MODULES_URL`, `SONARA_OFFICIAL_MODULES_PUBLIC_KEY`, `SONARA_COMMUNITY_MODULES_URL`, `SONARA_COMMUNITY_MODULES_PUBLIC_KEY`, [Sonara-Docs SDK.md](https://github.com/Open-Sonara/Sonara-Docs/blob/main/SDK.md), and a versioning and deprecation policy for the protocol.
- Versions: `DELETE /relationships/{id}?forget=true` deletes an automatic link instead of rejecting it; the
  detection pass removes automatic songs left with one recording; Rewind's song cards carry `composition_id` and the
  favorite remixer card carries `artist_id`.
- Web (Phase 18): song pages, version and credit panels on track pages, version browsing by type, the version
  review queue, version preferences in settings, Rewind version cards, the smart-playlist version rule, and shuffle
  that spreads versions of the same song apart.
- External discovery, wishlist and original recordings (Phase 21 backend):
  - **Discover** now finds music you don't have:
    - **Sources:** similar artists, top tracks, new releases and genre charts from Deezer, Last.fm (with a key) and modules.
    - **Merging:** results from different services are merged into one record per song and matched against your library.
    - **Sections** with the real reasons and sources: new music for you, artists you might like, because you listen to, new releases from artists you follow, this week, hidden gems, trending and new genres, and your discovery mix.
  - **Feedback** (like, dislike, heard, own, not interested, hide artist or genre, more or less) stays in Sonara.
  - **Wishlist:** a permanent wishlist that finds authorized sources, acquires through the acquisition engine and resolves itself when the music arrives.
  - **Following and rules:** followed artists, and administrator rules for automatic acquisition within weekly limits.
  - **Original recordings:** covers, remixes and nightcore edits get their originals looked up on the services. What happens next is disabled, suggest, ask, wishlist or automatic, set globally or per version type.
  - **Reverse discovery** suggests versions of songs you love, and a smart playlist rule finds versions whose original is missing.
  - New: `/api/v1/discover/external`, `/me/wishlist`, `/me/following`, `/tracks/{id}/original`, `/me/discovery-preferences`, `/discover/acquisition-rules`, the `discovery` settings group, migration 0033.
- Compilation importer (Phase 20 backend): long recordings become tracks. Album compilations, DJ mixes, soundtracks, concerts, videos with several songs and files with CUE sheets all work.
  - **Sources:** a track already in the library, or an authorized link downloaded through the acquisition engine.
  - **Where chapters come from:** embedded chapters, CUE sheets, JSON chapter files, video chapters, descriptions, pasted tracklists, album track lengths, or silence detection (marked uncertain).
  - **Tracklist parsing:** a forgiving parser for MM:SS and HH:MM:SS timestamps, ranges, track numbers, artist–title pairs and every common separator.
  - **Editing:** the chapters are checked and edited before processing.
  - **Virtual tracks:** parts that play a span of the original, with no copies. They can be turned into files later.
  - **Splitting:** FFmpeg cuts the parts (stream copy or exact re-encode) with duplicate checks, recognition for unnamed songs and MusicBrainz enrichment.
  - **Every import** makes a playlist in the original order and a report.
  - **Originals** are kept, archived, or removed (downloads only); files you already owned are never deleted.
  - New: `/api/v1/compilations`, tracks' `segment`, the `compilations` settings group, migration 0032.
- Modules and event webhooks (Phase 19 backend):
  - **Modules** are third-party extensions that run as their own services and are described by a manifest. Sonara checks compatibility, and administrators review the permissions a module asks for before enabling it.
  - **Service accounts:** each module gets a service account that can't sign in and an API key limited to its granted permissions.
  - **Talking to modules:** Sonara signs every request to a module, pushes settings to it, checks its health and keeps a log.
  - **Hooks:** modules receive asynchronous hooks for 19 event types, with retries. Events about personal activity reach modules only for people who opt in.
  - **What modules can add:** declarative interface extensions (sidebar destinations, cards, context actions, import providers, discovery sections, custom metadata fields, Rewind cards, panels, themes), music services that work in link import and search, and recognition providers.
  - **Isolation:** a failing module is paused and never affects playback. Disabling a module takes effect immediately.
  - **Event webhooks:** signed, retried webhooks for the same events, with delivery history.
  - New: `/api/v1/modules`, `/api/v1/me/event-webhooks`, `/api/v1/me/module-sharing`, Sonara-Docs MODULES.md, migration 0031.
- Web UI for Phase 17, the new workspace:
  - **Top bar:** home, back/forward, search, Discover, the playing device, notifications and a profile menu. Settings, Music management and Administration moved there, out of the sidebar.
  - **Your Library sidebar:**
    - filters, sort orders and search;
    - drag-and-drop with keyboard and touch alternatives, pins and folders;
    - context menus built from what each item allows;
    - a create menu;
    - collapsed, compact, standard and expanded sizes with list, detailed and grid views.
  - **Right panel:** an optional, resizable panel with Now Playing, queue, lyrics, video, details, artist, related tracks and history.
  - **Layouts:** layout presets and saved layouts.
  - **New pages:** a music management center and an administration page.
  - **Phones:** bottom navigation, a library page and bottom sheets.
- Workspace: the live layout is kept apart from saved layouts (resizing no longer creates a saved layout), the right panel starts closed, and albums, artists, the library browser and playlists can be pinned as pages.
- Recording relationships, covers and alternative versions (Phase 18 backend):
  - Compositions are kept apart from recordings, releases and files.
    - Recordings link to the compositions they perform (several for mashups) and to the recordings they were made from.
    - Derivation loops are refused.
  - 32 version types (cover, nightcore, sped up, slowed + reverb, remix, acoustic, live, 8D audio, remastered, clean…), several per recording, and custom types.
  - Detection:
    - Titles and source titles are read, but only their decorations, so "Live Forever" stays a studio song.
    - Tags, MusicBrainz relationships, and tempo- and pitch-consistent speed changes from the local analysis.
    - Credits come from titles ("X Remix", "cover by Y").
    - Confident links are applied, uncertain ones wait for review, and people's decisions are never overwritten.
  - Credits and genres:
    - Covers keep their own artists.
    - Nightcore edits keep the original performers; the uploader becomes the editor.
    - Composition genres are separate from recording genres.
  - Different versions are never treated as duplicates.
  - Browsing: other versions of a track, version sections on artist pages, browsing by type, and a `version_type` smart playlist rule.
  - Version preferences for search, imports, subscriptions, recommendations, radio and smart playlists.
  - Statistics across all versions of a song, Rewind version cards, and version placeholders for folder templates and Inbox routing.
  - API and setup: `/api/v1/version-types`, `/tracks/{id}/versions`, `/compositions`, `/versions/review`, `/me/version-preferences`, the `versions` settings group, migration 0030.
- Workspace customization (Phase 17 backend, extended spec Part 2):
  - Your Library: Liked Songs, playlists, smart playlists, folders, saved albums, followed artists, genre and page shortcuts. It has filters, six sort orders, custom order and pins, moving playlists and folders between folders, and a list of recently played collections.
  - Saved layouts and six presets (Classic, Compact, Library Focus, Full-Screen Player, Discovery Focus, Music Management) for sidebar width and mode, the right panel and the player.
  - Remembered panel state, including the mobile navigation tabs.
  - Everything is stored per user and synchronized to other sessions with `workspace.updated` events. `/api/v1/me/library`, `/api/v1/me/workspace`, migration 0029.
- Recognition of unidentified music (Phase 11): tracks without tags, with placeholder titles (`track01`,
  `Audio_123456`…) or without an artist are identified by their Chromaprint fingerprint, first against Sonara's
  own permanent fingerprint database (identical copies, re-encodes, recordings that come back under another name),
  then on AcoustID with your own key (`SONARA_ACOUSTID_API_KEY`). Confident matches are applied automatically,
  the rest wait for review with play-while-you-review, bulk approval and rejection; MusicBrainz then fills in the
  release, genres and artwork. `/api/v1/recognition`, the `recognition` settings group, migration 0022.
- Web UI for Phases 14 to 16:
  - Public profile and privacy controls, ListenBrainz history import, API keys, a widget builder with live preview and embed codes, an in-app developer guide, and live updates over the event socket.
  - Music services in Settings → Integrations, "Import from a link" with previews, catalog search, and track identifiers.
  - Track videos (confirm, sync offsets, YouTube links, uploads, local copies), an Audio/Video switch in the player (the position is kept only for the same recording), a video stage with theater, full screen and picture-in-picture, video review, and video settings.
- Tracks report `has_video`. Revoked API keys and widgets can be deleted. The public profile PUT ignores read-only fields.
- Web UI for Phases 12 and 13:
  - The Inbox page with status, previews, run reports with metadata changes and disk usage, rollback, a quarantine with retry/restore/delete, and Inbox settings with a routing-rules editor and a visual folder-template editor with live preview.
  - Rewind, replacing Wrapped (old links redirect): a period picker and archive, interactive story cards (keyboard, swipe, reduced motion), the listening personality, Rewind playlists, share cards in story, square and wide formats, quizzes with audio clips, challenges with an opt-in leaderboard, and achievements.
- `GET /tracks?ids=` returns several tracks in one request. Inbox previews can be deleted and expire after 30 days. The Inbox recognizes exact copies of library files without fpcalc.
- Music videos (Phase 16):
  - Tracks can have official, lyric, live, acoustic, visualizer, user and alternate videos.
  - YouTube videos play in YouTube's privacy-enhanced embedded player.
  - Local and uploaded videos (MP4, WebM, MOV, MKV) stream with range support. FFmpeg reads their details, makes thumbnails and converts what browsers can't play.
  - Automatic matching prefers official videos and never suggests covers, art tracks, or live and remix videos of studio recordings; uncertain matches wait for review.
  - Links have sync offsets for audio/video switching.
  - Upload limits and a storage quota.
  - Local copies of authorized YouTube videos can be downloaded on request or automatically for liked songs, playlists or artists.
  - Now Playing reports when a video is available.
  - Migration 0027.
- Music services (Phase 15): one provider interface with declared capabilities and structured errors for Spotify,
  YouTube and YouTube Music, Deezer, Apple Music (public catalog), MusicBrainz, ListenBrainz and the local library;
  paste any supported link to see what it contains and how it matches your library, then import it through the
  normal import flow; service ids are remembered per recording (`/tracks/{id}/identifiers`); catalog search per
  service; ListenBrainz listening-history import; integration status, health, checks and on/off switches.
  Services without a usable public API are listed as unavailable with the reason. Migration 0026.
- Developer access (Phase 14): `/me/now-playing`, `/me/recently-played` and `/me/playback`; personal API keys with
  scopes (playback, library, playlists, statistics, downloads), expiry and revocation; a public profile that shares
  nothing until switched on (handle, Now Playing, history, statistics, explicit tracks hidden by default, hidden
  artists and playlists, private listening sessions) with public endpoints and signed artwork; embeddable Now
  Playing widgets (HTML/OBS, script, SVG, PNG, JSON, server-sent events) with themes, layouts and allowed domains;
  a real-time WebSocket (`/api/v1/ws`) and server-sent events (`/api/v1/events`) for playback, library, playlist
  and download events with heartbeats, ordering, replay of missed events and limits. Sonara-Docs DEVELOPERS.md, migration 0025.
- Sonara Rewind (Phase 13), replacing Wrapped: weekly, monthly, quarterly, yearly, all-time and custom-range stories
  from your own listening (top songs, artists, albums, genres and decades, streaks, busiest day and hour, first and
  last songs, most repeated song in a day, rising artist, new favorites, genre shifts), shown only when there is
  enough data; an optional, explained listening personality; finished periods stored unchanged in an archive (and
  announced when a year or month is ready); generated playlists that can be saved; personal quizzes with verified
  single answers, difficulties, streaks, time bonuses, high scores and achievements; shared library challenges with
  opt-in leaderboards. `/api/v1/rewind`, a `timezone` preference, migration 0024. `/statistics/wrapped` is deprecated.
- The Sonara Inbox (Phase 12): drop music into `/data/inbox` and Sonara waits until it has finished copying
  (stable folders or a completion marker), identifies it (tags, checksum, fingerprint, recognition), checks for
  duplicates, routes it to the right library by priority rules, names it with default or conditional folder
  templates (singles, compilations, various artists, soundtracks, multi-disc, unidentified) and moves, copies,
  hard-links or reflinks it with verification. Previews show every decision and the disk space needed first;
  files that can't be classified go to a quarantine with retry, restore and delete; every run can be rolled back
  from its journal. `/api/v1/inbox`, the `inbox` settings group (off by default), migration 0023.
- Web UI for Phase 11: a recognition page (summary, honest notices, recognize all, review with playback,
  per-candidate apply, "none of these", bulk approval), "Recognize" in the track menu, duplicate tier tabs (related
  versions can only be dismissed), recognition and duplicates settings, and fingerprint database management.
- Duplicate tiers: exact file copies (checksum), identical recordings (fingerprint ≥ 0.95), probable duplicates,
  and related recordings (other versions, listed separately and never merged). Optional automatic handling of
  tier 1–2 duplicates (`duplicates` settings group: keep both, keep best, keep original, keep smallest, prefer
  lossless, quarantine, ignore); files are never deleted.
- Architecture, database design, phased roadmap, progress tracker, coding standards and dependency/license review.
- Server foundation (FastAPI, SQLAlchemy 2, Alembic, PostgreSQL, Valkey/Redis, Celery):
  - Error envelope with stable codes, request IDs, structured JSON logging with secret redaction.
  - Authentication: Argon2id passwords, hashed opaque session tokens (cookie or bearer), CSRF protection, refresh rotation, session listing and revocation, password change, login rate limiting.
  - Roles (`admin`, `library_manager`, `user`, `restricted`) with fine-grained permissions enforced server-side.
  - User administration, invitations and optional public registration.
  - First-run setup wizard API with optional setup token.
  - Library roots with allowed-base enforcement, traversal/symlink protection, overlap detection and a restricted directory browser.
  - Validated server settings (audio, library organization, background processing, accounts).
  - Durable PostgreSQL-backed scheduler and Celery worker with health heartbeats.
  - Health, readiness and system status endpoints; audit log.
- Docker images for server and gateway (Caddy), Docker Compose deployment with a single exposed port.
- Music library (Phase 2 backend): scanner with incremental/full/scheduled scans, exclusions, missing-file
  and unmounted-root safety; Mutagen tag extraction for MP3/FLAC/M4A/Opus/Ogg/WAV/AIFF and more; artists,
  albums, tracks and audio files; embedded and folder artwork with WebP thumbnails and color palettes;
  browse API with cursor pagination; accent-insensitive, typo-tolerant search; authenticated HTTP range
  streaming.
- Playlists (Phase 3 backend): playlists with fractional-key ordering, folders, visibility, optimistic
  concurrency, add/insert/move/remove, sorting and in-playlist search, duplicate and M3U8/JSON/CSV export;
  Liked Songs and favorites; remembered playback queue; listening events with documented play-counting
  rules, listening history and history deletion.
- Playlist imports (Phase 4a backend): Spotify account-data export, CSV (Exportify), JSON, M3U/M3U8 and plain
  text; version-aware matching engine with explainable scores and configurable thresholds; background
  matching, review decisions, apply as an ordered playlist with unavailable slots, retry after adding music.
- Acquisition (Phase 4b backend): authorized-source policy (video, playlist, channel, provider), yt-dlp provider
  run as an isolated subprocess with strict URL parsing, durable download jobs (dedupe, retries with backoff,
  reconciler, approval, pause, cancellation, disk-space and concurrency guards), atomic import into a managed
  library using the organization template, YouTube playlist import and acquisition of unmatched entries.
- `GET /settings/limits` exposes deployment ceilings to the UI.
- Web UI for the library and playlists: albums, artists, Your Library, search, artwork-tinted album pages,
  track context menus, scan controls; sidebar playlists and folders, playlist pages with virtualized lists and
  drag/keyboard reordering, add-to-playlist everywhere, Liked Songs, Recently Played; server-synced queue and
  listening reports from the player.
- Source subscriptions (Phase 5 backend): monitored YouTube playlists/channels with schedules (including cron),
  change detection, source-managed playlists that mirror the source order, approval or automatic acquisition
  from authorized sources, duplicate protection, sync history.
- Web UI for imports (upload, paste, YouTube; review with plain-language match explanations; create playlist),
  the download manager, and acquisition settings with authorized sources; matching thresholds in server settings.
- `DELETE /imports/{id}`; match `factors` only report compared fields; acquisition settings are editable with
  `acquisition.manage`; storage labels no longer embed paths.
- Find on YouTube for imported tracks (e.g. a Spotify export): YouTube Music search, version-aware scoring with exact
  durations, candidates with explanations, optional automatic download of confident matches.
- Subscriptions can authorize their source for downloads in the same step.
- Spotify integration (metadata only): each user connects their Spotify account (OAuth with PKCE, encrypted
  tokens, paste-the-address fallback for loopback redirects); import playlists by link with ISRCs; monitor owned or
  collaborative Spotify playlists as subscriptions that find missing songs on YouTube and download confident
  matches from authorized sources; administrators set the Spotify app's client ID in the new `integrations`
  settings group. The integrations registry now reports Spotify and YouTube as available.
- Web UI for subscriptions (subscribe with schedule, acquisition mode and one-step source authorization; entries,
  sync history, edit, sync now, unsubscribe) and Find on YouTube for imported tracks (candidates with match
  explanations, download a chosen result).
- Web UI for Spotify: Settings → Integrations (Spotify app setup for administrators with the exact redirect URI,
  connect/reconnect/disconnect, paste-the-address fallback, your playlists with Import and Monitor), import by link
  in the import dialog, Spotify links in the subscription dialog, and "Choose a match" for subscription items without
  a confident YouTube match.
- Metadata foundation (Phase 6a backend): per-source track metadata with configurable precedence (`metadata`
  settings group) and provenance; field locks that scans never overwrite; single-track, bulk, album and artist
  editing with change history and undo (conflicts reported); artist and album merges and renames that survive
  rescans (aliases); album/artist artwork replacement; genre taxonomy seeded from the specification with
  spelling-insensitive matching, aliases, an ignore list, review-flagged genres from unknown tags, and
  create/rename/re-parent/merge/delete; tracks and albums filterable by genre (including sub-genres), uncategorized
  and era (decades from release years, future decades automatic). Files scanned before the upgrade are re-read once.
- New storage layout: everything under `/data` (music at `/data/music`, downloads at `/data/downloads`, plus
  `/data/inbox` and `/data/quarantine`); one data volume plus the music volume in Compose; the entrypoint only
  takes ownership of Sonara's own folders. Existing development installs move with
  `sonara library relocate --from /music --to /data/music` (see Sonara-Docs INSTALLATION.md).
- Performance at scale (Phase 10): measured with synthetic 10k/100k/300k-track libraries (`server/benchmarks`,
  docs/BENCHMARKS.md). Fixed a failure at 100k tracks (more than 65 535 query parameters) by sending long id lists
  as one array parameter; album, artist and search pages count only the rows they return, with new indexes
  (migration 0021); every playlist sort order is paginated by the database; radio and mixes score a sample of
  related candidates; listening-statistics genres are aggregated in SQL.
- Security review fixes (Phase 10): single sign-on links accounts by e-mail only to addresses verified on the
  Sonara side (`users.email_verified`), never administrators or two-factor accounts, and notifies when it does;
  transcodes are limited (`SONARA_MAX_TRANSCODES`) and custom bitrates snap to steps; uploads no longer block the
  event loop; `next=` refuses control characters; sign-in limits are atomic and per account and address; webhook
  URLs no longer appear in logs; restricted users' exports and copies leave hidden tracks out, and smart playlists
  refresh under their owner's restrictions; M3U/CSV exports are neutralized; restores validate tables and quote
  identifiers; private-network webhooks are administrator-only. See SECURITY.md.
- Deployment: platform guides (Portainer, Unraid via Compose Manager, Synology, TrueNAS SCALE, Raspberry Pi), a
  generated music library for end-to-end tests in CI, and an ARM64 build-and-smoke-test CI job.
- Backups and restores (Phase 10): consistent online backups of the database (via `COPY` in one read-only
  snapshot), the secret key and artwork into one `.tar.gz`; scheduled daily or weekly with retention, manual
  from the API or `sonara backup`; `sonara restore` rebuilds the schema at the backup's revision, reloads every
  table, re-checks foreign keys, restores the key and artwork and migrates. No `pg_dump` needed.
- Maintenance mode (only administrators can use Sonara meanwhile, with a message), low-disk-space notifications,
  and an optional daily update check against GitHub releases (off by default).
- `/auth/me` reports server features (offline downloads, webhooks, single sign-on); `audio.offline_downloads`.
- Web UI for Phase 10: an installable app (manifest, icons, a service worker that caches the app shell but never
  API data, and a "new version available" prompt); offline listening for albums, playlists and Liked Songs
  (audio kept in the browser at the chosen offline quality, played back with range support, usage and removal
  in settings); backups (list, back up now, download, delete, schedule and retention, restore steps) and
  maintenance settings with an update check; a maintenance screen for everyone but administrators.
- Accessibility: automated axe checks of the main pages in both themes and at phone width, with every serious
  and critical finding fixed; lyrics scrolling respects reduced motion, track changes are announced, playlist
  rows can be moved with buttons as well as by dragging. Known gaps are listed in web/docs/ACCESSIBILITY.md.
- The device menu scrolls instead of running off the screen when many devices are listed.
- Web UI for Phase 9: a share dialog (who can open a playlist, viewers and collaborators with their rights),
  playlist badges, "added by", an activity tab and a people tab, "Shared with you" in the sidebar; a notification
  bell with live updates, a notifications page and per-category settings; webhooks (Discord and signed generic)
  with tests and status; a statistics page with charts and top lists; Wrapped for years and months with a
  downloadable share card that never shows the server's address; privacy settings (history collection, deleting
  recent history, downloading your data); two-factor setup and the code step at sign-in; single sign-on (sign-in
  button, linked accounts, administrator settings); an administration overview with configuration export;
  content restrictions in user editing; playlist covers, merging and a genre filter.
- A wrong two-factor code now answers `invalid_code`, and an expired or closed sign-in challenge
  `challenge_expired`, instead of both being `invalid_credentials`.
- Playlist covers and merging: upload a custom cover (or go back to the generated mosaic), and merge other
  playlists into one, optionally deleting your own sources afterwards.
- Filter a playlist's entries by genre (`genre_id`, sub-genres included).
- Administration (Phase 9e backend): a dashboard overview (library size, people, who is listening, downloads,
  imports, the last scan, failing tasks and subscriptions) and a configuration export without secrets.
- Content restrictions per user: administrators can hide explicit tracks and/or limit someone to chosen library
  folders, enforced on the server for every request (browsing, search, playlists, queue, streaming, statistics,
  recommendations).
- Two-factor sign-in (Phase 9d backend): optional authenticator-app codes with QR setup, ten single-use
  recovery codes, replay protection, a short-lived sign-in challenge with attempt limits, and an
  administrator reset.
- Single sign-on with OpenID Connect (Phase 9d backend): authorization code flow with PKCE, nonce and
  browser-bound state, ID token verification against the provider's keys, optional automatic registration,
  linking by verified e-mail, group restrictions, and linking or unlinking provider accounts from settings.
  Accounts created this way can set a first password without a current one.
- Webhooks (Phase 9c backend): send notifications to Discord or signed generic JSON endpoints, per-webhook
  categories, retries with backoff, automatic turn-off after repeated failures, test messages, and request
  safety checks against server-side request forgery (`notifications` settings group).
- Notifications from background work: imports ready or failed, new items and failed syncs for subscriptions,
  failed downloads and downloads waiting for approval, library scans with changes or failures, scheduled tasks
  that keep failing, new sign-ins and password changes. The `security` category is now `account`.
- Listening statistics and Sonara Wrapped (Phase 9b backend): overview (listening time, plays, daily average,
  active days, current and longest streaks, top hour, genre diversity, new artists), top tracks, artists,
  albums and genres, most skipped tracks, history by hour, weekday, day, month and year, recently discovered
  artists, all in the listener's time zone; Wrapped for any year or month with top fives, habits, the busiest
  day, the first play and a comparison with the previous period.
- Your data: download everything Sonara keeps about you as JSON (`GET /me/export`), and delete only recent
  listening history (`DELETE /me/history?since=`), with per-track statistics rebuilt.
- Playlist sharing and collaboration (Phase 9a backend): share a playlist with selected users as viewers or
  collaborators (`shared` visibility); collaborators add tracks, remove their own (or any, when allowed) and
  reorder when allowed; entry changes lock the playlist so concurrent edits apply one at a time; entries show
  who added them; a playlist activity history merges bursts of changes; `GET /people` finds users to share with.
- Notification center: notifications per user with categories, merging of repeated events, read/unread,
  muting per category, live delivery over Sonara Connect and daily clean-up. Playlist shares and collaborators'
  changes are the first notifications. Liking a playlist now requires being able to open it.
- Web player for Phase 8: gapless playback with a second preloaded deck, crossfade (off by default, never
  inside an album played in order), volume normalization (track or album) from ReplayGain or analyzed
  loudness, a 10-band equalizer with presets, playback speed with pitch kept, a sleep timer, and autoplay of
  similar songs when the queue ends. The player shows the stream quality (and when it is transcoded) and asks
  for formats the browser can play. A lyrics panel highlights synced lines, follows the song and seeks on
  click; editors can edit lyrics, adjust timing, look them up again or reset them; Settings → Lyrics. Sonara
  Connect: each browser registers as a device (one tab holds the connection), the device picker hands
  playback to another device or controls the one that is playing, and Settings → Devices renames, removes
  and sets a streaming quality per device. Tracks that claim to play but end immediately are reported as
  unplayable instead of being skipped silently.
- Saving the playback position no longer changes the queue's `version`; removing a device clears the
  playback state it reported; Connect snapshots include `server_time`.
- Devices and Sonara Connect (Phase 8c backend): each browser or app registers as a device; an authenticated
  WebSocket (`/ws/connect`) shows which devices are online and active, shares the playback state, carries
  remote-control commands (play, pause, skip, seek, volume, shuffle, repeat) between a listener's own devices,
  and `POST /playback/transfer` moves playback to another device, which continues the saved queue. Devices can
  be renamed, removed and given their own streaming quality. Works with several API replicas through Redis.
- Lyrics (Phase 8b backend): lyrics are read from file tags (ID3 SYLT converted to LRC, LRC text in plain
  lyrics fields recognized) and sidecar `.lrc` files during scans, and missing ones are downloaded from LRCLIB
  (free, no key) in the background or when opened. Everything is stored in the database for offline use. Best
  source wins (hand edit, embedded synced, sidecar, LRCLIB synced, embedded plain, LRCLIB plain). LRCLIB
  matches go through the matching engine, so live or remixed recordings never get studio lyrics; not-found
  lookups are retried after 30 days. Editors can edit lyrics (locked), mark tracks instrumental, reset to the
  file's lyrics and adjust timing. New `lyrics` settings group; optional `.lrc` copies in managed roots. LRCLIB
  is now listed as an available integration, and tracks report their lyrics status.
- Streaming quality and transcoding (Phase 8a backend): the stream endpoint sends the original file whenever the
  client can play it, and otherwise transcodes with FFmpeg to Opus, AAC or MP3. Quality comes from the request
  (original, high, standard, data saver, custom bitrate), a device override or the listener's preference.
  Transcodes are cached and the cache is trimmed to `transcoding.cache_limit_gb`. Lossy files are never
  upscaled, and a transcode is never called lossless. `stream-info` explains the choice. Tracks now carry
  loudness data (ReplayGain, or a gain from analyzed loudness) for volume normalization.
- Web UI for Phase 7: a smart playlist rule builder (nested any/all groups, live preview, templates, errors
  shown on the rule that caused them) and smart playlist pages with refresh and reshuffle; custom tags in the
  editor, bulk edit, tag pages and Settings → Tags; 1-5 star ratings. Home now shows recommendation shelves
  (Start here for new listeners), Discover lists the day's mixes, mixes open as pages that can be saved as
  playlists, Start radio keeps the queue filled, artist pages show Fans also like, and Don't recommend plus
  Settings → Recommendations (unhide, diversity, On Repeat period). Search shows removable interpretation
  chips, Save as smart playlist, playlists/genres/moods/tags, suggestions and recent searches. Add to playlist
  opens as a dialog on narrow screens. Plays started from mixes, radio, genre/mood/tag pages and Recently
  Played are recorded again (the player sent context types the server rejected).
- Phrase search (Phase 7c backend): searches like "chill songs under four minutes", "unplayed rock" or "favorite
  songs by …" are understood as filters (shown as removable chips, reusable as smart playlist rules) while other
  words still match names; playlists, genres, moods and tags in results; suggestions; recent searches synced
  across devices.
- Recommendations and radio (Phase 7b backend): per-listener taste from plays, completions, skips, likes and
  ratings; Daily Mixes, Discover, On Repeat, Repeat Rewind, New in Your Library, a time-of-day mix and mood mixes,
  stable for the day; track and artist radio that continues without repeats; related artists; hiding tracks and
  artists; a diversity preference; a cold start for new listeners. Only tracks in the library are recommended.
- Smart playlists (Phase 7a backend): nested all/any rules over 29 fields (genre with sub-genres, mood, language,
  tag, BPM, key, energy, year, dates, plays, skips, likes, ratings, format and quality…), preview, ordering including
  a stable shuffle, track and duration limits; entries refresh automatically when the library, metadata or the
  owner's listening data change, plus on a schedule; templates for the specification's examples. Custom tags and
  1-5 track ratings.
- Web UI for Phase 6b–6d: MusicBrainz tab in the track editor (status, look up now, search and choose, reject),
  moods/activities/languages in the editor with suggestions to accept or dismiss, audio analysis details, browsing
  by mood, activity and language, the review dashboard (/review), the duplicates page with keep both / merge,
  Settings → Audio analysis, and MusicBrainz and Last.fm status cards.
- Optional Last.fm tags (your own API key in `SONARA_LASTFM_API_KEY`): track or artist top tags fill in genres for
  tracks without any and suggest moods and activities weighted by tag strength.
- Duplicate detection (Phase 6d backend): Chromaprint fingerprints computed by the analysis runner, duplicate groups
  by ISRC, MusicBrainz recording id or matching fingerprints (identical / same recording) and by metadata when no
  fingerprint can confirm (possible); different versions are never flagged. Resolve by keeping both (remembered) or
  merging into the best-quality track — playlists, favorites, ratings, statistics and history follow, extra files
  are kept, or moved to Sonara's trash on request (never from read-only libraries).
- Web UI for metadata (Phase 6a): genre and era browsing (genre pages include sub-genres; Uncategorized), the track
  editor with lock toggles, source badges, file tags and history with undo, bulk editing with selection in track
  lists, album and artist editing with covers, pictures and merges, Settings → Genres (taxonomy, aliases, ignored
  spellings, review of genres found in tags) and Settings → Metadata (precedence order and the change history).
- Moods, activities, languages and audio analysis (Phase 6c backend): seeded moods and listening activities with
  tag aliases, classification from file tags, MusicBrainz tags, local audio analysis and rules with source and
  confidence, review suggestions with accept/dismiss, editor locks; languages from tags, MusicBrainz, writing
  system and instrumental markers (never nationality); optional CPU-only analysis with FFmpeg + numpy measuring
  EBU R128 loudness and loudness range, peak, tempo, key (with Camelot) and silence, plus labelled energy and
  danceability estimates; review dashboard counts; browsing by mood, activity and language. Mood and language
  tags are now read from files.
- MusicBrainz enrichment (Phase 6b backend): background lookups by recording id, ISRC or version-aware search,
  verified matches applied as authoritative data and search matches as enrichment (locks always respected),
  album-preserving release choice, genres mapped through the taxonomy, label/album type/original year/language,
  a review queue for uncertain matches, manual search and choice, rejection, refresh after the metadata refresh
  interval or when identifying tags change; Cover Art Archive front covers; a shared one-request-per-second
  limit with back-off, a descriptive User-Agent (`SONARA_MUSICBRAINZ_CONTACT`) and response caching.
- Subscription entries expose album, ISRC and found YouTube candidates; `POST /subscriptions/{id}/entries/{entry_id}/acquire`
  downloads a hand-picked candidate.
- Planned LRCLIB lyrics provider (download and store lyrics for offline use) added to the architecture and integration registry.

### Changed
- The guides moved to their own repository, [Open-Sonara/Sonara-Docs](https://github.com/Open-Sonara/Sonara-Docs): installation, configuration, troubleshooting, backups, developers, modules and SDKs. API.md, DATABASE.md, PROGRESS.md, DEPENDENCIES.md, BENCHMARKS.md and the module protocol file stay in `docs/`, next to the code.
- The SDKs moved to their own repository, [Open-Sonara/Sonara-SDK](https://github.com/Open-Sonara/Sonara-SDK). The example module, Listening Journal, moved to [Open-Sonara/Sonara-Modules](https://github.com/Open-Sonara/Sonara-Modules). The server keeps the protocol contract (`docs/module-protocol-v1.json`) that the SDKs test against. The SDKs are now MIT-licensed; Sonara stays AGPL-3.0-or-later.
- Files removed when merging duplicates move to the quarantine folder (`/data/quarantine/duplicates`) instead of
  `/data/trash`.
- The project moved to the Open-Sonara organization: github.com/Open-Sonara/Sonara; container images are
  published as `ghcr.io/open-sonara/sonara-server`, `-web` and `-gateway`.

### Fixed
- Video thumbnails (Phase 16) were rejected by the artwork table's `source` constraint, which stopped cataloguing local videos when FFmpeg was installed; migration 0034 allows them.
- External discovery: `acquire` and `always` on an original recording need `acquisition.request`. The gateway allows Last.fm artwork.
- Outbound requests read with a size limit (module manifests, the module directory) no longer fail on compressed answers: the body was decoded twice, which broke reading from GitHub.
- Compilations: removing an import's virtual tracks also removes the album and artists made for them once nothing else uses them. `segment` carries `source_title`. An album's lengths are recorded as `chapter_origin: album` rather than `durations`.
- Modules: a failed call to a module no longer turns into a server error (a reserved logging key), so unreachable modules can be enabled, checked, reconfigured and removed. A test now refuses reserved keys in log fields.
- Saving preferences from an older copy no longer turns module sharing off or clears recent searches.
- Webhook address hints hide everything after the first path segment, where services often put tokens.
