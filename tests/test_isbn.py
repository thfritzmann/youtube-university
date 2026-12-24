import unittest

from youtube_university.isbn import (
    clean_isbn,
    extract_isbn,
    is_valid_isbn10,
    is_valid_isbn13,
    isbn10_to_13,
    isbn13_to_10,
    normalize_isbn,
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


if __name__ == "__main__":
    unittest.main()
