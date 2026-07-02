# Project 5: Mixtape Bug Hunt — Submission

## AI Usage
I used an AI assistant (Claude) throughout this project, mainly for codebase navigation and to
speed up verification, while I drove the diagnosis and made the fix decisions. Specific uses:

- **Tracing call chains during orientation.** I asked it to help follow the route→service path for
  rating a song (`routes/songs.py: rate()` → `notification_service.rate_song()`). Reading those two
  functions side by side is what exposed Issue #4 — `rate_song` never mirrored the
  `create_notification` block that `add_to_playlist` has.
- **Explaining unfamiliar behavior.** For Issue #3 I asked it why a fan-out join wasn't producing
  duplicates. It pointed at SQLAlchemy's legacy `Query` entity de-duplication, which I then verified
  myself by running the raw `select` (3 rows) against `session.query(Song)` (1 entity) rather than
  taking the explanation on faith.
- **Writing fixes and tests once I'd found the root cause**, and running the pytest suites / REPL
  checks to confirm each fix and its side effects.

Where I verified or corrected it:
- It initially said the app had "5 models" (echoing a number from the grading example). I counted
  the `db.Model` classes and there are actually **7** plus 3 association tables — a good reminder not
  to trust a handed-down number.
- After fixing Issue #4, the first verification appeared to *fail* — the notification still didn't
  show. It turned out a **stale Flask server** from an earlier run was still serving the old code on
  port 5000; the fix was correct but not loaded. I only trusted the fix after killing the old process
  and re-running against a fresh server.
- For Issue #3, rather than accept "there's a duplicate bug, add `.distinct()`," I confirmed it does
  **not** reproduce as reported and chose to fix the actual latent defect (the useless join) instead.
- For Issue #2, the bug didn't reproduce until I realized the feed is time-relative and the seed data
  had gone stale — I re-seeded to get fresh timestamps before trusting the reproduction.

---

## Codebase Map

### Main files & roles
- **`app.py`** — Flask app factory (`create_app`). Sets up the DB and registers each blueprint
  under a URL prefix: `/songs`, `/playlists`, `/users`, `/feed`.
- **`models.py`** — 7 SQLAlchemy models (User, Tag, Song, ListeningEvent, Rating, Playlist,
  Notification) plus 3 association tables: `friendships` (User↔User, symmetric),
  `song_tags` (Song↔Tag), and `playlist_entries` (Playlist↔Song, with a `position` column
  so playlist songs have an explicit order, plus `added_by` / `added_at`).
- **`routes/`** — thin HTTP layer. Each file parses the request, calls a service, and formats
  the JSON response. Does no business logic itself.
- **`services/`** — the business logic, and where all 5 bugs live. One service per feature:
  `streak_service`, `feed_service`, `search_service`, `notification_service`, `playlist_service`.
- **`seed_data.py`** — seeds users (nova, darius, simone, kenji, aaliya), songs, tags, playlists.
- **`tests/`** — existing tests for streaks, search, playlists.

### Data flow: rating a song
`POST /songs/<song_id>/rate` → `routes/songs.py: rate()` parses `user_id` + `score` →
calls `notification_service.rate_song(user_id, song_id, score)`. That function validates the
score (1–5), looks up the song and rater, then **creates or updates a `Rating` row** (one rating
per user per song, enforced by a UniqueConstraint) and commits.

Notably, `rate_song` does **not** create any Notification — even though the sibling function
`add_to_playlist` in the same file *does* notify the song's original sharer. The two functions
otherwise follow the same shape (validate input, look up the song, persist a change), so this
is the one point where their behavior diverges.

### Patterns I noticed
- **Thin routes, fat services** — routes only parse input and format output; all logic is in `services/`.
- Every model has a `to_dict()` for JSON serialization, and UUID string primary keys.
- Many-to-many relationships (friends, tags, playlist entries) all go through association tables.

---

## Root Cause Analysis Entries
<!-- One entry per bug fixed (3 required, up to 5). Each MUST have all 5 fields. -->

### Issue #4: Notified when a friend adds my song to a playlist, but not when they rate it
- **How I reproduced it:** With the app running, I had darius (`497cb636…`) rate nova's song
  "Midnight Drive" (`1ca176d0…`) via `POST /songs/<id>/rate`, then fetched nova's notifications
  via `GET /users/<nova_id>/notifications` before and after. The rating saved (201), but nova's
  notification list was identical before and after — she got nothing. For contrast, nova already
  had a `song_added_to_playlist` notification from the seed data, confirming the playlist path
  *does* notify but the rating path does not.
- **How I found the root cause (navigation path):** Started at `routes/songs.py` → the `rate()`
  route calls `notification_service.rate_song()`. Read `rate_song` and saw it only creates/updates
  a `Rating` row and commits — no notification call anywhere. I then compared it line-by-line to
  the sibling function `add_to_playlist` in the same file, which ends with a `create_notification`
  call to `song.shared_by`. The moment I lined the two functions up, the missing block was obvious:
  same file, same expected pattern, one path just never implemented it.
