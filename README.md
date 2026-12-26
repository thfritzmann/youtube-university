# <img src="packaging/assets/logo-64.png" width="44" alt="YouTube University logo"> YouTube University

**Turn textbooks into living YouTube playlists.**

Pick a textbook — by searching for a topic or typing an ISBN — or just type the topics you want yourself, name a playlist, and YouTube University searches YouTube through a headless Chrome browser, selects the best videos covering the book's topics (or your topics), and creates the playlist on your Google account. It then keeps watching: playlists refresh automatically and grow as new videos are published.

| Find Textbooks | My Playlists |
| --- | --- |
| ![Find Textbooks tab](docs/screenshots/find-textbooks.png) | ![My Playlists tab](docs/screenshots/my-playlists.png) |

**Library** — every textbook you import, alphabetized with cover images:

![Library tab](docs/screenshots/library.png)

---

## Install on Windows (installer)

1. Download the latest setup program: **[YouTubeUniversity-Setup.exe](https://github.com/thfritzmann/youtube-university/releases/latest)** (from the *Assets* list of the latest release).
2. Run it. It installs **per user** (no administrator rights needed) to `%LOCALAPPDATA%\Programs\YouTubeUniversity`, adds Start Menu and Desktop shortcuts, and registers an entry in *Settings → Apps*.
3. Windows SmartScreen may warn that the publisher is unknown because the installer is not code-signed — choose **More info → Run anyway**.

The installer bundles Python, tkinter, Chrome automation and all dependencies, so **nothing else needs to be installed** (Chrome/Edge must still be present on the machine for YouTube scraping). Your settings, playlists and Google sign-in token live in `%LOCALAPPDATA%\YouTubeUniversity\data`. Uninstalling removes the program; your data is kept unless you choose to delete it.

---

## What it does

1. **Find textbooks (optional)** — search by keyword ("organic chemistry", "operating system concepts") or add a book directly by ISBN-10 / ISBN-13. Metadata comes from the Open Library API, the Google Books API (optional key) and, as a fallback/enrichment path, headless-Chrome page parsing of Open Library and Google Books. No textbook handy? Skip this step and supply your own topics instead — a playlist can be built from topics alone. Every textbook you add or import is saved to your **Library**, an alphabetized cover gallery for quick access when creating playlists later.
2. **Build a coverage plan** — for a textbook, its subjects, main title and a curated textbook-concept lexicon are turned into an ordered list of topics with ready-made YouTube search queries (e.g. *Operating Systems* → `Operating Systems lecture`, `Operating Systems explained`). Library noise (Dewey numbers, call numbers, foreign-language headings, "Textbooks") is filtered out. Prefer your own syllabus — or have no textbook at all? Type a **list of topics** (in the *Topics (optional)* box or with `--topics`) and they are used instead of the derived ones.
3. **Search YouTube in headless Chrome** — for every topic query a headless Chrome session loads YouTube's public search page ("Video" filter), reads the embedded `ytInitialData` JSON and extracts title, channel, duration, views, age and snippet for up to 20 videos.
4. **Curate** — each candidate is scored for topic relevance, educational wording and popularity/freshness; clickbait wording, Shorts, livestreams and too-short videos are rejected. Videos are then chosen **round-robin across topics** (every topic gets its best video first) with a per-channel cap so one channel cannot dominate.
5. **Create the playlist on YouTube** — Google sign-in uses the official OAuth 2.0 flow in your default browser. The playlist is created with an auto-written description (books, topics, ISBNs) and the selected videos are inserted via the YouTube Data API v3. You can also create a playlist **locally** and export it later.
6. **Keep it alive** — each playlist remembers its topics (including any you supplied yourself), queries and every video ever added. A background updater re-runs the searches every N hours, appends genuinely new videos that pass the quality bar, and reschedules itself. "Check for new videos" previews without changing anything; "Prune unavailable" removes videos YouTube no longer serves.

---

## Requirements (running from source)

- **Python 3.10+** (developed and tested on 3.11, Windows; tkinter ships with the official Python installer)
- **Google Chrome, Chromium or Microsoft Edge** installed. Selenium 4.15+ ships *Selenium Manager*, which fetches a matching ChromeDriver automatically. Chrome is auto-detected; override with the `YTU_CHROME_BINARY` environment variable if needed.
- Internet access to Open Library, YouTube and Google.
- *(Only for publishing to YouTube)* a free Google Cloud OAuth client — see [docs/GOOGLE_SETUP.md](docs/GOOGLE_SETUP.md). Without it the app still works: searches, topic plans and local playlists all function.

## Quick start (from source)

```bash
cd "youtube university"
python -m pip install -r requirements.txt
python app.py            # or double-click start_app.bat
```

On first launch the app creates `data/` and `data/settings.json`. The headless Chrome session starts on demand.

Run the test suite (199 offline tests, no network/Chrome needed):

```bash
python -m unittest discover -s tests -t .
```

---

## Using the desktop app

### Find Textbooks tab

1. **Search** — type a subject and press *Search* (or Enter). Results show title, author, year and ISBN; select one to read its subjects and description below the list.
2. **Add textbooks** — double-click a result or press **＋ Add selected textbook**. **＋ Add all** adds every textbook in the current results in one click (books already selected are skipped). Use **Add by ISBN…** to add a specific edition by ISBN-10/13.
   **＋ Import ISBNs…** takes a whole list at once: paste ISBN-10s/ISBN-13s (one per line, or separated by commas, tabs or spaces — rows copied from a spreadsheet or CSV work too) or use **Load from file…** to pick a `.txt` / `.csv`. A live counter shows how many valid ISBNs were detected; **Import** looks each one up in the background (the status bar shows progress and **Cancel** stops early, keeping the books found so far) and adds every textbook found to *Selected textbooks*. Invalid numbers and ISBNs with no metadata are listed in the summary at the end, and ISBNs that are already selected are skipped without another lookup.
   Every textbook you add or import is also saved to the **Library** tab (cover gallery, alphabetized) for quick reuse.
3. **Name the playlist** — a name is suggested from your first textbook (or, when no textbook is selected, from your first topic); edit it freely.
4. **Options** — videos per topic, maximum videos, minimum length (minutes) and privacy (`private` / `unlisted` / `public`).
5. **Topics (optional)** — leave the *Topics (optional)* box empty to derive the topics from the textbooks, or type your own list: one topic per line (commas and semicolons also work, and list markers such as `1.`, `-` or `•` are ignored). A live counter next to the label shows how many topics were recognised (up to 30 are used). Your topics **replace** the textbook-derived ones: every topic gets the usual searches (`Topic lecture`, `Topic explained`, …), the playlist description lists them, and the living-playlist updater keeps searching them in future updates. The topics in *My Playlists* are tagged *(your topic)*. **A textbook is not required:** leave *Selected textbooks* empty, enter your topics and press *Create playlist* — the playlist is built from those topics alone (its description notes it was made from a custom list of topics).
6. **Create playlist** — keep *Publish to my YouTube account* checked to create it on YouTube (ask you to create it locally if you are not signed in), then press **▶ Create playlist**. The status bar shows progress and the Activity log records every search and selection. After a playlist is created the form is cleared, including the topics box.

### Library tab

Every textbook you have ever added or imported — search results, **Add by ISBN…**, **Import ISBNs…** and the textbooks used for a playlist — is kept in `library.json` and shown here as an **alphabetized gallery of covers** (titles sort ignoring a leading "The"/"A"/"An", ties broken by author). Covers are downloaded once in the background from the URLs stored with each book (Open Library / Google Books, with an Open Library ISBN fallback), shrunk to thumbnails and cached as PNGs in the `covers/` folder of your data directory, so the gallery loads instantly and works offline afterwards. A book with no cover shows a "No cover" placeholder (and is not re-queried for a week).

- **Filter** — type in the box to narrow the gallery by title, author, publisher, year or ISBN (every word must match).
- **Select** — click a cover to toggle it (selected cards get a red outline); **Select all** selects every book currently shown, **Clear selection** deselects.
- **＋ Add selected to playlist** — adds the selected textbooks to *Selected textbooks* on the Find Textbooks tab and switches there, ready to name and create the playlist. **Double-clicking** a cover adds that single textbook straight away.
- **Remove from library** — deletes the selected textbooks from the library (with confirmation; existing playlists are not changed).
- **Refresh** re-reads the library from disk; the gallery also refreshes whenever the tab is opened and whenever an import finishes.

The gallery reflows to as many columns as fit the window width, and scrolls with the mouse wheel.

### My Playlists tab

Each row shows the playlist name, video/topic counts, whether it lives on YouTube or only locally, auto-update state and when it last changed. The right panel lists the books, the topics with their search queries, every video (topic, channel, length, views, score) and the playlist description.

| Button | What it does |
| --- | --- |
| **Open on YouTube** | Opens the playlist in your browser (or explains that it is local-only). |
| **Update now** | Searches for new videos now and appends the best ones (to YouTube if the playlist is published). |
| **Check for new videos** | Preview: shows which videos *would* be added, without changing anything. |
| **Prune unavailable** | Checks every video (via YouTube's oEmbed endpoint), marks dead videos and removes them from the playlist. |
| **Export to YouTube** | Publishes a local-only playlist to the signed-in account. |
| **Auto-update: on/off** | Toggles background refreshing for the selected playlist. |
| **Delete playlist** | Deletes the local record; for YouTube playlists you choose whether to delete from YouTube too. |
| **Refresh** | Re-reads playlists from disk (F5). |

### Living playlists (automatic updates)

While a playlist has auto-update *on*, the background scheduler re-checks it every `update_interval_hours` (default 24h) and adds up to `max_new_per_update` (default 4) new videos. A playlist is never updated while another operation is using Chrome, and each playlist's timer is independent — a failure reschedules instead of retrying in a loop. The My Playlists header shows when the next check is due ("Auto-update ON · next check in 3h 12m"). Settings let you turn background updates off, disable updates on launch, or change the cadence.

For unattended updates without the GUI, point Windows Task Scheduler at `update_playlists.bat` (it runs `update-all --due`, which only touches playlists whose timer has expired):

```bat
schtasks /create /tn "YouTube University update" /tr "\"C:\path\to\youtube university\update_playlists.bat\"" /sc hourly
```

### Settings (⚙)

Stored in `data/settings.json` and editable in the Settings dialog:

| Key | Default | Meaning |
| --- | --- | --- |
| `max_topics` | 5 | Topics derived per playlist. |
| `queries_per_topic` | 2 | YouTube searches per topic (templates: lecture, explained, full course, tutorial, crash course). |
| `videos_per_topic` | 10 | Videos to keep per topic when creating a playlist (max 10). |
| `max_videos` | 100 | Hard cap on playlist size. |
| `min_duration_seconds` | 180 | Reject shorter videos (3 minutes; 0 disables). |
| `max_duration_seconds` | 0 | Upper length limit (0 = none). |
| `max_per_channel` | 2 | Max videos from one channel per playlist. |
| `results_per_query` | 20 | Results parsed per YouTube search (max 20). |
| `min_score` | 1.0 | Acceptance score threshold for curation. |
| `privacy` | unlisted | Default privacy for new playlists (`unlisted` = anyone with the link can view). |
| `max_new_per_update` | 4 | Videos a refresh may add. |
| `update_interval_hours` | 24 | Refresh cadence for living playlists. |
| `auto_update_enabled` | true | Background updating on/off. |
| `auto_update_on_launch` | true | Run due updates right after launch. |
| `headless` | true | Run Chrome headless. |
| `search_results_limit` | 20 | Textbook results shown per search. |
| `google_books_api_key` | "" | Optional; raises Google Books quota. Open Library works without it. |
| `client_secret_path` | "" | Optional explicit path to your OAuth client JSON. |
| `scrape_timeout_seconds` | 40 | Page load timeout for Chrome. |
| `github_repo` | `thfritzmann/youtube-university` | GitHub repository (`owner/name`) whose Releases are checked for app updates. Point it at your own fork to self-host updates. |
| `check_updates_on_launch` | true | Automatically check GitHub for a newer app version shortly after launch. |
| `telegram_notifications` | true | Send a Telegram message whenever videos are added to a playlist (needs the two settings below). |
| `telegram_bot_token` | "" | Telegram bot token from @BotFather. A secret — keep it in local settings only. |
| `telegram_chat_id` | "" | Telegram chat ID that receives the update messages (your numeric user ID, or a group/channel ID). |

### App updates (GitHub Releases)

YouTube University updates itself from its GitHub Releases page. The header button **Check for updates** (and an automatic check a few seconds after launch, controlled by `check_updates_on_launch`) asks GitHub for the latest published release, compares it with the running version and, if a newer one exists, shows the release notes with three choices:

| Choice | What happens |
| --- | --- |
| **Download & install** | The `*Setup*.exe` asset is downloaded to `<data dir>/updates/`, launched, and the app closes so the installer can replace it. Install over the existing copy — your settings and playlists are untouched. |
| **Open release page** | Opens the release in your browser if you prefer to download it yourself. |
| **Later** | Skips this version until the next check. |

From the CLI: `python -m youtube_university.cli update-check` (add `--repo owner/name` to check a different repository). The check is anonymous and read-only — no GitHub account or token is needed. To self-host updates, fork the repo, adjust `github_repo` in Settings (or the `GITHUB_REPO` default in `config.py`) and publish releases there with the same naming scheme.

### Telegram notifications

The app can message you on Telegram whenever videos are added to a playlist — when a playlist is created and every time a living playlist is refreshed with new videos. Each message lists the videos that were just added (title, channel, topic, link) and links to the playlist:

```text
▶ YouTube University — 2 new videos added to “Organic Chemistry — Video Companion”

1. Organic Chemistry - Basic Introduction — The Organic Chemistry Tutor  [Organic Chemistry]
    https://youtu.be/aaaaaaaaaaa
2. Retrosynthesis Explained — Chem Academy  [Organic Synthesis]
    https://youtu.be/bbbbbbbbbbb

Open the playlist: https://www.youtube.com/playlist?list=...
```

**Setup**

1. In Telegram, open [@BotFather](https://t.me/BotFather), send `/newbot` (or `/token` for an existing bot) and copy the **bot token** it gives you.
2. Open the new bot in Telegram and press **Start** — a bot cannot message a person who has not started a chat with it.
3. Find your numeric **chat ID** (e.g. from [@userinfobot](https://t.me/userinfobot)); a group or channel ID works too if the bot is a member.
4. In the app open **⚙ Settings**, paste the token into *Telegram bot token* and the ID into *Telegram chat ID*, and press **Send Telegram test** — a test message should arrive on Telegram. Then **Save**.

The bot token is a secret: it is stored only in your local settings file (`%LOCALAPPDATA%\YouTubeUniversity\data\settings.json`, or `data/settings.json` when running from source), never in the repository, and it is masked in logs and in the CLI's `settings` output. Notifications are best effort — if Telegram is unreachable the app logs a warning and the playlist update still succeeds. Turn them off with the *Send a Telegram message whenever videos are added to a playlist* checkbox (`telegram_notifications`).

From the CLI: `python -m youtube_university.cli telegram-test` sends a test message with the configured bot, and `settings --set telegram_bot_token=... --set telegram_chat_id=...` changes the settings.

---

## Google sign-in (5 minutes, once)

Publishing needs an OAuth "Desktop app" client from Google Cloud:

1. Enable **YouTube Data API v3** in a Google Cloud project.
2. Configure the OAuth consent screen (External) and add your own account as a **test user**.
3. Create an OAuth client ID (type **Desktop app**) and download its JSON.
4. Save it in this folder as `client_secret.json` — or click **Sign in with Google** → **Select client_secret.json…** in the dialog that explains these steps.

Full walkthrough with troubleshooting: **[docs/GOOGLE_SETUP.md](docs/GOOGLE_SETUP.md)**.

The app never sees your Google password: sign-in happens in your normal browser via Google's OAuth flow, and only a refresh token is stored (`data/token.json`, ignored by git). The token can be revoked at any time from your Google Account's third-party access page or with **Sign out**.

---

## Command line

Everything the GUI does is available from the CLI (`python -m youtube_university.cli`, or `ytu` if you alias it). Use `--data-dir DIR` before the subcommand to point at a different data folder, and `-v` for debug logging.

```text
search QUERY [--limit N] [--json]      Search textbooks by topic or ISBN
isbn ISBN                              Look up an ISBN and preview its topic plan
topics ISBN... | --book-file FILE ...   Show topics and YouTube queries for books
    [--search QUERY] [--topics "A, B" | --topic TOPIC ...]
create NAME --book ISBN_OR_QUERY ...   Create a playlist (repeat --book for several books; optional with --topics)
    [--book-file FILE ...]               ...or load ISBNs from text/CSV files (one per line or comma separated)
    [--topics "A, B" | --topic TOPIC ...]  ...and/or supply your own topics (replaces the book-derived ones; works without any book)
    [--videos-per-topic N] [--max-videos N] [--min-minutes N] [--max-per-channel N]
    [--max-topics N] [--queries-per-topic N] [--privacy private|unlisted|public]
    [--update-hours N] [--max-new N] [--description TEXT] [--local]
list [--json]                          List saved playlists
show PLAYLIST [--json]                 Show books, topics, queries and videos (id or partial name)
update PLAYLIST [--max-new N]          Find and add new videos to a playlist
update-all [--due]                     Update every playlist (or only those whose timer is due)
prune PLAYLIST                         Remove unavailable videos
export PLAYLIST                        Publish a local playlist to YouTube
delete PLAYLIST [--youtube]            Delete a playlist (optionally from YouTube too)
signin | whoami | signout              Manage Google sign-in
settings [--set key=value ...]         Show / change settings
telegram-test [--message TEXT]         Send a test message with the configured Telegram bot
update-check [--repo OWNER/NAME]       Check GitHub Releases for a newer version of the app
selftest [--query TEXT] [--offline]    Live smoke test: books → topics → Chrome scrape → scoring
gui                                    Launch the desktop app
```

Examples:

```bash
# Find textbooks for a subject
python -m youtube_university.cli search "organic chemistry" --limit 5

# Preview what playlist would be built from an ISBN (no Chrome needed)
python -m youtube_university.cli topics 9780470128725

# Build a local playlist (Chrome scrapes YouTube; nothing is written to your account)
python -m youtube_university.cli create "Operating Systems Companion" --book 9780470128725 --local --max-videos 12

# Bulk: build a playlist from a text/CSV file of ISBNs (one per line or comma separated)
python -m youtube_university.cli create "Reading List Companion" --book-file isbns.txt --local

# Your own topics instead of the book-derived ones (comma, semicolon or newline separated; --topic is repeatable)
python -m youtube_university.cli topics --topics "Stereochemistry, Reaction Mechanisms"
python -m youtube_university.cli create "Organic Chemistry — Exam Prep" --book 9780470169827 \
    --topics "Stereochemistry, Reaction Mechanisms, NMR Spectroscopy" --topic "Retrosynthesis" --local

# No textbook: build the playlist from your own topics alone
python -m youtube_university.cli create "Stereochemistry Deep Dive" --topics "Stereochemistry, Reaction Mechanisms" --local

# Publish it to YouTube later (after `signin`)
python -m youtube_university.cli signin
python -m youtube_university.cli export 25ba91feb961

# Build straight onto YouTube
python -m youtube_university.cli create "Organic Chemistry Companion" --book 9780470169827 --privacy unlisted

# Keep it fresh / inspect it
python -m youtube_university.cli update "Organic Chemistry Companion"
python -m youtube_university.cli show "Organic Chemistry Companion"
```

---

## How it works

```text
 topic query / ISBN
        │
        ▼
 ┌──────────────────────┐   Open Library JSON API (primary, no key)
 │   BookFinder         │   Google Books API (optional; HTTPS 429 → 30 min cool-down)
 │  book_search.py      │   headless Chrome → openlibrary.org/search + books.google.com pages
 └─────────┬────────────┘
           │  Book: title, authors, subjects, description, ISBNs, cover
           ▼
 ┌──────────────────────┐   subjects (cleaned) + title topic + concept lexicon
 │   topics.py          │   → ranked, de-duplicated Topic(name, queries[])
 └─────────┬────────────┘
           ▼
 ┌──────────────────────┐   headless Chrome (Selenium) → youtube.com/results (sp=Video filter)
 │  youtube_scraper.py  │   reads window.ytInitialData → videoRenderer parsing
 │                      │   (falls back to a plain HTTP fetch if Chrome is unavailable)
 └─────────┬────────────┘
           ▼
 ┌──────────────────────┐   score = relevance + educational wording + popularity/freshness
 │  curation.py         │           − junk wording − missing topic terms
 │                      │   selection = round-robin across topics, channel cap, filters
 └─────────┬────────────┘
           ▼
 ┌──────────────────────┐   OAuth 2.0 (browser) → playlists.insert, playlistItems.insert/delete
 │  youtube_api.py      │   YouTube Data API v3 · token refreshed automatically
 └─────────┬────────────┘
           ▼
 ┌──────────────────────┐   PlaylistRecord saved in data/playlists.json
 │  playlist_engine.py  │   create · check · update · update-all · export · prune · delete
 └─────────┬────────────┘
           ▼
 ┌──────────────────────┐   AutoUpdater daemon thread (GUI) or `update-all --due` (CLI)
 │  updater.py          │   every poll: any playlist due? → engine.update_all(only_due=True)
 └──────────────────────┘
```

### Headless Chrome details

`browser.py` keeps one Chrome instance per process, configured with `--headless=new`, automation switches disabled, a desktop user agent, image loading blocked (`prefs.images = 2`) for speed, and `eager` page-load strategy (YouTube keeps connections open, so load timeouts are tolerated and the DOM is read anyway). Google/YouTube cookie-consent interstitials are clicked through automatically, and a stale session is restarted once.

YouTube results are read from `ytInitialData` (the JSON YouTube embeds in the page) rather than CSS classes, which makes parsing resilient to layout changes. Shorts (`reelWatchEndpoint`), livestreams and premieres (no fixed duration) are skipped. `parse_*` functions are pure and unit-tested against fixtures.

### Curation scoring (see `curation.py`)

- **Relevance** — share of topic words found in the title (prefix-aware: *algorithmic* matches *algorithm*), exact topic-phrase bonus, all-words bonus, description matches, book-title terms.
- **Educational signals** — *lecture, course, explained, tutorial, full course, university, professor, introduction, crash course, …* in the title/snippet.
- **Penalties** — entertainment words (*prank, vlog, unboxing, gameplay, trailer, shorts, tier list, …*; ambiguous words like *reaction*, *challenge* or *drama* are deliberately not penalised) subtract far more than any bonus; videos with no topic terms at all are pushed below the bar.
- **Popularity / freshness** — logarithmic view-count boost, small boost for videos under two years old.

### Data files (`data/`)

The table below refers to the data folder as `data/` — that is the project folder when running from source; the installed app uses `%LOCALAPPDATA%\YouTubeUniversity\data` instead (`YTU_DATA_DIR` overrides both).

| File | Contents |
| --- | --- |
| `settings.json` | Preferences (table above). |
| `playlists.json` | Playlist records: books, topics + queries (topics you supplied yourself are stored with `source: "user"`), videos (score, reason, topic, position, added time, YouTube item id, status), build options (including any `custom_topics`), timestamps, auto-update settings. |
| `library.json` | The textbook library shown in the **Library** tab: every book you added or imported (title, authors, subjects, ISBN, cover URL, …), alphabetized in the gallery. |
| `covers/` | Cached PNG cover thumbnails for the Library gallery (plus small `.missing` markers for books without a cover). Safe to delete — they are re-downloaded when needed. |
| `token.json` | Google OAuth refresh token (created by sign-in; delete or *Sign out* to revoke locally). |
| `*.corrupt` | Any unreadable JSON file is moved aside instead of crashing the app. |

Writes are atomic (temp file + replace). `YTU_DATA_DIR` relocates the folder (used by the tests).

The data folder also holds `youtube_university.log` (the app's own log file), `selftest.log` (written by `YouTubeUniversity.exe --selftest`) and `updates/` (installers downloaded by the in-app updater).

### Project layout

```text
youtube university/
├─ app.py                     launch the desktop app
├─ start_app.bat              Windows double-click launcher
├─ update_playlists.bat       unattended `update-all --due` (Task Scheduler)
├─ requirements.txt
├─ client_secret.json.example template for your Google OAuth client
├─ youtube_university/
│  ├─ config.py               paths, defaults, settings helpers
│  ├─ isbn.py                 ISBN-10/13 validation, conversion, extraction
│  ├─ models.py               Book, Topic, Video, PlaylistRecord (+ timestamps)
│  ├─ storage.py              thread-safe atomic JSON persistence
│  ├─ browser.py              headless Chrome wrapper (Selenium, shared session)
│  ├─ book_search.py          Open Library / Google Books / Chrome page parsers + ranking
│  ├─ topics.py               topic extraction, user topic lists, subject cleaning, concept lexicon, queries
│  ├─ library.py              textbook library: alphabetical ordering, filter, cover-image cache
│  ├─ youtube_scraper.py      YouTube search via headless Chrome + ytInitialData parsing
│  ├─ curation.py             video scoring and round-robin selection
│  ├─ youtube_api.py          Google sign-in (OAuth) + YouTube Data API operations
│  ├─ playlist_engine.py      create / check / update / update-all / export / prune / delete
│  ├─ updater.py              background AutoUpdater thread + scheduling helpers
│  ├─ app_updates.py          GitHub Releases update check + installer download
│  ├─ telegram.py             Telegram bot notifications when videos are added to playlists
│  ├─ gui.py                  Tkinter desktop interface
│  └─ cli.py                  command-line interface
├─ docs/
│  ├─ GOOGLE_SETUP.md         step-by-step Google Cloud + OAuth instructions
│  └─ screenshots/            GUI screenshots used above
├─ packaging/                 Windows build pipeline
│  ├─ build_installer.py      one-command build: PyInstaller app + NSIS setup exe
│  ├─ youtube_university.spec PyInstaller recipe (one-folder bundle)
│  ├─ installer.nsi           NSIS 3 installer script (per-user install + uninstaller)
│  ├─ make_icon.py            draws the logo (red play button + graduation cap), writes the icon/PNGs
│  ├─ assets/app.ico          multi-size app, window, shortcut + installer icon
│  ├─ assets/logo.png         512 px logo master (shown above), logo-64.png for the GUI header
│  └─ version_info.txt        exe version resource (regenerated by the build)
├─ .github/workflows/
│  └─ release.yml             CI: test → build installer → attach to GitHub Release on v* tags
└─ tests/                     199 unittest tests (ISBN, topics, parsing, curation, storage, engine, library covers, updater, app updates, branding, YouTube API inserts, CLI book files, custom topics, Telegram notifications)
```

---

## Self-test

`python -m youtube_university.cli selftest` runs a live smoke test: searches textbooks for `--query` (default *algorithms*), extracts topics, launches headless Chrome, searches YouTube for the first query, scores the videos and prints the top five with their reasons. Useful for verifying Chrome/network on a new machine.

The compiled app has a console-less twin of the same check: `YouTubeUniversity.exe --selftest` writes its output to `<data dir>\selftest.log` and exits with code 0 when everything passed. Use it to verify an installed copy.

---

## Building the Windows installer

Prerequisites on the build machine: Windows, Python 3.11, [NSIS 3](https://nsis.sourceforge.io/Download) (default location `C:\Program Files (x86)\NSIS`), and the dependencies:

```bash
python -m pip install -r requirements.txt
python -m pip install pyinstaller        # Pillow too if packaging/assets/app.ico needs regenerating
python packaging/make_icon.py            # optional: redraw the logo and regenerate app.ico / logo.png / logo-64.png
python packaging/build_installer.py      # tests are separate: python -m unittest discover -s tests -t .
```

The script reads `__version__` from `youtube_university/__init__.py`, refreshes `packaging/version_info.txt` so the exe metadata matches, runs PyInstaller (`packaging/youtube_university.spec`) and then NSIS (`packaging/installer.nsi`). Outputs:

| Path | What it is |
| --- | --- |
| `dist/YouTubeUniversity/YouTubeUniversity.exe` | The self-contained one-folder application (bundled Python, tkinter, Selenium, Google API libraries, docs). |
| `dist/installer/YouTubeUniversity-Setup-<version>.exe` | The setup program users download (~42 MB). |

Useful flags: `--skip-app` (rebuild only the installer from an existing `dist/YouTubeUniversity`), `--skip-installer` (app only), `--version X.Y.Z` (override the version stamp).

When compiled, settings/playlists/token live in `%LOCALAPPDATA%\YouTubeUniversity\data` (not next to the exe), bundled docs are read from the PyInstaller resource folder, and the log goes to `<data dir>\youtube_university.log`.

### Publishing a new version

The GitHub repository is the update channel. [`.github/workflows/release.yml`](.github/workflows/release.yml) runs on every `v*` tag: it runs the tests, builds the app and installer on a clean Windows runner, uploads the installer as a workflow artifact and attaches it to a GitHub Release (with generated release notes).

To ship a new version:

1. Bump `__version__` in `youtube_university/__init__.py` and `APP_VERSION` in `youtube_university/config.py` (keep them identical).
2. Commit the change, then tag and push:

   ```bash
   git tag v1.0.1
   git push origin v1.0.1
   ```

3. Wait for the **Build installer & release** workflow to finish; the new setup exe appears under *Releases*. Installed copies of the app discover it through **Check for updates** within seconds of the release going live.

Manual release without CI: build locally with `python packaging/build_installer.py`, then run `gh release create v1.0.1 dist/installer/YouTubeUniversity-Setup-1.0.1.exe --generate-notes` (or upload the exe on the repository's *Releases* page). The updater looks for an asset whose name contains `Setup` and ends in `.exe`.

## Troubleshooting

| Symptom | Fix |
| --- | --- |
| *Could not start headless Chrome* | Install Chrome/Edge or set `YTU_CHROME_BINARY` to the browser executable; make sure the network allows Selenium Manager to fetch a driver. Run with `-v` for logs. |
| *Google OAuth client secret not found* | Follow [docs/GOOGLE_SETUP.md](docs/GOOGLE_SETUP.md); save the downloaded file as `client_secret.json` in the project folder (or pick it in the in-app dialog). |
| Google warns *"YouTube University hasn't completed verification"* | Normal for your own app in testing: **Advanced → Continue**. Set the OAuth consent screen's publishing status to **In production** so your sign-in does not expire after 7 days (see the guide). |
| `403 accessNotConfigured` | The **YouTube Data API v3** is not enabled for the Cloud project that owns your client secret. |
| `403 quotaExceeded` / *quota exceeded* | The default YouTube Data API quota is 10,000 units/day; creating a playlist costs 50 units and each video insert 50 units (≈190 inserts/day). Wait for the reset or request more quota. A partially filled playlist is saved with what was added, and updates reconcile against YouTube so nothing is duplicated. |
| `401` / *signed out* | The token expired or was revoked: sign in again. |
| Google Books API answers 429 | Anonymous Google Books quota is shared and often exhausted. The app automatically cools down for 30 minutes and continues with Open Library; add a `google_books_api_key` in Settings for reliable Google Books access. |
| *No suitable videos were found* | Lower **Min length (min)** or the `min_score` setting; add another textbook for more topics; some niche books have little on YouTube. |
| No textbooks found | Try a broader phrase; Open Library occasionally rate-limits — wait and retry; add the book directly by ISBN. |
| A book's topics look odd | Catalog subjects vary by edition. Try another edition or ISBN; topics come from the cleaned subjects, title, and concept lexicon. Or type the topics you want in the **Topics (optional)** box (CLI: `--topics "Topic A, Topic B"`) to override them completely. |
| *Check for updates* says the latest version even though a release exists | The updater reads GitHub's `releases/latest` endpoint, which ignores drafts and pre-releases. Make sure the release is published (not a draft, not marked pre-release) and its version tag (e.g. `v1.0.1`) is higher than the running version. |
| *Could not check for updates* | No internet, GitHub unreachable, or the rate limit for anonymous API requests was hit (60/hour per IP); try again later or open the release page manually. |
| Windows SmartScreen warns when running the installer | Expected for an unsigned installer: **More info → Run anyway**. |
| `409 ... ALREADY_EXISTS` / *Requested entity already exists* when adding videos | YouTube intermittently returns this transient conflict for inserts right after a playlist is created, even though the video is not in the playlist yet. The app checks whether the video is really in the playlist (1 quota unit) and retries the insert with exponential backoff (1 s, 2 s, 4 s, 8 s); a video that is already there counts as added, and a video that still cannot be added after the retries is skipped so the rest of the playlist is filled. If a playlist created by an older version is left empty, delete it in **My Playlists** (choose to delete it on YouTube too) and create it again. |

## Limitations & responsible use

- YouTube has no unauthenticated search API; the app reads **public** YouTube search result pages with a headless browser as you request them. That is fine for personal, interactive use — do not run it as a high-volume crawler or in a loop for many books at once. Your mileage may vary if YouTube changes its page structure (parsing is centralised in `youtube_scraper.py` and covered by fixture tests).
- YouTube Data API quota is limited (see above); every insert is one API call.
- Topic extraction is heuristic. It deliberately filters cataloguing jargon, call numbers and foreign-language headings, but some editions carry noisy subjects; adding a second textbook on the same subject usually improves the topic plan, and the **Topics (optional)** box lets you supply the exact topics you want for a playlist.
- Google sign-in is completed in your own browser via OAuth; the app never handles your Google password. Published playlists default to **unlisted** (visible to anyone with the link; pick `private` or `public` in the setup form or with `--privacy`).
- Not affiliated with YouTube or Google. Respect YouTube's Terms of Service and the rights of video creators; playlists simply link to videos on YouTube.
