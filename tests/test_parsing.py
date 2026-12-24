import json
import unittest

from bs4 import BeautifulSoup

from youtube_university.book_search import (
    dedupe_books,
    parse_google_books_page,
    parse_openlibrary_search_page,
    pick_isbns,
    rank_books,
)
from youtube_university.models import Book
from youtube_university.youtube_scraper import (
    extract_yt_initial_data,
    parse_age_days,
    parse_duration,
    parse_search_results,
    parse_video_renderer,
    parse_view_count,
)


def _renderer(video_id, title, channel="Channel", length="12:34", views="1,234,567 views",
              published="3 years ago", description="", shorts=False):
    item = {
        "videoId": video_id,
        "title": {"runs": [{"text": title}]},
        "ownerText": {"runs": [{"text": channel, "navigationEndpoint": {"browseEndpoint": {"browseId": "UC123"}}}]},
        "lengthText": {"simpleText": length},
        "viewCountText": {"simpleText": views},
        "publishedTimeText": {"simpleText": published},
        "thumbnail": {"thumbnails": [{"url": f"https://i.ytimg.com/vi/{video_id}/hq720.jpg"}]},
        "detailedMetadataSnippets": [{"snippetText": {"runs": [{"text": description}]}}] if description else [],
    }
    if shorts:
        item["navigationEndpoint"] = {"reelWatchEndpoint": {"videoId": video_id}}
    return item


def _search_payload(renderers):
    return {
        "contents": {
            "twoColumnSearchResultsRenderer": {
                "primaryContents": {
                    "sectionListRenderer": {
                        "contents": [
                            {"itemSectionRenderer": {"contents": [{"videoRenderer": r} for r in renderers]}}
                        ]
                    }
                }
            }
        }
    }


class TestYouTubeParsing(unittest.TestCase):
    def test_parse_duration(self):
        self.assertEqual(parse_duration("5:22:09"), 5 * 3600 + 22 * 60 + 9)
        self.assertEqual(parse_duration("53:22"), 3202)
        self.assertEqual(parse_duration("0:58"), 58)
        self.assertEqual(parse_duration(""), 0)
        self.assertEqual(parse_duration("LIVE"), 0)
        self.assertEqual(parse_duration(None), 0)

    def test_parse_view_count(self):
        self.assertEqual(parse_view_count("6,094,175 views"), 6_094_175)
        self.assertEqual(parse_view_count("864,728 views"), 864_728)
        self.assertEqual(parse_view_count("6.1M views"), 6_100_000)
        self.assertEqual(parse_view_count("1.2K views"), 1_200)
        self.assertEqual(parse_view_count("2B views"), 2_000_000_000)
        self.assertEqual(parse_view_count("No views"), 0)
        self.assertEqual(parse_view_count(""), 0)

    def test_parse_age_days(self):
        self.assertEqual(parse_age_days("3 days ago"), 3.0)
        self.assertEqual(parse_age_days("2 weeks ago"), 14.0)
        self.assertEqual(parse_age_days("8d ago"), 8.0)
        self.assertEqual(parse_age_days("2y ago"), 730.5)
        self.assertEqual(parse_age_days("4 years ago"), 1461.0)
        self.assertEqual(parse_age_days("11 months ago"), 334.8)
        self.assertEqual(parse_age_days(""), -1.0)
        self.assertEqual(parse_age_days("Streamed live"), -1.0)

    def test_parse_video_renderer(self):
        video = parse_video_renderer(
            _renderer("abc123", "Operating Systems Crash Course", channel="KnowledgeCatch",
                      views="6,094,175 views", published="4 years ago",
                      description="In this course operating systems are explained.")
        )
        self.assertIsNotNone(video)
        self.assertEqual(video.video_id, "abc123")
        self.assertEqual(video.title, "Operating Systems Crash Course")
        self.assertEqual(video.channel, "KnowledgeCatch")
        self.assertEqual(video.channel_id, "UC123")
        self.assertEqual(video.duration, 754)
        self.assertEqual(video.view_count, 6_094_175)
        self.assertEqual(video.age_days, 1461.0)
        self.assertIn("operating systems are explained", video.description)
        self.assertEqual(video.url, "https://www.youtube.com/watch?v=abc123")

    def test_shorts_and_live_are_skipped(self):
        self.assertIsNone(parse_video_renderer(_renderer("s1", "OS in 60 seconds", shorts=True)))
        live = _renderer("l1", "Operating Systems Live Stream")
        del live["lengthText"]
        self.assertIsNone(parse_video_renderer(live))
        self.assertIsNone(parse_video_renderer({"videoId": "x"}))  # no title
        self.assertIsNone(parse_video_renderer({}))

    def test_parse_search_results_dedupes(self):
        payload = _search_payload([
            _renderer("v1", "Organic Chemistry Lecture 1"),
            _renderer("v1", "Organic Chemistry Lecture 1 (duplicate)"),
            _renderer("v2", "Organic Chemistry Lecture 2", views="12K views"),
            _renderer("s1", "Short", shorts=True),
        ])
        videos = parse_search_results(payload)
        self.assertEqual([v.video_id for v in videos], ["v1", "v2"])
        self.assertEqual(videos[1].view_count, 12_000)

    def test_extract_yt_initial_data(self):
        payload = _search_payload([_renderer("v1", "Calculus Lecture 1")])
        html = "<html><script>var ytInitialData = " + json.dumps(payload) + ";</script></html>"
        data = extract_yt_initial_data(html)
        self.assertIsNotNone(data)
        self.assertEqual([v.video_id for v in parse_search_results(data)], ["v1"])
        html2 = '<script>window["ytInitialData"] = ' + json.dumps(payload) + ";</script>"
        self.assertIsNotNone(extract_yt_initial_data(html2))
        self.assertIsNone(extract_yt_initial_data("<html>no data</html>"))
        self.assertIsNone(extract_yt_initial_data(""))


