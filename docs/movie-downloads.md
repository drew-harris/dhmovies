# Movies in Library and administrator transfers

Someone downloads *Interstellar* and sees the same
poster, title and year they picked in Search, from the first progress update
through Jellyfin availability. If they download another edition, they can tell
the copies apart and manage each one independently.

## What people see

**Library** shows personal copies, grouped by progress, issues and Jellyfin
availability. `/downloads` opens `/library?filter=downloading`. Downloading
includes movies that have finished transferring and are being added to
Jellyfin. The progress bar shows **Downloading To Jellyfin** and the percentage.
A badge shows a spinner during import, a red crossed-out TV on failure and a green check
once Jellyfin confirms the item. **Source** shows the
transfer details and any error. Temporary streams are collapsed under All.

**Watch on TV** shows the public Jellyfin address and the current username.
The welcome card appears on Search until the user dismisses it or chooses
TV setup. Dismissal is recorded per account, across browsers.

**Account → Transfers** (`/transfers`) is for administrators. One transfer
can serve multiple users and contain several movies.

Keep the current palette, typography and page width. Reuse the Search poster
ratio and reserve its space even when artwork fails. Show only known facts.
Let long titles wrap and move actions below the text on narrow screens.
Keep errors, retry actions, speed, peers and ETA visible when applicable.
Keep temporary streams separate with an Add to Library action.

- **Poster and title** open the movie page. **Watch** always plays the selected
  copy via `/watch/{job}?file={index}`. It must never start a new source search.
- **Source** expands inline in one click or keypress. Show the full, selectable
  torrent name, original video filename, file index, size and job ID. Offer
  **Browse other sources** through the existing title page when linked.
  Keep source details accessible on touch, keyboard and TV remotes.
- **Add to Library** beside a film's listed release lets the user pick
  an exact edition. The main Add to Library button uses automatic selection.
  The confirmation dialog stays over the current page and closes once the
  server accepts the request. Cancel or Escape returns to the same page.
  Show the movie and chosen release in the dialog. If that
  release fails, let the user choose again without silently switching copies.
- **Multiple copies** stay separate. Show quality and size up front. If those
  match too, show a short job ID and file index. Use the same distinctions in
  replacement choices and confirmations, including the exact filenames of the
  copy being kept and the one being removed. Count copies as downloads.

## Implementation

### 1. Preserve the title the user chose

- [x] Keep `(user_id, job, video)` as the request key. The IMDb ID describes
      the movie. The job and file index identify the bytes. Two users can share
      one job and one torrent can contain several different movies.
- [x] Carry the resolved film card from [title selection](../pkg/daemon/titles/attempt.blood)
      through [download admission](../pkg/daemon/owner.blood) and successful
      [stream claims](../pkg/daemon/web_titles.blood). Use the winning source
      and actual video index for automatic and explicitly selected releases.
      A raw torrent request has no explicit movie choice. Avoid inheriting the
      first title attached to a shared job for an unrelated file.
- [x] In [request storage](../pkg/daemon/ownership.blood), preserve the existing
      `media_requests.title` IMDb ID and `name` source path. Fill missing metadata
      on repeat requests, including stream promotion. Today's `INSERT OR IGNORE`
      can leave the title blank. Preserve an existing match, creation time,
      import state, ownership and file selection.
- [x] Save a small optional card snapshot with the request so the title and year
      survive catalog cache eviction. Append a [fork migration](deployment.md#upstream-updates)
      and refresh the embedded database. Keep poster bytes in the existing cache.
      Leave torrent paths, published hardlinks and Jellyfin item IDs untouched.

### 2. Give both pages the same movie information

- [x] Extend [GET /api/requests](../pkg/daemon/web.blood) with an optional
      `card` using [core.TitleCard](../pkg/core/catalog.blood), a sanitized
      release name and quality hints from `core.Quality.parse`. Keep existing
      fields compatible. Return only the viewer's requests and authorized
      file information. Never expose server paths or other users' requests.
- [x] For existing requests with an IMDb ID, reuse `Catalog.kept` once per
      distinct ID and save recovered cards. For cache misses, refresh in a
      bounded background task when online. Never block progress or controls
      on a catalog lookup. Load posters lazily from
      `/api/title/art?id={id}&kind=poster` with the Search placeholder on failure.
- [x] For an unknown or ambiguous title, show a readable filename and quality
      tags using the [existing formatter](../pkg/web/release.blood) as the
      reference. Keep the original in Source. Never silently match by filename.
      Leave series and non-movie jobs usable without inventing movie metadata.

### 3. Update each page without changing control scope

- [x] Pass the video and selected source from the [film page](../pkg/web/pages/title.blood)
      through the Library confirmation to the existing `/api/title/play`
      endpoint as `video`, `source` and `intent`. Keep raw torrent search on
      `/api/play` and preserve server-side source validation.
- [x] In [Library](../pkg/web/pages/library.blood), render one row per request. Keep
      Watch, Open in Jellyfin, Add to Library, Retry, Replace, Cancel and Remove
      available in their current states. Update rows by job and file instead
      of replacing the list every four seconds. Preserve focus, expanded
      details and replacement selections as progress changes.
- [x] In [Transfers](../pkg/web/pages/downloads.blood), keep
      [events](../pkg/web/jobs.blood) authoritative for live job state. Fetch
      requests in one batch on entry and reconnect, then refresh while visible
      to catch file changes within an existing job. Redraw changed rows on
      metadata arrival even if the job is idle. Ignore stale responses.
- [x] Keep one meter and one set of job controls per torrent. For multiple
      requested videos, show each movie with its own Watch and eligible
      **Save to device** targeting that file, bypassing the current
      largest-video heuristic. Preserve original filenames on save. Keep the
      existing job view for admin transfers without a personal request.
- [x] Make removal scope explicit. Library affects one request. Removing a
      transfer affects the whole job.
      Keep physical pause, resume, retry and file deletion admin-only. Retain
      existing confirmations and Trash behavior.

### 4. Correct an unmatched or incorrect release

Open **Source** and choose **Match movie** or **Change match**. Enter the
movie name, choose Search and select the intended poster and year. **Clear
match** restores the original label. The selection only affects your view in
Drewh Movies. The [match handler](../pkg/daemon/movie_cards.blood) stores it
separately from the import title. It cannot rename files or change anyone
else's library.

To replace a copy, download the other release and wait for it to become
available in Jellyfin. Open **Source** on the copy you want to remove, choose
the replacement, and check both filenames before confirming **Replace**.

## Regression checklist

- Automatic selection, a pinned source, Add and watch now, and a promoted
      stream show the same movie in Library after restart. Test upgrades
      with and without stored IDs, offline catalog, missing art and raw torrents.
- Download two editions of one film and two films in one torrent. Watch,
      save, replace and remove the intended copy. Confirm a second user's
      access and metadata are unchanged. Verify regular and admin controls.
- Run [browser scenarios](../scripts/test_phases.py) at 320 and 1280 px.
      Check focus and open details through progress updates, long names,
      failed imports and reconnection. Verify no per-row title lookups on ticks.
- Rebuild [committed styles](../pkg/web/app.css) and run `make dev`,
      `make smoke`, `make test`, `make auth-test`, `make isolation-test`,
      `make jellyfin-test` and `make phase-test PHASE=10` for the schema change.