- **The root cause:** `rate_song` was missing the notification step entirely. `add_to_playlist`
  notifies the song's original sharer (`song.shared_by`) whenever someone else interacts with
  their song, guarded by `if song.shared_by != added_by_user_id`. `rate_song` persisted the rating
  but never mirrored that block, so the owner was never told their song had been rated. It's an
  architectural omission (a whole missing step), not a typo — the rating feature works; the
  notification side-effect was simply never wired up.
- **My fix & side-effect check:** Added a `create_notification(user_id=song.shared_by,
  notification_type="song_rated", body=...)` call at the end of `rate_song`, guarded by
  `if song.shared_by != user_id` so users aren't notified for rating their own songs — matching
  the pattern in `add_to_playlist`. Verified: darius rating nova's song now creates a `song_rated`
  notification for nova (count 1→2). Side-effect check: I deliberately tested the guard by having
  nova rate her *own* song — her notification count stayed at 2, confirming no self-notification.
  I also confirmed the rating itself still saves correctly (still returns a 201 Rating), so the
  added notification didn't disrupt the existing create/update-rating logic.

### Issue #1: My listening streak keeps resetting
- **How I reproduced it:** Ran `pytest tests/test_streaks.py -v`. The test
  `test_streak_increments_on_sunday` failed — it listens on Saturday then Sunday and expects the
  streak to go to 2, but it was resetting to 1. The failing test's name told me exactly the
  trigger condition: the reset only happens when the second listen lands on a **Sunday**.
- **How I found the root cause (navigation path):** Opened `streak_service.py` and read
  `update_listening_streak`. The streak decision is a small `if/elif/else` on `days_since_last`.
  The consecutive-day branch (line 73) had an extra clause bolted on:
  `elif days_since_last == 1 and today.weekday() != 6:`. I confirmed what `datetime.weekday()`
  returns for Sunday (6, since Mon=0 … Sun=6). That was the moment it clicked — the branch is
  explicitly excluding Sundays from the "increment" path for no reason.
- **The root cause:** `datetime.weekday()` returns 6 for Sunday. The condition
  `days_since_last == 1 and today.weekday() != 6` means "increment only if the current day is not
  Sunday." So when a user listened yesterday and listens again on a Sunday — a valid consecutive
  day — the condition is False, execution falls through to the `else`, and the streak resets to 1.
  Every Sunday, every active streak was silently wiped. The weekday has no bearing on whether two
  days are consecutive, so the extra clause was simply incorrect logic.
- **My fix & side-effect check:** Removed the `and today.weekday() != 6` clause so line 73 reads
  `elif days_since_last == 1:` — a consecutive calendar day increments the streak regardless of
  weekday. Side-effect check: ran the full `test_streaks.py` suite (5 tests) — all pass, including
  `test_streak_resets_after_skipped_day` and `test_streak_does_not_double_count_same_day`. Those
  two matter because they exercise the *other* two branches (`days_since_last > 1` → reset, and
  `== 0` → early return), confirming my change only affected the consecutive-day case and didn't
  weaken the skip-reset or same-day-dedup behavior.

### Issue #5: The last song in a playlist never shows up
- **How I reproduced it:** Ran `pytest tests/test_playlists.py -v`. `test_playlist_returns_all_songs`
  failed (returned 4 songs for a 5-song playlist) and `test_playlist_returns_songs_in_order` failed
  (the returned titles were missing "Track 5"). Both point at the same symptom: whatever song is
  last by position gets dropped.
- **How I found the root cause (navigation path):** Opened `playlist_service.py` →
  `get_playlist_songs`. The docstring promises it "returns all songs in the playlist" and the query
  correctly fetches every entry `order_by(asc(position))`. So the query wasn't the problem — I read
  down to the `return` on line 66 and saw the list was sliced: `songs[:-1]`. That slice is what
  breaks the docstring's promise.
- **The root cause:** Line 66 returned `[song.to_dict() for song in songs[:-1]]`. The `[:-1]` slice
  means "all elements except the last," so the final song (highest `position`) was always chopped
  off before the response was built. The database query and ordering were both correct — the data
  was silently truncated at the very last step. Notably the bug is invisible for empty playlists
  (`[][:-1]` is still `[]`); it only manifests once a playlist has one or more songs.
- **My fix & side-effect check:** Removed the slice so line 66 reads
  `[song.to_dict() for song in songs]` — the minimal change, since the list comprehension already
  builds a fresh list and no copy/slice is needed. Side-effect check: ran the full
  `test_playlists.py` suite (3 tests) — all pass, including `test_empty_playlist_returns_empty_list`.
  That empty-playlist case is the one that could plausibly have regressed, and it still correctly
  returns `[]`.

### Issue #3: The same song keeps showing up twice in search
- **How I reproduced it:** This one did NOT reproduce as reported, and confirming that was the
  whole investigation. I ran `pytest tests/test_search.py -v` — all 5 tests passed, including
  `test_search_no_duplicates_multi_tag_song` (whose comment claims "bug causes it to be 3"). I then
  went straight to the real seeded DB, found the most-tagged song ("After Hours", 3 tags), and
  searched for it via `search_songs()` — it came back exactly once. So the user-visible duplicate
  never surfaces with the current code. Rather than fix a symptom I couldn't observe, I dug into
  *why* it doesn't reproduce.