class TestBookParsing(unittest.TestCase):
    def test_pick_isbns(self):
        self.assertEqual(pick_isbns(["0-13-110362-8"]), ("9780131103627", "0131103628"))
        self.assertEqual(pick_isbns(["0131103709", "9780131103702"]), ("9780131103702", "0131103709"))
        self.assertEqual(pick_isbns(["invalid", "9791032305690"]), ("9791032305690", ""))
        self.assertEqual(pick_isbns([]), ("", ""))

    def test_parse_google_books_page(self):
        html = """
        <html><head>
          <meta property="og:title" content="The C Programming Language">
          <meta name="description" content="A complete guide to ANSI C.">
          <meta property="og:image" content="https://books.google.com/books/content?id=X">
          <meta property="og:url" content="https://books.google.com/books/about/The_C_Programming_Language.html?id=X">
        </head><body>
          <a href="https://www.google.com/search?tbo=p&amp;tbm=bks&amp;q=subject:%22Computers%22&amp;source=gbs_ge_summary_r">Computers</a>
          <a href="https://www.google.com/search?tbo=p&amp;tbm=bks&amp;q=subject:%22Computers+/+Languages+/+C%22&amp;source=gbs_metadata_r">Computers / Languages / C</a>
          <a href="https://www.google.com/search?tbo=p&amp;tbm=bks&amp;q=subject:%22Computers+/+Languages+/+General%22">Computers / Languages / General</a>
          <script>var junk = "ISBN 0000000000";</script>
          <div>ISBN 0131103709, 9780131103702 Length 272 pages Subjects Computers › Languages › General
          Export Citation Publisher Prentice Hall, 1988</div>
        </body></html>
        """
        book = parse_google_books_page(BeautifulSoup(html, "html.parser"))
        self.assertIsNotNone(book)
        self.assertEqual(book.title, "The C Programming Language")
        self.assertEqual(book.description, "A complete guide to ANSI C.")
        self.assertEqual(book.page_count, 272)
        self.assertEqual(book.publisher, "Prentice Hall")
        self.assertEqual(book.published_year, "1988")
        self.assertEqual(book.isbn13, "9780131103702")
        self.assertEqual(book.isbn10, "0131103709")
        self.assertIn("Computers / Languages / C", book.subjects)
        self.assertEqual(book.source, "googlebooks")

    def test_google_books_page_without_title(self):
        self.assertIsNone(parse_google_books_page(BeautifulSoup("<html><body>nope</body></html>", "html.parser")))

    def test_parse_openlibrary_search_page(self):
        html = """
        <ul>
          <li class="searchResultItem">
            <div class="details">
              <h3 class="booktitle"><a class="results" href="/works/OL8227669W/Organic_Chemistry?edition=key%3A/books/OL3682587M">Organic chemistry.</a></h3>
              <span class="bookauthor">by <a href="/authors/OL1A/Author">T. W. Graham Solomons</a></span>
              <span class="resultStats">4.1 (10 ratings)</span>
              <img src="//covers.openlibrary.org/b/id/304597-M.jpg">
            </div>
          </li>
          <li class="searchResultItem"><div>no link here</div></li>
        </ul>
        """
        items = parse_openlibrary_search_page(BeautifulSoup(html, "html.parser"))
        self.assertEqual(len(items), 1)
        item = items[0]
        self.assertEqual(item["work_key"], "/works/OL8227669W")
        self.assertEqual(item["edition_key"], "/books/OL3682587M")
        self.assertEqual(item["title"], "Organic chemistry")
        self.assertEqual(item["authors"], ["T. W. Graham Solomons"])
        self.assertEqual(item["cover_url"], "https://covers.openlibrary.org/b/id/304597-M.jpg")

    def test_dedupe_keeps_same_title_different_authors_apart(self):
        a = Book(title="Organic Chemistry", authors=["T. W. Graham Solomons"], subjects=["Organic Chemistry"])
        b = Book(title="Organic Chemistry", authors=["John E. McMurry"])
        c = Book(title="Organic Chemistry", authors=["John E. McMurry"], description="Richer record")
        merged = dedupe_books([a, b, c])
        self.assertEqual(len(merged), 2)
        self.assertEqual(merged[1].description, "Richer record")

    def test_dedupe_merges_by_isbn(self):
        a = Book(isbn13="9780131103627", title="The C Programming Language", authors=["Kernighan"])
        b = Book(isbn10="0131103628", title="C Programming Language", description="desc", subjects=["C programming"])
        merged = dedupe_books([a, b])
        self.assertEqual(len(merged), 1)
        self.assertEqual(merged[0].title, "The C Programming Language")
        self.assertEqual(merged[0].subjects, ["C programming"])

    def test_rank_books_prefers_textbook_like(self):
        textbook = Book(title="Organic Chemistry", authors=["Solomons"], isbn13="9780470169827",
                        subjects=["Organic Chemistry", "Textbooks"], page_count=1268, edition_count=35,
                        description="A textbook.")
        novel = Book(title="Organic Chemistry: A Love Story", authors=["Someone"], page_count=120)
        ranked = rank_books([novel, textbook], "organic chemistry")
        self.assertEqual(ranked[0].title, "Organic Chemistry")
        self.assertGreater(ranked[0].edition_count, ranked[1].edition_count)


if __name__ == "__main__":
    unittest.main()
