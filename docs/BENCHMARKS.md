# Benchmarks

Measured, not estimated: response times of the API with synthetic libraries of 10 000, 100 000 and 300 000 tracks. The numbers show how Sonara scales. Your own will differ with hardware, especially on a NAS.

## How it was measured

- **Data** (`server/benchmarks/seed.py`, run against an empty database):
  - a library of N tracks: 1 artist per 8 tracks, about 10 tracks per album, 10 % of tracks with a featured artist, 1–2 genres per track
  - one heavy listener: 100 000 listening events over two years (10 000 for the 10k library), favorites and per-track statistics
  - 50 small playlists and one playlist of 10 000 entries
- **Requests** (`server/benchmarks/run.py`):
  - Each runs in-process through the real application (routing, authentication, database and serialization), with the gateway and network left out.
  - Two warm-up runs, then 7 measured runs. The table shows the median and, in brackets, the slowest run, in milliseconds.
- **Machine:** AMD Ryzen 7 9800X3D (8 cores), 32 GB RAM, SATA SSD, Windows 11. PostgreSQL 17.6 with default settings (`shared_buffers` 128 MB), Python 3.12, one API process.

Reproduce (from `server/`, with an empty database you can throw away):

```bash
SONARA_DATABASE_URL=postgresql+psycopg://USER:PASS@HOST:PORT/sonara_bench uv run python -m benchmarks.seed --tracks 100000
SONARA_DATABASE_URL=… SONARA_REDIS_URL=redis://… uv run python -m benchmarks.run --label "100k tracks"
```

## Results

| Request | 10 000 tracks | 100 000 tracks | 300 000 tracks |
|---------|---:|---:|---:|
| Tracks, first page (50) | 13 (14) | 15 (19) | 15 (19) |
| Tracks, page 20 by cursor | 13 (13) | 20 (21) | 16 (18) |
| Albums, first page (50) | 8 (8) | 12 (15) | 11 (12) |
| Artists, first page (50) | 15 (15) | 134 (152) | 12 (14) |
| Album page | 12 (13) | 13 (14) | 12 (15) |
| Artist page | 17 (21) | 19 (23) | 31 (33) |
| Search, one word | 23 (31) | 61 (62) | 96 (159) |
| Search, with a typo | 19 (23) | 54 (69) | 68 (102) |
| Search suggestions | 9 (18) | 8 (9) | 8 (9) |
| Phrase search ("unplayed … from the 2010s") | 63 (211) | 431 (481) | 935 (980) |
| Genres with track counts | 14 (17) | 191 (274) | 661 (718) |
| Sidebar playlists | 12 (13) | 58 (64) | 24 (24) |
| Playlist entries, first 200 of 10 000 | 35 (154) | 54 (58) | 52 (59) |
| Playlist entries, first 200 of 10 000, by title | 47 (156) | 104 (544) | 234 (266) |
| Playlist entries, first 200 of 10 000, by artist | 62 (159) | 138 (608) | 285 (381) |
| Liked Songs, first page | 13 (14) | 16 (20) | 18 (19) |
| Smart playlist preview (genre and play-count rule) | 32 (34) | 346 (411) | 1 063 (1 185) |
| Track radio | 55 (160) | 564 (995) | 822 (1 690) |
| Home recommendations (cached for the day) | 37 (41) | 50 (57) | 46 (57) |
| Home recommendations (first build of the day) | 802 | 7 001 | 17 341 |
| Statistics overview, all time (100 000 plays) | 49 (50) | 502 (589) | 1 003 (1 144) |
| Top artists, last year | 15 (17) | 131 (161) | 229 (356) |
| Daily listening, last year | 9 (10) | 35 (40) | 29 (32) |
| Wrapped, this year | 97 (99) | 1 118 (1 418) | 1 308 (2 083) |
| Admin overview | 17 (25) | 80 (97) | 192 (406) |

Seeding took 4 s, 32 s and 77 s.

## What the first run found, and what changed

The first run at 100 000 and 300 000 tracks found real problems, fixed before these numbers were taken:

- **A failure, not just slowness.** Building the recommendation index sent every track id as a separate query parameter. At 100 000 tracks this crossed PostgreSQL's limit of 65 535 parameters and the request failed. Long id lists are now sent as one array parameter (`= ANY(:ids)`) throughout. This also removed a second of driver-side query parsing from large playlist responses.
- **Album and artist pages, and search,** counted tracks for every album and artist in the library on every request (753 ms for a page of artists at 300 000 tracks; 842 ms per search). Counts are now worked out only for the rows returned, and new indexes let PostgreSQL read pages in order (12 ms and 96 ms).
- **Sorting a 10 000-entry playlist by title** returned and serialized all 10 000 entries (3.5 s). Every order is now sorted by the database and paginated.
- **Radio and daily mixes** scored every track in Python. They now score a reproducible sample of at most 20 000 related candidates (radio 2.2 s → 0.8 s at 300 000 tracks).
- **Genre statistics** are aggregated in SQL instead of in Python (statistics overview 2.3 s → 1.0 s).

