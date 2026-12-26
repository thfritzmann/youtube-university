import unittest

from youtube_university.models import Book
from youtube_university.topics import (
    MAX_CUSTOM_TOPICS,
    build_queries,
    clean_subject,
    clean_topic_name,
    concepts_in_text,
    extract_topics,
    parse_topic_list,
    smart_title,
    topic_from_title,
    topic_tokens,
    topics_from_names,
)


class TestTitleTopics(unittest.TestCase):
    def test_prefixes_and_editions(self):
        self.assertEqual(topic_from_title("Introduction to Algorithms, 3rd Edition"), "Algorithms")
        self.assertEqual(topic_from_title("Fundamentals of Physics"), "Physics")
        self.assertEqual(topic_from_title("The C Programming Language"), "C Programming Language")
        self.assertEqual(topic_from_title("Linear Algebra Done Right"), "Linear Algebra Done Right")
        self.assertEqual(topic_from_title("Concrete Mathematics: A Foundation for Computer Science"), "Concrete Mathematics")
        self.assertEqual(topic_from_title("Organic Chemistry (7th Edition)"), "Organic Chemistry")
        self.assertEqual(topic_from_title("A First Course in Probability"), "Probability")
        self.assertEqual(topic_from_title(""), "")

    def test_smart_title(self):
        self.assertEqual(smart_title("the theory of everything"), "The Theory of Everything")
        self.assertEqual(smart_title("linear algebra"), "Linear Algebra")


class TestSubjectCleaning(unittest.TestCase):
    def test_programming_parentheticals(self):
        self.assertEqual(clean_subject("C (Computer program language)"), "C programming")
        self.assertEqual(clean_subject("Python (Computer program language)"), "Python programming")
        self.assertEqual(clean_subject("C++ (Computer program language)"), "C++ programming")

    def test_google_books_paths(self):
        self.assertEqual(clean_subject("Computers / Database Administration & Management"), "Database Administration & Management")
        self.assertEqual(clean_subject("Mathematics Algebra General"), "Algebra")
        self.assertEqual(clean_subject("Computer science Mathematics"), "")
        self.assertEqual(clean_subject("Science / Chemistry / Organic"), "Chemistry Organic")

    def test_junk_and_foreign_rejected(self):
        for raw in [
            "005.74", "510", "54.10", "Qa76.9.d3 s5637 1999", "Qd 251.2 s689o 2000",
            "Textbooks", "Science textbooks", "open_syllabus_project", "Large type books",
            "Chimie organique", "Linguagem de programacao", "Darstellungstheorie",
            "Ciencias computacionales", "Structure programme", "Mathematics", "Science",
            "Wiskundige methoden", "Besturingssystemen", "Entwurf", "Syste mes d'exploitation",
            "Problems, exercises", "Juvenile literature", "",
        ]:
            self.assertEqual(clean_subject(raw), "", msg=f"expected rejection of {raw!r}")

    def test_good_subjects_survive(self):
        self.assertEqual(clean_subject("Organic Chemistry"), "Organic Chemistry")
        self.assertEqual(clean_subject("Lie algebras"), "Lie algebras")
        self.assertEqual(clean_subject("Operating systems (Computers)"), "Operating systems")
        self.assertEqual(clean_subject("Acid-base chemistry"), "Acid-base chemistry")


