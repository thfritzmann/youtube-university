import tempfile
import unittest
from pathlib import Path

from youtube_university.isbn import (
    clean_isbn,
    extract_isbn,
    is_valid_isbn10,
    is_valid_isbn13,
    isbn10_to_13,
    isbn13_to_10,
    load_isbn_file,
    normalize_isbn,
    parse_isbn_list,
    same_isbn,
)


class TestIsbn(unittest.TestCase):
    def test_clean(self):
        self.assertEqual(clean_isbn(" 978-0-13-110362-7 "), "9780131103627")
        self.assertEqual(clean_isbn("ISBN 0-13-110362-8"), "0131103628")
        self.assertEqual(clean_isbn("isbn-13: 9780131103627"), "9780131103627")
        self.assertEqual(clean_isbn(None), "")

    def test_validation(self):
        self.assertTrue(is_valid_isbn13("9780131103627"))
        self.assertTrue(is_valid_isbn13("978-0-13-110362-7"))
        self.assertFalse(is_valid_isbn13("9780131103628"))  # bad check digit
        self.assertFalse(is_valid_isbn13("0131103627"))  # 10 digits, not 13
        self.assertTrue(is_valid_isbn10("0131103628"))
        self.assertTrue(is_valid_isbn10("080442957X"))
        self.assertFalse(is_valid_isbn10("0131103629"))
        self.assertFalse(is_valid_isbn10("abcdefghij"))

    def test_conversion_roundtrip(self):
        self.assertEqual(isbn10_to_13("0131103628"), "9780131103627")
        self.assertEqual(isbn13_to_10("9780131103627"), "0131103628")
        self.assertEqual(isbn10_to_13("080442957X"), "9780804429573")
        self.assertEqual(isbn13_to_10("9780804429573"), "080442957X")
        # 979-prefixed ISBN-13 has no ISBN-10 twin
        self.assertEqual(isbn13_to_10("9791032305690"), "")
        self.assertEqual(isbn10_to_13("not-an-isbn"), "")

    def test_normalize_and_same(self):
        self.assertEqual(normalize_isbn("0-13-110362-8"), ("9780131103627", "0131103628"))
        self.assertEqual(normalize_isbn("978-0-13-110362-7"), ("9780131103627", "0131103628"))
        self.assertEqual(normalize_isbn("12345"), ("", ""))
        self.assertTrue(same_isbn("0131103628", "9780131103627"))
        self.assertFalse(same_isbn("0131103628", "9780131103702"))

    def test_extract_from_text(self):
        self.assertEqual(extract_isbn("As cited: ISBN 978-0-13-110362-7 (hardcover)"), "9780131103627")
        # ISBN-10 input is normalised to its ISBN-13 form
        self.assertEqual(extract_isbn("0-13-110362-8"), "9780131103627")
        self.assertEqual(extract_isbn("no number here"), "")


class TestIsbnList(unittest.TestCase):
    def test_one_per_line_with_hyphens_and_prefixes(self):
        text = "978-0-470-16982-7\nISBN 978-0-13-110362-7\nISBN-10: 0-13-110362-8\n 979-10-90636-07-1 \n"
        isbns, invalid = parse_isbn_list(text)
        # the ISBN-10 of 9780131103627 is the same book and is not repeated
        self.assertEqual(isbns, ["9780470169827", "9780131103627", "9791090636071"])
        self.assertEqual(invalid, [])

    def test_commas_tabs_and_spaces(self):
        text = "9780470169827, 9780495112587;9780205058389\t9780131103627  9791090636071"
        isbns, invalid = parse_isbn_list(text)
        self.assertEqual(
            isbns,
            ["9780470169827", "9780495112587", "9780205058389", "9780131103627", "9791090636071"],
        )
        self.assertEqual(invalid, [])

    def test_spreadsheet_rows(self):
        text = (
            "ISBN,Title,Author,Year\n"
            "9780470169827,Organic Chemistry,T. W. Graham Solomons,2007\n"
            "\"9780495112587\",Organic Chemistry,John E. McMurry,2007\n"
            "0205058388,Organic Chemistry,Morrison & Boyd,1959\n"
        )
        isbns, invalid = parse_isbn_list(text)
        self.assertEqual(isbns, ["9780470169827", "9780495112587", "9780205058389"])
        self.assertEqual(invalid, [])

    def test_input_order_is_preserved_and_duplicates_removed(self):
        text = "9780495112587\n9780470169827\n9780495112587\n0-13-110362-8\n978-0-13-110362-7"
        isbns, invalid = parse_isbn_list(text)
        self.assertEqual(isbns, ["9780495112587", "9780470169827", "9780131103627"])
        self.assertEqual(invalid, [])

    def test_invalid_isbn_like_numbers_are_reported(self):
        text = "9780470169828\n9780470169827\n9780470169828\nhello world\nOrder 12345678901234 shipped"
        isbns, invalid = parse_isbn_list(text)
        self.assertEqual(isbns, ["9780470169827"])
        self.assertEqual(invalid, ["9780470169828"])  # bad check digit, listed once

    def test_empty_input(self):
        self.assertEqual(parse_isbn_list(""), ([], []))
        self.assertEqual(parse_isbn_list("no isbns here at all"), ([], []))
        self.assertEqual(parse_isbn_list(None), ([], []))  # type: ignore[arg-type]

    def test_load_isbn_file_handles_bom_and_crlf(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "isbns.csv"
            path.write_bytes("\ufeffISBN,Title\r\n9780470169827,Organic Chemistry\r\n9780495112587,Organic Chemistry\r\n".encode("utf-8"))
            isbns, invalid = load_isbn_file(path)
        self.assertEqual(isbns, ["9780470169827", "9780495112587"])
        self.assertEqual(invalid, [])


if __name__ == "__main__":
    unittest.main()