## What's still slow

- **The first recommendations of the day** take 7 s at 100 000 tracks and 17 s at 300 000. They're built once per listener per day and cached, so only that first visit waits.
- **Smart playlist previews, phrase search and genre counts** scan the whole library. At 300 000 tracks they take about a second. Saved smart playlists refresh in the background, so playing them isn't affected.
- **Statistics for all time and Wrapped** take about a second for 100 000 plays. With long histories they are several times faster from 1.15 on ([Counting for Insights](#counting-for-insights-phase-43)).

Everything people do constantly (browsing, paging, search, playlists, Liked Songs, the cached home page) stays within about 100 ms at 300 000 tracks on this machine. Expect roughly 2–5 times these numbers on typical NAS hardware.

## Importing listening history (Sonara Migration, Phase 38)

One import of a long listening history through the migration engine: the history category of one personal source, from fetching through matching, deduplication, inserting and the after-pass that rebuilds per-track statistics. Measured with `test_a_large_import_stays_within_memory_bounds` in `server/tests/integration/test_migrate_history.py`, on the machine above, with a test database (not the benchmark seed).

- **Data:** a source that yields N plays four minutes apart, starting in 1990, cycling through 24 recordings: 4 in the library, 20 that aren't (imported as unmatched plays with their snapshots). A third of the plays have no duration. Recordings are matched by a stand-in for the identity resolver (ISRC, then exact title), so the numbers are the importer's own, without MusicBrainz lookups.
- **What's timed:** the whole job, from `engine.run` to the job's end, with records arriving page by page as they would from ListenBrainz, Last.fm or an export file.

| Plays | Time | Rate | Peak process memory (before → after) |
|------:|-----:|-----:|-------------------------------------:|
| 10 000 | 1.8 s | 5 524/s | — |
| 100 000 | 17.6 s | 5 672/s | 270 MiB → 276 MiB |
| 1 000 000 | 190.2 s | 5 258/s | 270 MiB → 278 MiB |

A second run of 1 000 000 plays took 184.0 s (5 433/s). The import's memory doesn't grow with the history: with memory tracing on, 3 000 plays peaked at 3.9 MiB traced and 12 000 plays at 2.4 MiB (the test asserts that four times the plays stay under twice the memory, that a batch of 1 000 plays sends one `migration.records_imported` event, and that each distinct recording is looked up once per batch).

Reproduce (from `server/`, against a test database you can throw away):

```bash
SONARA_HISTORY_BENCHMARK=1000000 SONARA_TEST_DATABASE_URL=postgresql+psycopg://USER:PASS@HOST:PORT/sonara_test uv run pytest -q -s tests/integration/test_migrate_history.py -k large
```

**What the first run found.** The first version inserted each batch of plays as one multi-row `INSERT … VALUES` statement with a parameter per value and ran at about 110 plays a second, so a million plays would have taken two and a half hours. Plays and their provenance are now inserted as one statement per batch of 1 000 that passes each column as an array (`INSERT … SELECT … FROM unnest(…) ON CONFLICT DO NOTHING`), about 50 times faster. Merging two duplicate plays also lost the second play's provenance (it was copied, then deleted with the play); it's now moved to the kept play.

## Time Machine (Phase 41)

One heavy listener's history read through Sonara Time Machine: building its summaries (monthly per recording, daily per source) and the reads its pages make. Measured with `server/benchmarks/timemachine.py` on the machine above, against an empty database, in one process without HTTP (the service calls the routes make).

- **Data:** a library of 5 000 tracks (600 artists, 1 000 albums) and one person in Europe/Berlin with 1 000 000 listening events over 12 years, written with `COPY`: 88 % native plays, 10 % imported from one source (a quarter known only to the day, half without a duration), 2 % unmatched imported plays known only by title and artist. 60 % of plays go to 800 favorite tracks.
- **What's timed:** the full rebuild of the person's summaries, a rebuild after one month changed, then reads (two warm-up runs, then the median and, in brackets, the slowest of 7). "On This Day reads" are the recordings played within three days of today's date in each of the 11 earlier years. Realtime events aren't sent (Redis isn't measured).

| Measured | Time |
|---|---:|
| Full rebuild (143 months) | 17.8 s |
| Rebuild after one changed month | 0.16 s |
| Timeline of a year (12 months and a heatmap of days) | 21 ms (21) |
| Timeline of a month, by day | 19 ms (21) |
| Period statistics of a year (totals, top recordings, artists, albums, genres, first known listens, coverage) | 237 ms (498) |
| Period statistics of a month | 119 ms (134) |
| Period statistics of the current month (read from raw events) | 94 ms (314) |
| On This Day reads (±3 days in each earlier year) | 120 ms (142) |
| Coverage summary | 25 ms (26) |
| Available periods | 41 ms (46) |

Seeding took 42 s (not part of Time Machine). The targets were a full rebuild within 3 minutes and reads within 300 ms.

Reproduce (from `server/`, with an empty database you can throw away):

```bash
SONARA_DATABASE_URL=postgresql+psycopg://USER:PASS@HOST:PORT/sonara_bench_tm uv run python -m benchmarks.timemachine --events 1000000
```

**What the first runs found.** Period statistics of a year took 1.6 s: counting the recordings first known in the period read every recording's all-time totals. They now look only for an earlier play of each recording through the `(user_id, recording_key)` index (0.9 s → 30 ms). Ranking artists, albums and genres checked the same tracks' visibility three times; once is enough. Reads planned before the new summary tables had statistics were twice as slow, so a build that rewrote at least 12 months analyzes them (about a second here) instead of waiting for autovacuum.

**Listening eras, comparisons and nostalgia recommendations.** Measured with `server/benchmarks/timemachine_eras.py` on the same seed (5 000 tracks, one person, 1 000 000 events over 12 years), on a local Postgres shared with other test runs, so the times are pessimistic. Median and, in brackets, the slowest run:

| Measured | Time |
|---|---:|
| Era analysis in quarters (read and segmented) | 10.7 s (10.8) |
| Era analysis in years (read and segmented) | 4.1 s (4.4) |
| Era analysis stored (49 windows, 1 era) | 9.8 s |
| Compare two years, all dimensions (uncached) | 1113 ms (3757, the first, cold) |
| Compare six years, all dimensions (uncached) | 2203 ms (2248) |
| Compare two years (cached) | 2 ms (2) |
| Recommendations for a year, `authentic` | 451 ms (666) |
| Recommendations for a year, `historical_library` | 747 ms (872) |
| Recommendations for a year, `era_discovery` | 379 ms (737) |
| Recommendations for a year, `then_and_now` | 435 ms (710) |
| Recommendations for a year, `extended` | 519 ms (786) |

Seeding took 46 s and the full rebuild 25.5 s on that shared machine. Era analysis runs as a job (about 0.2 s per window; half of it reads each window's recordings, about 15 % is the running merge). An uncached comparison is mostly the foundation's reads (a year's recordings from the summaries, catalog facts for the tracks, coverage); repeated comparisons come from the cache. The test suite also checks that ten years (23 520 plays, 40 quarters, 5 eras) are analysed well under 20 s.

```bash
SONARA_DATABASE_URL=postgresql+psycopg://USER:PASS@HOST:PORT/sonara_bench_tm uv run python -m benchmarks.timemachine_eras --events 1000000
```

## Counting for Insights (Phase 43)

One heavy listener's history as Statistics, Rewind and Insights read it: counting it into summaries (per recording and month, per day, per hour with device, source and quality, and listening sessions) and the numbers on their pages. Measured with `server/benchmarks/insights.py` on the machine above, against an empty database, in one process without HTTP.

- **Data:** the library and the person of the Time Machine benchmark: 5 000 tracks, 12 years, Europe/Berlin, imported and unmatched plays among them.
- **What's timed:** two warm-up runs, then the median and, in brackets, the slowest of 5. Counting is timed once per run.
- **Before and after:** 1.15's counting against the version before it, one after the other, each on its own database with the same seed. Other test runs used the same machine and Postgres at the time, so the times are pessimistic and vary: the tables show the better of two runs for each number (of three at 100 000 plays).

| 1 000 000 listening events | Before | 1.15 |
|---|---:|---:|
| Counting everything (143 months) | 24.2 s | 23.9 s |
| Counting one changed month again | 0.16 s | 0.21 s |
| Statistics overview, all time | 3722 ms (4042) | 728 ms (752) |
| Statistics overview, 30 days | 884 ms (951) | 232 ms (404) |
| Top tracks, all time | 113 ms (239) | 266 ms (329) |
| Top artists, last year | 863 ms (895) | 301 ms (334) |
| Daily history, last year | 70 ms (71) | 22 ms (24) |
| Wrapped, this year | 4698 ms (4984) | 521 ms (625) |
| Rewind of last year, built | 5055 ms (7546) | 1143 ms (1195) |

Over six pairs of runs, counting everything took between 0.87 and 1.52 times as long as before and 1.11 times in total, with the load of the machine making most of the difference. It now fills two more summaries. The target was at most 1.2 times.

| 100 000 listening events | Before | 1.15 |
|---|---:|---:|
| Counting everything (143 months) | 3.0 s | 5.4 s |
| Counting one changed month again | 0.04 s | 0.07 s |
| Statistics overview, all time | 358 ms (371) | 480 ms (534) |
| Statistics overview, 30 days | 104 ms (112) | 100 ms (246) |
| Top tracks, all time | 37 ms (38) | 83 ms (85) |
| Top artists, last year | 28 ms (37) | 87 ms (285) |
| Daily history, last year | 7 ms (9) | 10 ms (13) |
| Wrapped, this year | 261 ms (297) | 234 ms (405) |
| Rewind of last year, built | 468 ms (646) | 564 ms (624) |

With 100 000 plays spread over 12 years, most recordings have one play a month, so the summaries are nearly as long as the history and reading them saves nothing: an overview of all time takes about 0.1 s longer than before, and counts more (recordings that aren't in the library, time with songs that were skipped). Counting everything takes longer too (a job in the background). An overview of all time used to grow with the history: ten times the plays took ten times as long, now 1.5 times.

What Insights reads, at 1 000 000 events:

| Measured | Time |
|---|---:|
| Overview numbers of a year (totals, different recordings, active days, most active day, streaks) | 21 ms (22) |
| Overview numbers of a lifetime | 323 ms (401) |
| Streaks of a lifetime | 56 ms (145) |
| Hours by weekday, a year | 8 ms (10) |
| Hours by weekday, a lifetime | 125 ms (126) |
| By device, a lifetime | 69 ms (73) |
| Top 50 artists of a year | 189 ms (278) |
| Top 50 artists of a lifetime | 587 ms (642) |
| Sessions of a year (stored) | 34 ms (124) |
| Sessions of a year, another gap (put together from plays) | 336 ms (367) |

The target for a lifetime's overview numbers was 400 ms.

The pages of Insights about listening (`--part listening`), each counted anew with everything on it and, where it compares, the year or the 30 days before. Three runs on 18 December 2026, the best of them for each number; other test runs kept the machine 50 to 100 % busy meanwhile, so the times are pessimistic. The person played nearly all of the 5 000 tracks in every year, which is the expensive case: what the library says has to be read for all of them.

| Measured | Time |
|---|---:|
| Overview, 30 days | 384 ms (624) |
| Overview, last year | 567 ms (681) |
| Overview, this year | 629 ms (731) |
| Overview, all time | 671 ms (806) |
| Overview, last year, one genre | 145 ms (346) |
| Ranking, tracks, last year | 143 ms (291) |
| Ranking, artists, last year | 161 ms (318) |
| Ranking, albums, last year | 157 ms (343) |
| Ranking, genres, last year | 158 ms (331) |
| Ranking, playlists, last year | 161 ms (166) |
| Ranking, producers, last year | 130 ms (142) |
| Ranking, versions, last year | 167 ms (193) |
| Ranking, artists, all time | 202 ms (368) |
| Ranking, artists by consistency, all time | 745 ms (1042) |
| Hours and weekdays, last year | 13 ms (13) |
| Hours and weekdays, last year, one genre | 70 ms (245) |
| Hours and weekdays, all time, one genre | 184 ms (340) |
| History, all time, first 50 | 23 ms (25) |
| History, all time, one genre | 175 ms (360) |
| Sessions, all time, the longest | 339 ms (558) |
| One session | 75 ms (77) |
| Four sessions compared | 218 ms (367) |
| One artist, all time | 421 ms (674) |
| Five artists compared, all time | 399 ms (414) |
| One album, all time | 98 ms (111) |
| Albums never heard in full | 241 ms (389) |
| One track, all time | 153 ms (169) |
| Favorites without a play for long | 67 ms (82) |
| Last year beside the year before, nine sections | 941 ms (1056) |
| Last year beside three other years, nine sections | 2194 ms (2338) |

The targets were 400 ms for an overview, 500 ms for a ranking and 1 s for a heatmap with a filter. The overview of 30 days, the rankings by plays and the heatmaps meet them. **An overview of a year or of all time doesn't** (about 0.6 to 0.7 s), and neither does a ranking of all time by consistency, for which every week of every recording is looked at. Pages are kept for ten minutes or until something new was counted, so opening one again doesn't count it again.

Plays recorded from 1.15 on also say on which device and from what they were played, in which quality, over which network and which parts were heard. With all native plays saying so (`--described`, three devices), counting everything took 25.4 s, the overview numbers of a lifetime 255 ms (403), by device 63 ms (64), and the statistics overview of all time 765 ms (903). The summaries of those 1 000 000 plays take 273 MB with their indexes (months 181, hours 58, sessions 32, days 2), the plays themselves 685 MB.

**Summarized plays.** With a limit for single plays, old months are added up for good. One person's 200 000 events (18 December 2026, other test runs on the same machine): summarizing the 131 months older than 400 days took 59.5 s, half a second a month, each in a transaction of its own. `--summarized` then reads from sums what it read from plays before, and takes as long:

| Measured, 200 000 events | From plays | 131 of 143 months summarized |
|---|---:|---:|
| Overview numbers of a lifetime | 203 ms (519) | 224 ms (393) |
| Overview, all time | 844 ms (1032) | 691 ms (862) |
| Ranking, artists, all time | 178 ms (451) | 268 ms (470) |
| Hours and weekdays, all time, one genre | 162 ms (476) | 262 ms (522) |
| One artist, all time | 576 ms (619) | 452 ms (691) |
| Last year beside three other years, nine sections | 1920 ms (2211) | 2148 ms (2453) |

It doesn't save space: the sums are there anyway, and what each song counted on each day is added to them (488 MB at the end of this run, right after the writing, beside 138 MB of plays before). The limit is for servers that shouldn't keep single plays.

Reproduce (from `server/`, with an empty database you can throw away; a run with `--part pages` also works in a checkout of an older version, with this folder copied there):

```bash
SONARA_DATABASE_URL=postgresql+psycopg://USER:PASS@HOST:PORT/sonara_bench_insights uv run python -m benchmarks.insights --events 1000000
```

**What the first runs found.** The first version counted in 48 s and read a lifetime's overview in 605 ms. Plays known by their names were written with a parameter per value, which took longer to plan than to run; sessions were put together twice around every month's end and sent through Python; the planner's statistics were refreshed for every column, titles included. Reading a lifetime sorted every month of every recording to find its latest title: adding up first and looking titles up afterwards took the first 50 tracks of all time from 1104 ms to 266 ms.

## Blend (Phase 42)

Taste profiles, musical compatibility and what tastes have in common, for Blends of 2, 5 and 10 people. Measured with `server/benchmarks/blend.py` on the machine above, against an empty database, in one process and without HTTP. Other test runs used the same machine and Postgres at the time, so the times are pessimistic.

- **Data:** a library of 100 000 tracks by 8 000 artists (each at home in one of 24 genres, three quarters of the tracks with an analyzed file, 2 000 songs in two recordings) and ten people, each with three favorite genres: one with 1 000 000 listening events over 12 years, nine with 60 to 50 000. The first one has played nearly every recording in the library at least once.
- **What's timed:** building profiles as the `profile` job does, comparing people and looking for what they have in common as the `compatibility` job does, then what the pages read (two warm-up runs, then the median and, in brackets, the slowest of 7). Redis isn't measured.

| Measured | Time |
|---|---:|
| Time Machine counts everyone's history (not part of Blend) | 32 s |
| Profile of 914,976 counted plays | 5.4 s (again 5.4 s) |
| Profiles of the other nine (60 to 50,000 plays) | 0.05 to 1.03 s |
| Is a profile out of date? (hourly, per person; the heavy listener) | 8 ms (9) |
| Page: my taste (the heavy listener) | 36 ms (39) |
| 2 people: comparing (1 pair, profiles read) | 22 ms |
| 2 people: analysis and bridges (the job) | 2.4 s |
| 2 people: page: what you have in common, before the job | 11 ms |
| 2 people: page: compatibility | 14 ms (16) |
| 2 people: page: what you have in common | 33 ms (34) |
| 5 people: comparing (10 pairs, profiles read) | 63 ms |
| 5 people: analysis and bridges (the job) | 2.4 s |
| 5 people: page: what you have in common, before the job | 6 ms |
| 5 people: page: compatibility | 23 ms (25) |
| 5 people: page: what you have in common | 40 ms (450) |
| 10 people: comparing (45 pairs, profiles read) | 399 ms |
| 10 people: analysis and bridges (the job) | 3.6 s |
| 10 people: page: what you have in common, before the job | 7 ms |
| 10 people: page: compatibility | 69 ms (479) |
| 10 people: page: what you have in common | 51 ms (63) |

Seeding took 71 s (not part of Blend). The targets were a profile within 5 s and every page within 300 ms. The profile of the heavy listener is **0.4 s over** while other test runs used the machine; run it again on a quiet one. Two pages had a single slow run (450 and 479 ms). One like them, looked into on an earlier run, was a full garbage collection of the benchmark's process, which still holds everything the job before it had read; in Sonara, pages and jobs run in different processes.

Reproduce (from `server/`, with an empty database you can throw away):

```bash
SONARA_DATABASE_URL=postgresql+psycopg://USER:PASS@HOST:PORT/sonara_bench_blend uv run python -m benchmarks.blend --events 1000000 --tracks 100000
```

**What the first runs found.** The profile of the heavy listener took 13.7 s. A third of it was Python's garbage collection walking over millions of live rows (it is now off while a profile is built), another part was adding up the same windows several times and looking up 20,000 recordings for each. Now each window is added up once and the 6,000 most played recordings of each are looked up; plays, first and last days still count everything. Looking for what people have in common took 3.2 to 5.7 s and was first done when the page was opened; now only the job does it, and the page says that it's on its way.

### Playlists (generation)

The same data and script, for Blends of 2, 5 and 10 of those people (the heavy listener in each) with playlists of 50 and 200 tracks: the first playlist and a refresh, each as the worker runs the `generate` job (`jobs.run`: profiles checked, the search for discoveries, the plan, storing it with what follows it), and the plan alone (`generate_plan.make`, median of 3). Each of these starts with nothing kept of artists like others (see below), as on another worker process or after the library changed; one more refresh uses what the jobs before it kept. Everything that uses Redis kept it in memory.

Measured on 2026-12-17, before and after the change below, in one session against the same seeded database: three runs of each, taken in turns, and the table has the medians. Other builders' test runs used the machine and the same Postgres all along: 19 to 100 % CPU load on 16 logical processors when a run started, mostly 40 to 60 %, so single runs differed by up to a third (the slowest "before" of a 10-person first playlist took 80 s).

| Blend | First playlist (the job) | Refresh (the job) | Refresh, similar artists kept | The plan alone |
|---|---:|---:|---:|---:|
| 2 people, 50 tracks | 24.5 s → **9.1 s** | 9.4 s → **3.9 s** | **3.1 s** | 12.0 s → **4.2 s** |
| 2 people, 200 tracks | 19.0 s → **5.7 s** | 9.7 s → **4.8 s** | **3.5 s** | 9.4 s → **4.5 s** |
| 5 people, 50 tracks | 35.3 s → **7.8 s** | 20.0 s → **6.3 s** | **4.4 s** | 19.4 s → **6.3 s** |
| 5 people, 200 tracks | 38.2 s → **8.2 s** | 19.5 s → **6.7 s** | **4.7 s** | 19.0 s → **6.7 s** |
| 10 people, 50 tracks | 58.7 s → **12.6 s** | 28.9 s → **8.4 s** | **6.2 s** | 28.4 s → **9.2 s** |
| 10 people, 200 tracks | 58.0 s → **14.3 s** | 30.6 s → **10.3 s** | **7.8 s** | 30.0 s → **9.4 s** |

Every Blend is well within the target of 30 s, a 10-person first playlist with more than half of it to spare. (The first job of a process also loads what Python and SQLAlchemy load once, so the first row's first playlist is slower than the second's.) The whole script, run once more after the change on a fresh database (33 to 40 % load), gave 12.6 and 13.7 s for the 10-person first playlists, 10.2 and 10.0 s for their refreshes, and taste rows close to those above: the heavy profile 5.1 s (again 4.5 s), the analysis jobs 2.0, 3.2 and 4.3 s, every page within 100 ms but one slow run of 607 ms.

**Where the time went.** Profiled per function and per SQL statement, before the change: `generate_pools.learn_similar` asked `analysis.similar_artists` once per seed artist (16 for two people, 40 for five, 60 for ten), 0.36 to 0.46 s each: 60 to 80 % of every plan (ten people: 22 of 29 s). A first playlist did it twice, in the search for discoveries (`discover.first`, 26 s for ten people) and in the plan. The next largest part was looking for bridges (`analysis.bridges`): 1.8 to 3.8 s a plan.

**What changed.** `bridging.similar_to_each` answers for all seed artists of a run together. Each query is made once for all of them (the seeds' tracks and what is known about them, who they worked with, how many tracks each artist has in each of the seeds' genres, the tracks of the artists looked at more closely), and each seed gets the answer it got alone: for ten people about 2 s instead of 21 s. The answers are facts of the library only (genres, moods, credits; never anyone's listening, nor who asked), so the worker keeps them in memory, by artist, for up to an hour: the search for discoveries and the plan of a first playlist ask once, and later jobs on the same worker don't ask again while the library stays as it was. Checking that takes 50 to 80 ms: a count and the latest change of each table the answers come from (tracks, artists, genres and their tags, credits, versions and links of recordings, moods, locked fields). Any change there drops everything kept.

**The same playlists.** The discoveries, the first playlist and a refresh of each of these six Blends, made before and after the change with the same seeds and times, are identical (tracks, order, reasons with their people and seeds, shares, counts and warnings). In the test suite, every answer about similar artists (3,227 artists in 97 tests) was also worked out by the code from before, and all were the same.

**The largest part now** is looking for bridges: 3.8 s of a 10-person plan, 3.2 s of it in 266 SQL statements. The tracks of each pair of opposite genres (`bridging._sql_sides`) are worked out again in each of the four or five queries about that pair; working them out once per pair is the next step if plans need to get faster still.

Reproduce: the command above; the generation rows come at the end of the same table.

## Counting stream requests (Sonara Insights, Phase 43)

Since Phase 43 Sonara counts the traffic of every stream, also on servers with only local folders (before, only servers with remote storage did). A player that reads ahead in pieces sends over a hundred requests for one song, so this is where counting could hurt. `server/benchmarks/streams.py` plays one 10 MB file over HTTP, piece by piece, from three servers: the version before the change, the version with it, and that version with `insights.meter_local_streams` off (neither the first nor the last counts).

Each server is a process of its own (uvicorn, without the gateway) with its own database; the player is another process that takes turns between them: 8 rounds per row, 50 to 400 requests per server and round, after one round to warm up. Each cell has the median time of a request, the 95th percentile in brackets, requests per second, and the server's processor time per request.

| Requests | Before | Counted | Counting off |
|---|---:|---:|---:|
| 1 player, 64 KiB pieces | 17.7 ms (82.6), 26/s, 14.1 ms CPU | 17.9 ms (83.9), 34/s, 14.3 ms CPU | 17.7 ms (82.8), 33/s, 13.5 ms CPU |
| 1 player, 4 KiB pieces | 15.0 ms (73.7), 42/s, 13.1 ms CPU | 16.1 ms (77.1), 36/s, 14.4 ms CPU | 15.6 ms (76.2), 40/s, 13.2 ms CPU |
| 8 players, 64 KiB pieces | 95.1 ms (156.1), 72/s, 13.9 ms CPU | 101.0 ms (165.5), 68/s, 14.4 ms CPU | 97.6 ms (158.1), 70/s, 14.1 ms CPU |
| 1 player, 1 MiB pieces | 21.1 ms (80.6), 24/s, 17.9 ms CPU | 22.3 ms (82.4), 25/s, 17.0 ms CPU | 21.5 ms (79.8), 27/s, 18.0 ms CPU |

With one player the median request takes 0.2 to 1.2 ms longer when it's counted, with eight at once 6 ms (of 95); the processor time per request goes from 0.9 ms less to 1.3 ms more. The two servers that don't count differ by up to 2.5 ms among themselves, so on this busy machine it can't be said more exactly. What a request costs is checking who asks and finding the file, as before. Every request and byte was counted: 9,650 requests and 927,334,400 bytes after this run and a shorter one before it, exactly what the player had asked for.

**Why it costs little.** When an answer ends, its numbers go to a list in memory and a background thread adds up what came together and writes it to Redis in one go. The answer itself never waits for Redis, and a Redis that's slow or away holds up nobody.

Measured on 2026-12-18 on the machine above while other builds used all of its processors (100 % load from start to end), so the times are higher than on a quiet machine, and the 95th percentile says more about the machine than about Sonara. Compare the columns, not the numbers with other tables. Redis was the Python stand-in `fakeredis` in a process of its own, as this machine has no Redis: a real one answers faster, and its time isn't in the server's processor time either way.

Reproduce (from `server/`, with an empty database and an empty Redis database you can throw away; for a comparison start one server per version, each on its own port, and name them all):

```bash
SONARA_DATABASE_URL=postgresql+psycopg://USER:PASS@HOST:PORT/sonara_bench SONARA_REDIS_URL=redis://… uv run python -m benchmarks.streams serve --port 8101
uv run python -m benchmarks.streams load "counted=http://127.0.0.1:8101"
```

## The library's pages of Insights (Phase 43)

What the library holds, how complete its metadata is, its audio quality and how much of it is used, at 300,000 tracks. A job counts all of it once a day and the pages read what it stored; lists, questions and a person's own use are counted when somebody asks. Measured with `server/benchmarks/insights_library.py`.

- **Data:** the library of `benchmarks.seed` (300,000 tracks, 37,500 artists, 30,000 albums, 100,000 plays of one person), described by the benchmark as a used one is: ISRCs on 60 % of the tracks and MusicBrainz ids on half, covers on 80 % of the albums, lyrics, fingerprints for 80 % and analyses for 75 % of the files, a deep analysis for a third, a quality status for every track, 450,000 rows of what tags and MusicBrainz say, 6,000 groups of duplicates, 20,000 downloads, two more listeners and one person who sees no explicit tracks.
- **What's timed:** the job's parts and the whole job, once each; then requests through the real application in one process, with Redis emptied before every request, so nothing comes from a cache: two warm-up runs, then the median and, in brackets, the slowest of 5, in milliseconds.

| The daily job | Time |
|---|---:|
| What the library holds | 2.8 s |
| Metadata health (22 checks, the list of tracks added lately and the score) | 5.6 s |
| Audio quality | 3.8 s |
| What anybody uses | 2.6 s |
| All of it, as the worker runs it | 14.1 s |

| Request | Time (ms) |
|---|---:|
| Page: library | 27 (57) |
| Page: metadata health | 32 (35) |
| Page: audio quality | 33 (34) |
| Page: what anybody uses | 26 (31) |
| Page: what you use (then kept for ten minutes) | 3 603 (4 408) |
| Counting the library for somebody with restrictions (a job) | 3 547 (4 155) |
| Counting metadata health for somebody with restrictions (a job) | 5 209 (8 617) |
| Artists that may be one | 254 (454) |
| Albums that may be one | 494 (700) |
| Question: tracks by genre | 432 (443) |
| Question: tracks by artist | 488 (521) |
| Question: your plays by genre | 541 (602) |
| Question: files by codec | 83 (106) |
| Question: tracks added by month, since the beginning | 783 (843) |
| List: no cover | 208 (235) |
| List: the same track number twice | 550 (635) |
| List: one ISRC or MusicBrainz ID on several tracks | 1 263 (1 400) |
| List: never played | 160 (247) |
| List: artists to discover | 934 (997) |
| List: albums you know in part | 1 397 (1 494) |

The other 38 lists took 22 to 936 ms. Measured on 2026-12-18 on the machine above while other builds and tests used it, so the times are higher than on a quiet machine and vary: an earlier run of the same data took 2.0 s for "what you use" and 13.3 s for the job.

**What's slow.** People with library restrictions get nothing that was stored, because it is about the whole library. What they may see is counted while they wait up to 20,000 tracks; for more a job counts it once and the page says that it's being counted. What it found is shown to everybody with the same restrictions for up to a week, and counted again when somebody opens the page after the whole library was counted anew.

Reproduce (from `server/`, with an empty database you can throw away):

```bash
SONARA_DATABASE_URL=postgresql+psycopg://USER:PASS@HOST:PORT/sonara_bench uv run python -m benchmarks.seed --tracks 300000
SONARA_DATABASE_URL=… uv run python -m benchmarks.insights_library --fake-redis --counted --repeat 5
```

## Insights: taste, discovery and recommendations (Phase 43)

What the pages about taste, discovery and recommendations take for somebody with a very long history. They are worked out while the person waits, from Time Machine's monthly counts, and then kept for ten minutes. Measured with `server/benchmarks/insights_taste.py`.

- **Data:** the library and the heavy listener of the Time Machine benchmark above (5,000 tracks, 1,000,000 plays over 12 years, Europe/Berlin), with genres, years, version types and analyses for the tracks, and 28,800 remembered recommendations of six months (600 recordings a month from each of eight algorithms, half of them shown), with a fifth of the plays of that time started from one of those lists.
- **What's timed:** building a page in one process, without HTTP, without Redis and without any cache: one warm-up run, then the median and, in brackets, the slowest of 3.

| Measured | Time |
|---|---:|
| Taste profile, a year | 2 142 ms (2 313) |
| Taste profile, a lifetime | 2 053 ms (2 089) |
| How taste changes, 90 days against the 90 before | 2 522 ms (2 696) |
| How taste changes, a lifetime | 5 934 ms (5 935) |
| Diversity, a year against the one before | 2 623 ms (2 741) |
| Diversity, a lifetime | 5 682 ms (5 860) |
| Sound, a lifetime, with a combination | 3 012 ms (3 395) |
| Versions, a lifetime | 2 922 ms (2 977) |
| Soundtracks of a year | 81 ms (86) |
| Discovery, a year against the one before | 2 782 ms (3 140) |
| Discovery, a lifetime | 4 342 ms (4 512) |
| Recommendations, 90 days against the 90 before | 2 201 ms (2 444) |
| What was never chosen from (when mixes are made) | 612 ms (682) |

Pages that draw a graph over a lifetime read each of its steps, so they take longest. A page has the time one question may take (`insights.query_timeout_s`, 10 seconds); when that isn't enough it says so and asks for a shorter period (422 `query_too_heavy`). Most people have a small part of these plays. Measured on 2026-12-18 on the machine above, with other builds running beside it.

Reproduce (from `server/`, with an empty database you can throw away):

```bash
SONARA_DATABASE_URL=postgresql+psycopg://USER:PASS@HOST:PORT/sonara_bench uv run python -m benchmarks.insights_taste --events 1000000
```