class TestExtractTopics(unittest.TestCase):
    def test_organic_chemistry(self):
        book = Book(
            isbn13="9780470169827",
            title="Organic Chemistry",
            authors=["T. W. Graham Solomons"],
            subjects=["Organic Chemistry", "Textbooks", "Chimie organique", "Biochemistry", "Science textbooks"],
            description="An introduction to organic chemistry, covering structure, reactions and organic synthesis.",
        )
        topics = extract_topics([book], max_topics=5, queries_per_topic=2)
        names = [t.name for t in topics]
        self.assertIn("Organic Chemistry", names)
        self.assertIn("Biochemistry", names)
        self.assertNotIn("Textbooks", names)
        self.assertNotIn("Chimie organique", names)
        self.assertEqual(len(names), len(set(n.lower() for n in names)))
        self.assertLessEqual(len(topics), 5)
        for topic in topics:
            self.assertEqual(len(topic.queries), 2)
            self.assertTrue(all(topic.name.lower() in q.lower() for q in topic.queries))
            self.assertGreater(topic.weight, 0)

    def test_title_and_concept_dedupe(self):
        book = Book(
            title="The C Programming Language",
            authors=["Kernighan", "Ritchie"],
            subjects=["C (Computer program language)", "Programming Languages", "C (Langage de programmation)"],
            description="Covers operators, control flow and data structures for C programmers.",
        )
        topics = extract_topics([book], max_topics=5, queries_per_topic=2)
        names = [t.name.lower() for t in topics]
        # "C programming" (subject + concept) wins over the broader "Programming"
        # and over the longer "C Programming Language" title variant.
        self.assertEqual(names[0], "c programming")
        self.assertNotIn("programming", names)
        self.assertNotIn("c programming language", names)
        self.assertNotIn("C (Langage de programmation)", [t.name for t in topics])
        # Lexicon concepts mined from the description still contribute coverage.
        self.assertTrue(any("data structures" in n for n in names))

    def test_multiple_books_merge(self):
        books = [
            Book(title="Linear Algebra Done Right", subjects=["Linear Algebra", "Algebras, Linear"]),
            Book(title="Introduction to Linear Algebra", subjects=["Linear Algebra", "Matrices"]),
        ]
        topics = extract_topics(books, max_topics=4, queries_per_topic=2)
        names = [t.name for t in topics]
        self.assertEqual(names[0], "Linear Algebra")
        self.assertIn("Matrices", names)
        self.assertLessEqual(len(topics), 4)

    def test_max_topics_and_queries(self):
        book = Book(
            title="Conceptual Physics",
            subjects=["Physics", "Thermodynamics", "Electromagnetism", "Quantum Mechanics", "Optics", "Relativity"],
            description="Covers classical mechanics, waves, electricity and magnetism.",
        )
        topics = extract_topics([book], max_topics=3, queries_per_topic=4)
        self.assertLessEqual(len(topics), 3)
        for topic in topics:
            self.assertEqual(len(topic.queries), 4)
            self.assertEqual(len({q.lower() for q in topic.queries}), 4)

    def test_fallback_without_metadata(self):
        topics = extract_topics([Book(title="My Odd Book")], max_topics=3)
        self.assertEqual(len(topics), 1)
        self.assertEqual(topics[0].name, "My Odd Book")
        self.assertTrue(topics[0].queries)

    def test_build_queries_and_tokens(self):
        queries = build_queries("Organic Chemistry", 2)
        self.assertEqual(queries, ["Organic Chemistry lecture", "Organic Chemistry explained"])
        self.assertEqual(len(build_queries("Calculus", 99)), 5)
        self.assertEqual({q.lower() for q in build_queries("Calculus", 5)}, {q.lower() for q in build_queries("Calculus", 5)})
        self.assertEqual(topic_tokens("Data Structures & Algorithms"), {"data", "structure", "algorithm"})
        self.assertEqual(topic_tokens("C++ programming"), {"c++", "programming"})

    def test_concepts_in_text(self):
        found = concepts_in_text("This course covers data structures, recursion and dynamic programming.")
        self.assertIn("Data Structures", found)
        self.assertIn("Recursion", found)
        self.assertIn("Dynamic Programming", found)
        self.assertNotIn("Organic Chemistry", found)


class TestCustomTopics(unittest.TestCase):
    def test_one_per_line(self):
        text = "Stereochemistry\nReaction Mechanisms\n  NMR Spectroscopy  \n"
        self.assertEqual(parse_topic_list(text), ["Stereochemistry", "Reaction Mechanisms", "NMR Spectroscopy"])

    def test_commas_and_semicolons(self):
        self.assertEqual(
            parse_topic_list("Organic Chemistry, Stereochemistry; Reaction Mechanisms\nNMR"),
            ["Organic Chemistry", "Stereochemistry", "Reaction Mechanisms", "NMR"],
        )

    def test_markers_stripped(self):
        text = "1. Organic Chemistry\n- Stereochemistry\n* Reaction Mechanisms\n2) NMR Spectroscopy\n(3) Spectroscopy\n• Acids\n"
        self.assertEqual(
            parse_topic_list(text),
            ["Organic Chemistry", "Stereochemistry", "Reaction Mechanisms", "NMR Spectroscopy", "Spectroscopy", "Acids"],
        )
        self.assertEqual(clean_topic_name("  -  Organic   Chemistry. "), "Organic Chemistry")
        # Numbers that are part of the topic are kept.
        self.assertEqual(parse_topic_list("3D Graphics\n3.5 GPA"), ["3D Graphics", "3.5 GPA"])

    def test_deduped_case_insensitively_in_order(self):
        text = "Organic Chemistry, organic chemistry, BIOCHEMISTRY, Biochemistry, Organic Chemistry"
        self.assertEqual(parse_topic_list(text), ["Organic Chemistry", "BIOCHEMISTRY"])

    def test_empty_and_blank_inputs(self):
        for value in ("", "   \n  \n", ",,,;;;", None, [], ["  ", ""]):
            self.assertEqual(parse_topic_list(value), [])

    def test_list_input_is_not_split_on_commas(self):
        self.assertEqual(parse_topic_list(["Calculus, Early Transcendentals", "Linear Algebra"]), [
            "Calculus, Early Transcendentals", "Linear Algebra",
        ])

    def test_max_topics(self):
        text = "\n".join(f"Topic {i}" for i in range(10))
        self.assertEqual(len(parse_topic_list(text, max_topics=4)), 4)
        self.assertEqual(parse_topic_list(text, max_topics=4)[-1], "Topic 3")

    def test_topics_from_names(self):
        topics = topics_from_names(["Stereochemistry", "Reaction Mechanisms"], queries_per_topic=3)
        self.assertEqual([t.name for t in topics], ["Stereochemistry", "Reaction Mechanisms"])
        self.assertTrue(all(t.source == "user" for t in topics))
        self.assertEqual(topics[0].queries, build_queries("Stereochemistry", 3))
        self.assertEqual(len(topics[0].queries), 3)
        self.assertEqual(topics[0].weight, 1.0)

    def test_topics_from_names_caps_count(self):
        names = [f"Topic {i}" for i in range(MAX_CUSTOM_TOPICS + 5)]
        self.assertEqual(len(topics_from_names(names)), MAX_CUSTOM_TOPICS)

    def test_long_topic_names_are_truncated(self):
        name = clean_topic_name("x" * 500)
        self.assertLessEqual(len(name), 120)


if __name__ == "__main__":
    unittest.main()
