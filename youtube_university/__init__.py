"""YouTube University - build living YouTube playlists from textbooks.

The package is organised in layers:

* :mod:`youtube_university.config` / :mod:`youtube_university.storage` - settings and on-disk state
* :mod:`youtube_university.isbn` / :mod:`youtube_university.models` - domain objects
* :mod:`youtube_university.browser` - headless Chrome wrapper (Selenium)
* :mod:`youtube_university.book_search` - textbook search via Open Library / Google Books / headless Chrome
* :mod:`youtube_university.topics` - derive playlist topics + search queries from book metadata
* :mod:`youtube_university.youtube_scraper` - headless Chrome YouTube search
* :mod:`youtube_university.curation` - score and select videos
* :mod:`youtube_university.youtube_api` - Google sign-in and YouTube playlist writes (OAuth)
* :mod:`youtube_university.playlist_engine` - create / update / prune playlists
* :mod:`youtube_university.updater` - background auto-update scheduler
* :mod:`youtube_university.gui` / :mod:`youtube_university.cli` - user interfaces
"""

__version__ = "1.2.0"
__app_name__ = "YouTube University"