- **How I found the root cause (navigation path):** `routes/songs.py: search()` → `search_songs()`
  in `search_service.py`. I noticed the query does `.outerjoin(song_tags, Song.id == song_tags.c.song_id)`
  but never references `song_tags` in the `filter` or the return — a join that pulls in nothing.
  I suspected a fan-out, so I compared the raw SQL against the ORM result directly:
  `db.select(Song.id).outerjoin(song_tags…).where(Song.id==sid)` returned **3 rows** for the 3-tag
  song, while `db.session.query(Song).outerjoin(…).all()` returned **1 entity**. That gap was the
  "aha": the fan-out is real, but SQLAlchemy 2.0's *legacy* `Query` interface auto-deduplicates full
  ORM entities by primary key, collapsing the 3 rows back to 1 before they reach the caller.
- **The root cause:** `search_songs` outer-joins the `song_tags` association table for no reason —
  the filter matches only on `Song.title`/`Song.artist`, and tags are loaded separately by
  `to_dict()` via the `Song.tags` relationship. For a song with N tags, that join emits N duplicate
  rows (conditional on tag count — 0/1-tag songs never fan out, which is why only multi-tag songs
  were ever at risk). The reported duplicate is currently masked *only* by legacy `Query`'s
  entity de-duplication; it is a latent bug — it would surface as real duplicates under the modern
  `select(Song).scalars().all()` API (which does not auto-uniquify) — and it also makes the query
  needlessly fetch N× the rows.
- **My fix & side-effect check:** Removed the `.outerjoin(song_tags, …)` line entirely (and the
  now-dead `song_tags`/`Tag` imports it left behind), so the query selects songs by title/artist
  with no fan-out at all. Side-effect check: the risk was losing tag data, so I confirmed
  "After Hours" still returns with all three tags (`['r&b', 'soul', 'jazz']`) — tags come from the
  `to_dict()` relationship, not the join — and re-ran the full `test_search.py` suite (all 5 pass).
  Removing the join fixes the latent bug at its source rather than masking it with `.distinct()`.

### Issue #2: "Friends Listening Now" shows people from yesterday
- **How I reproduced it:** Re-seeded the DB so timestamps were fresh (the feed is time-relative, so
  stale seed data doesn't reproduce it), then called `get_friends_listening_now()` for each user and
  printed how many minutes ago each "listening now" entry actually happened. darius's feed showed
  nova as "listening now" when nova's most recent listen was **120 minutes (2 hours) ago** — clearly
  not "now." (The seed intentionally plants events 10–20 min ago that *should* show and events
  2–58 hours ago that *shouldn't*.)
- **How I found the root cause (navigation path):** `routes/feed.py: listening_now()` →
  `get_friends_listening_now()` in `feed_service.py`. The query filters
  `ListeningEvent.listened_at >= cutoff`, where `cutoff = now - RECENT_THRESHOLD`. I traced
  `RECENT_THRESHOLD` to the module constant on line 13 — `timedelta(hours=24)`. The seed comment on
  line 111 ("Recent events within the past 30 minutes — should appear in 'listening now'") told me
  the intended window was 30 minutes, so the 24-hour constant was the mismatch.
- **The root cause:** `RECENT_THRESHOLD = timedelta(hours=24)`. The "Friends Listening Now" feature
  is meant to show who is listening *right now* (a ~30-minute window per the design), but the cutoff
  was a full day, so any friend who listened in the last 24 hours — including hours-old, "yesterday"
  activity — qualified as "listening now." The per-friend dedup then surfaced that stale event as
  their current song. The window size, not the query logic, was the defect.
- **My fix & side-effect check:** Changed `RECENT_THRESHOLD` to `timedelta(minutes=30)`. Verified
  both sides of the boundary: darius's feed dropped nova's 2-hour-old entry (now shows only the
  15-min-fresh simone), while nova's feed still shows all three friends whose events are 10/15/20 min
  old — including the 20-minute one, confirming the keep-side of the 30-min boundary works. Side-effect
  check: `get_activity_feed` is documented as *not* recency-filtered and doesn't reference
  `RECENT_THRESHOLD`; I confirmed it still returns all 5 of darius's events, so narrowing the
  "listening now" window didn't affect the separate activity feed.

---

## Regression Test (stretch)
`tests/test_notifications.py::test_rating_a_song_notifies_the_sharer` is a regression test for
Issue #4. It creates a sharer, a song shared by that user, and a second user; has the second user
rate the song via `rate_song()`; and asserts the sharer received exactly one `song_rated`
notification. Against the buggy version of `rate_song` — which persisted the `Rating` but never
called `create_notification` — no notification exists, so the assertion `len(notifs) == 1` fails
with `0 == 1`. I verified this directly: the test passes on the fixed code, fails when I temporarily
removed the notification block, and passes again once restored. A companion test,
`test_rating_your_own_song_does_not_notify`, locks in the self-notification guard.

---

## Git Log Screenshot
![alt text](gitlog_screenshot.png)
