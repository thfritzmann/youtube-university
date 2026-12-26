"""Derive playlist topics and YouTube search queries from textbook metadata.

Strategy (most specific signal first):

1. **Subjects** - Open Library / Google Books subject headings, cleaned of
   library jargon, parentheticals and foreign-language duplicates.
2. **Title** - the book's main title with edition noise and filler prefixes
   ("Introduction to", "Fundamentals of", ...) removed.
3. **Concept lexicon** - a curated vocabulary of common textbook concepts
   (e.g. "eigenvalues", "data structures", "quantum mechanics") found in the
   title, subjects or description. This catches topics the cataloguers missed.

Candidates are scored, merged when they describe the same topic, and broader
duplicates of an already-picked topic are dropped.
"""

from __future__ import annotations

import re
from typing import Any, Iterable, Optional, Sequence

from .models import Book, Topic

# ---------------------------------------------------------------------------
# Query templates
# ---------------------------------------------------------------------------

QUERY_TEMPLATES: tuple[str, ...] = (
    "{topic} lecture",
    "{topic} explained",
    "{topic} full course",
    "{topic} tutorial",
    "{topic} crash course",
)

# ---------------------------------------------------------------------------
# Filtering vocabularies
# ---------------------------------------------------------------------------

GENERIC_SUBJECTS: frozenset[str] = frozenset({
    "science", "sciences", "mathematics", "physics", "chemistry", "biology",
    "computers", "computer science", "technology & engineering", "technology",
    "reference", "general", "education", "teaching", "study aids", "study",
    "research", "learning", "science textbooks", "textbooks", "nonfiction",
    "juvenile nonfiction", "young adult nonfiction", "electronic books",
    "books", "social science", "social sciences", "history", "humanities",
    "engineering", "medicine", "health & fitness", "self-help", "business & economics",
    "business", "economics", "psychology", "philosophy", "language arts & disciplines",
    "juvenile literature", "children's nonfiction", "young adult literature",
    "miscellanea", "popular works", "handbooks, manuals", "software", "hardware",
})

SUBJECT_JUNK_MARKERS: tuple[str, ...] = (
    "textbook", "study aids", "open_syllabus", "accessible book", "accessible_book",
    "large type", "in_library", "in library", "protected daisy", "examinations",
    "problems, exercises", "problems and exercises", "programmed instruction",
    "self-instruction", "outlines, syllabi", "juvenile", "translations",
    "bibliography", "history and criticism", "periodicals", "congresses",
    "dictionaries", "encyclopedias", "biography", "computer-assisted instruction",
    "study and teaching", "methodology", "research methods", "statistical methods",
    "data processing", "examinations, questions", "problems exercises",
    "examinations questions", "handbooks manuals", "outlines syllabi",
    "microsoft windows", "microsoft office", "computer books:",
)

FOREIGN_HINTS: frozenset[str] = frozenset({
    # French
    "chimie", "langue", "langues", "langage", "manuel", "manuels", "enseignement",
    "programmation", "algorithmes", "algorithme", "donnees", "informatique",
    "mathematiques", "physique", "sciences", "exercices", "corriges",
    "economie", "gestion", "droit", "histoire", "sociologie", "philosophie",
    "psychologie", "algebre", "theorie", "probabilites", "statistiques",
    # Spanish / Portuguese
    "lenguaje", "programacion", "quimica", "computadoras", "computacion",
    "informatica", "tecnicas", "metodos", "introduccion", "fundamentos",
    "principios", "ciencia", "historia", "matematicas", "fisica", "biologia",
    "estadistica", "probabilidad", "calculo", "edicion", "traduccion",
    "linguagem", "programacao", "banco", "dados", "algoritmos", "algoritmo",
    "matematica", "computacao", "sistemas", "operacionais", "operativos",
    "redes", "inteligencia", "aprendizado", "maquina", "administracao",
    "administracion", "contabilidade", "contabilidad", "engenharia", "ciencia",
    "cuaderno", "werkboek", "gestao", "direito", "ordenador", "computadora",
    # German / Dutch / Italian
    "organische", "chemie", "mathematik", "physik", "biologie", "lehrbuch",
    "aufgaben", "losungen", "werkstoffe", "darstellungstheorie", "darstellungen",
    "theoretische", "diskrete", "lineare", "einfuhrung", "grundlagen",
    "programmierung", "programmiersprache", "computersprache", "datenbanken",
    "betriebssysteme", "rechnerarchitektur", "wahrscheinlichkeit",
    "wahrscheinlichkeitsrechnung", "statistik", "programmazione", "linguaggio",
    "geometria", "probabilita", "statistica", "diritto", "programmeertaal",
    "wiskunde", "kansrekening", "statistiek", "geschiedenis", "filosofie",
    "psychologie", "economie", "recht", "ordinateur",
    # more cataloguing leaks seen in the wild
    "programme", "formel", "ciencias", "computacionales", "representatie",
    "representaciones", "datenbanksystem", "datenbanksysteme", "datenbank",
    "algorithmen", "kryptographie", "rechnernetze", "mathematische",
    "angewandte", "numerische", "verteilungen", "kombinatorik", "zahlentheorie",
    "wiskundige", "methoden", "inleiding", "oefeningen", "uitwerkingen",
    "besturingssystemen", "besturingssysteem", "betriebssystem", "entwurf",
    "exploitation", "systeme", "systemes", "ordinateurs", "betriebssysteme",
    "lehrbucher", "grundkurs", "rechnerorganisation", "datenstrukturen",
    "logiciel", "logiciels", "operativsystem", "operativsysteme", "operativsystemer",
    "programvaror", "datorer", "datorteknik", "tietokoneet", "ohjelmistot",
})

SUBJECT_PATH_GENERIC: frozenset[str] = frozenset({
    "computers", "general", "languages", "science", "technology & engineering",
    "reference", "mathematics", "medical", "business & economics", "social science",
    "juvenile nonfiction", "study aids", "computer science", "textbooks",
})

LEADING_PHRASES: tuple[str, ...] = (
    "a first course in ", "first course in ", "a practical introduction to ",
    "practical introduction to ", "introduction to ", "intro to ",
    "fundamentals of ", "principles of ", "essentials of ", "elements of ",
    "concepts of ", "foundations of ", "basics of ", "understanding ",
    "the ", "an ", "a ",
)

_SMALL_WORDS = {"a", "an", "the", "and", "or", "but", "of", "in", "on", "for", "to",
                "with", "at", "by", "from", "as", "into", "via", "per", "vs", "vs."}

_STOPWORDS: frozenset[str] = frozenset({
    "a", "an", "the", "and", "or", "but", "if", "of", "in", "on", "at", "to", "for",
    "with", "by", "from", "as", "is", "are", "was", "were", "be", "been", "being",
    "this", "that", "these", "those", "it", "its", "into", "than", "then", "so",
    "such", "not", "no", "you", "your", "we", "our", "they", "their", "he", "she",
    "his", "her", "which", "who", "whom", "what", "when", "where", "why", "how",
    "all", "any", "both", "each", "few", "more", "most", "other", "some", "only",
    "own", "same", "too", "very", "can", "will", "just", "also", "about", "over",
    "under", "between", "through", "during", "before", "after", "above", "below",
    "up", "down", "out", "off", "again", "further", "once", "here", "there",
    "using", "use", "used", "uses", "includes", "including", "include", "included",
    "edition", "ed", "vol", "volume", "book", "books", "textbook", "textbooks",
})

# ---------------------------------------------------------------------------
# Concept lexicon - canonical display spellings of common textbook concepts.
# ---------------------------------------------------------------------------

CONCEPTS: tuple[str, ...] = (
    # Mathematics
    "Algebra", "Linear Algebra", "Abstract Algebra", "Calculus", "Multivariable Calculus",
    "Differential Equations", "Real Analysis", "Complex Analysis", "Number Theory",
    "Discrete Mathematics", "Probability", "Statistics", "Geometry", "Trigonometry",
    "Topology", "Graph Theory", "Optimization", "Numerical Methods", "Set Theory",
    "Mathematical Proofs", "Eigenvalues", "Vector Spaces", "Matrices", "Determinants",
    "Sequences and Series", "Fourier Analysis", "Partial Differential Equations",
    # Computer science
    "Algorithms", "Data Structures", "Programming", "Object-Oriented Programming",
    "Functional Programming", "Operating Systems", "Computer Networks", "Databases",
    "SQL", "Computer Architecture", "Compilers", "Theory of Computation",
    "Automata Theory", "Cryptography", "Computer Security", "Machine Learning",
    "Deep Learning", "Artificial Intelligence", "Computer Graphics",
    "Software Engineering", "Web Development", "Distributed Systems",
    "Parallel Computing", "Cloud Computing", "Data Science", "Computer Organization",
    "Assembly Language", "Recursion", "Dynamic Programming", "Pointers",
    "Memory Management", "Control Flow", "Complexity Theory", "Information Theory",
    "Reinforcement Learning", "Natural Language Processing", "Computer Vision",
    "Neural Networks", "Python Programming", "Java Programming", "C Programming",
    "C++ Programming", "JavaScript", "Linux", "Git", "Data Mining", "Big Data",
    # Physics
    "Classical Mechanics", "Quantum Mechanics", "Electromagnetism", "Thermodynamics",
    "Statistical Mechanics", "Relativity", "Optics", "Fluid Mechanics", "Astrophysics",
    "Cosmology", "Particle Physics", "Condensed Matter", "Waves", "Electricity",
    "Magnetism", "Nuclear Physics", "Solid State Physics", "Quantum Field Theory",
    "Special Relativity", "General Relativity", "Kinematics", "Newton's Laws",
    "Circuits", "Electronics", "Signal Processing", "Control Systems",
    "Electrical Engineering", "Materials Science", "Mechanics of Materials",
    "Statics", "Dynamics", "Heat Transfer", "Engineering Mechanics",
    # Chemistry
    "Organic Chemistry", "Inorganic Chemistry", "Physical Chemistry",
    "Analytical Chemistry", "Biochemistry", "Stoichiometry", "Chemical Bonding",
    "Chemical Kinetics", "Electrochemistry", "Spectroscopy", "Acid-Base Chemistry",
    "Quantum Chemistry", "Polymer Chemistry", "Organic Synthesis", "Periodic Table",
    "Chemical Reactions", "Acids and Bases", "Molecular Orbital Theory",
    # Biology & medicine
    "Cell Biology", "Molecular Biology", "Genetics", "Evolution", "Ecology",
    "Microbiology", "Human Anatomy", "Physiology", "Neuroscience", "Botany",
    "Zoology", "Immunology", "Developmental Biology", "Pharmacology", "Virology",
    "Pathology", "Epidemiology", "Public Health", "Nursing", "Nutrition",
    "DNA Replication", "Protein Synthesis", "Metabolism", "Photosynthesis",
    "Cellular Respiration", "Mendelian Genetics", "CRISPR",
    # Economics, business, law
    "Microeconomics", "Macroeconomics", "Econometrics", "Game Theory", "Finance",
    "Accounting", "Financial Accounting", "Corporate Finance", "Marketing",
    "Management", "Entrepreneurship", "International Trade", "Behavioral Economics",
    "Supply and Demand", "Contract Law", "Constitutional Law", "Criminal Law",
    # Psychology & social sciences
    "Cognitive Psychology", "Developmental Psychology", "Social Psychology",
    "Abnormal Psychology", "Sociology", "Anthropology", "Political Science",
    "Philosophy", "Ethics", "Logic", "Linguistics", "Critical Thinking",
    "Research Methods", "Psychoanalysis", "Behavioral Psychology",
    # Statistics & data
    "Regression Analysis", "Experimental Design", "Hypothesis Testing",
    "Bayesian Statistics", "Data Analysis", "Excel", "R Programming",
    # Humanities, writing, arts
    "Academic Writing", "Rhetoric", "Grammar", "English Literature", "World History",
    "Art History", "Music Theory", "Public Speaking", "Creative Writing",
    "Technical Writing", "American History", "European History",
)


def _concept_pattern(phrase: str) -> re.Pattern[str]:
    low = phrase.lower().strip()
    words = [re.escape(w) for w in re.split(r"[\s\-/]+", low) if w]
    if not words:
        return re.compile(r"(?!x)x")
    last = words[-1]
    if last.endswith("s"):
        last = last[:-1] + "e?s?"
    else:
        last = last + "s?"
    words[-1] = last
    return re.compile(r"(?<![a-z0-9])" + r"[\s\-/]+".join(words) + r"(?![a-z0-9])")


_CONCEPT_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = tuple(
    (concept, _concept_pattern(concept)) for concept in CONCEPTS
)


# ---------------------------------------------------------------------------
# Small text helpers
# ---------------------------------------------------------------------------

def smart_title(text: str) -> str:
    """Title-case a phrase, keeping small connector words lowercase."""
    words = str(text).split()
    out: list[str] = []
    for idx, word in enumerate(words):
        if idx > 0 and word.lower() in _SMALL_WORDS:
            out.append(word.lower())
        elif "-" in word and not word.isupper():
            out.append("-".join(part[:1].upper() + part[1:] for part in word.split("-")))
        else:
            out.append(word[:1].upper() + word[1:] if word else word)
    return " ".join(out)


def _normalize_for_match(text: str) -> str:
    text = str(text or "").lower()
    text = re.sub(r"[\u2010-\u2015]", " ", text)  # dashes
    text = re.sub(r"\s+", " ", text)
    return text


def topic_tokens(text: str) -> set[str]:
    """Lower-case content tokens used for fuzzy topic de-duplication."""
    tokens = re.findall(r"[a-z0-9][a-z0-9+#]*", str(text or "").lower())
    out: set[str] = set()
    for tok in tokens:
        if tok in _STOPWORDS:
            continue
        if len(tok) < 2 and tok not in {"c", "r"}:
            continue
        if len(tok) > 3 and tok.endswith("s") and not tok.endswith("ss"):
            tok = tok[:-1]
            if tok.endswith("ie"):
                tok = tok[:-2] + "y"
        out.add(tok)
    return out


def _is_generic_subject(text: str) -> bool:
    low = text.lower().strip()
    if low in GENERIC_SUBJECTS:
        return True
    return any(marker in low for marker in SUBJECT_JUNK_MARKERS)


def _looks_foreign(text: str) -> bool:
    if any(ord(ch) > 127 for ch in text):
        return True
    words = set(re.findall(r"[a-z]+", text.lower()))
    return bool(words & FOREIGN_HINTS)


def _strip_leading_generic(text: str) -> str:
    """Drop leading bucket words, e.g. 'Computers Database Management' -> 'Database Management'."""
    words = text.split()
    while len(words) > 1:
        if words[0].lower() in SUBJECT_PATH_GENERIC:
            words = words[1:]
        elif len(words) > 2 and " ".join(words[:2]).lower() in SUBJECT_PATH_GENERIC:
            words = words[2:]
        else:
            break
    while len(words) > 1 and words[-1].lower() in {"general", "textbooks", "study aids"}:
        words = words[:-1]
    return " ".join(words)


def _normalize_programming_phrase(text: str) -> str:
    text = re.sub(r"\bcomputer\s+program(?:ming)?\s+language\b", "programming", text, flags=re.I)
    text = re.sub(r"\bprogram(?:ming)?\s+language\b", "programming", text, flags=re.I)
    return text


def clean_subject(raw: str) -> str:
    """Turn a raw catalog subject heading into a clean, searchable topic name."""
    s = str(raw or "").strip()
    if not s or len(s) > 90:
        return ""

    match = re.match(r"^(.*?)\s*\(([^()]*)\)\s*$", s)
    if match:
        base, inner = match.group(1).strip(), match.group(2).strip()
        inner_norm = _normalize_programming_phrase(inner).strip()
        if base and len(base) <= 12 and inner_norm and inner_norm.lower() != base.lower():
            # "C (Computer program language)" -> "C programming"
            # "Python (Computer program language)" -> "Python programming"
            if inner_norm.lower() in {"programming", "programming language"}:
                s = f"{base} programming"
            elif len(base) <= 3:
                s = f"{base} {inner_norm}"
            else:
                s = base
        else:
            s = base

    s = _normalize_programming_phrase(s)
    s = re.sub(r"^computer books:\s*", "", s, flags=re.I)
    s = s.replace("--", " ").replace("—", " ").replace("/", " / ")
    s = re.sub(r"[,;]", " ", s)
    s = re.sub(r"\s+", " ", s).strip(" .,;:-/")
    if re.match(r"^\d", s) or re.match(r"^[A-Za-z]{1,3}\.?\s?\d", s):
        # Dewey / Library of Congress call numbers ("005.74", "QA76.9.D3 S5637")
        # are shelving codes, not topics.
        return ""
    if " / " in s:
        # Google Books style hierarchy, e.g. "Computers / Languages / C":
        # drop the broad top-level buckets and keep the descriptive leaves.
        parts = [p.strip() for p in s.split(" / ") if p.strip() and p.strip().lower() not in SUBJECT_PATH_GENERIC]
        s = " ".join(parts)
    s = _strip_leading_generic(s)
    if not s or len(s) < 3 or len(s) > 60:
        return ""
    if _is_generic_subject(s):
        return ""
    if _looks_foreign(s):
        return ""
    if s.isupper() or s == s.lower():
        s = smart_title(s)
    if s.lower() in GENERIC_SUBJECTS:
        return ""
    return s


def topic_from_title(title: str) -> str:
    """Main title -> topic, dropping subtitles, edition markers and filler prefixes."""
    t = str(title or "").strip()
    if not t:
        return ""
    t = t.split(":")[0]
    t = re.sub(r"\([^)]*\)|\[[^\]]*\]", " ", t)
    t = re.sub(r"\b\d+(?:st|nd|rd|th)\s+ed(?:ition|\.)?\b", " ", t, flags=re.I)
    t = re.sub(r"\bedition\b", " ", t, flags=re.I)
    t = re.sub(r"\b(?:volume|vol\.?)\s*\d+\b", " ", t, flags=re.I)
    t = re.sub(r"\s+", " ", t).strip(" ,-–—")
    low = t.lower()
    for prefix in LEADING_PHRASES:
        if low.startswith(prefix):
            remainder = t[len(prefix):].strip(" ,-–—")
            if remainder:
                t = remainder
            break
    t = t.strip(" ,-–—")
    if not t:
        return ""
    if t.isupper() or t == t.lower() or any(ch.isupper() for ch in t):
        t = smart_title(t)
    if len(t) > 55:
        return ""
    if not topic_tokens(t):
        return ""
    return t


def build_queries(topic: str, count: int = 2) -> list[str]:
    """Build ``count`` distinct YouTube search queries for a topic."""
    count = max(1, min(int(count or 2), len(QUERY_TEMPLATES)))
    queries: list[str] = []
    seen: set[str] = set()
    for template in QUERY_TEMPLATES:
        query = template.format(topic=topic).strip()
        key = query.lower()
        if key not in seen:
            seen.add(key)
            queries.append(query)
        if len(queries) >= count:
            break
    return queries


#: Upper bound on the topics a user may supply by hand for one playlist.
MAX_CUSTOM_TOPICS = 30

# Leading list markers people paste from notes/spreadsheets: "-", "*", "•",
# "1.", "2)", "(3)", "4:". A decimal like "3.5" is not treated as a marker.
_TOPIC_LIST_MARKER = re.compile(r"^\s*(?:[-–—*•·]+|\d+\s*[.):\]](?!\d)|\(\d+\))\s*")


def clean_topic_name(name: str) -> str:
    """Normalise one user-supplied topic name (strip markers, collapse spaces)."""
    text = _TOPIC_LIST_MARKER.sub("", str(name or ""))
    text = re.sub(r"\s+", " ", text).strip()
    return text.strip(" .,;:-–—")[:120]


def parse_topic_list(text: Any, max_topics: Optional[int] = None) -> list[str]:
    """Parse a user-typed list of topics.

    Accepts text with one topic per line, or topics separated by commas or
    semicolons. Leading list markers ("1.", "-", "•", "(2)") are stripped,
    whitespace is collapsed and duplicates are removed case-insensitively
    (the first spelling wins).

    A list/tuple input is treated as one topic per item (items are not split
    on commas), which is what the CLI's repeatable ``--topic`` uses.
    """
    if not text:
        return []
    if isinstance(text, str):
        raw_items: Iterable[Any] = re.split(r"[\r\n,;]+", text)
    elif isinstance(text, (list, tuple, set, frozenset)):
        raw_items = [item for item in text if item is not None]
    else:
        raw_items = re.split(r"[\r\n,;]+", str(text))

    names: list[str] = []
    seen: set[str] = set()
    for raw in raw_items:
        name = clean_topic_name(raw)
        if not name:
            continue
        key = name.lower()
        if key in seen:
            continue
        seen.add(key)
        names.append(name)
        if max_topics is not None and len(names) >= max_topics:
            break
    return names


def topics_from_names(
    names: Sequence[str],
    queries_per_topic: int = 2,
    max_topics: int = MAX_CUSTOM_TOPICS,
) -> list[Topic]:
    """Turn the user's own topic names into :class:`Topic` objects.

    Every topic gets the standard query templates and ``source="user"`` so it
    is recognisable in the playlist record, description and CLI output.
    """
    topics: list[Topic] = []
    for name in parse_topic_list(names, max_topics=max_topics):
        topics.append(
            Topic(
                name=name,
                queries=build_queries(name, queries_per_topic),
                weight=1.0,
                source="user",
            )
        )
    return topics


def concepts_in_text(text: str) -> list[str]:
    """Return canonical lexicon concepts mentioned in ``text`` (in lexicon order)."""
    haystack = _normalize_for_match(text)
    return [concept for concept, pattern in _CONCEPT_PATTERNS if pattern.search(haystack)]


# ---------------------------------------------------------------------------
# Main entry point
# ---------------------------------------------------------------------------

def extract_topics(
    books: Sequence[Book],
    max_topics: int = 5,
    queries_per_topic: int = 2,
) -> list[Topic]:
    """Build an ordered, de-duplicated list of :class:`Topic` for the given books."""
    max_topics = max(1, int(max_topics or 5))
    queries_per_topic = max(1, min(int(queries_per_topic or 2), len(QUERY_TEMPLATES)))

    # token-key -> {"name", "score", "source", "sources"}
    candidates: dict[str, dict] = {}

    def add(name: str, score: float, source: str) -> None:
        name = " ".join(str(name or "").split()).strip(" .,;:-")
        toks = topic_tokens(name)
        if not toks or len(name) < 2:
            return
        key = " ".join(sorted(toks))
        entry = candidates.get(key)
        if entry is None:
            candidates[key] = {"name": name, "score": score, "source": source, "sources": {source}}
            return
        entry["score"] += score
        entry["sources"].add(source)
        # Prefer readable display casing over SHOUTING or lower case.
        if name.isupper() or name == name.lower():
            name = smart_title(name)
        if len(name) > len(entry["name"]) and entry["name"].lower() in name.lower():
            entry["name"] = name

    for book in books:
        for subject in book.subjects or []:
            cleaned = clean_subject(subject)
            if cleaned:
                add(cleaned, 1.5, "subject")

        title_topic = topic_from_title(book.title)
        if not title_topic and book.subtitle:
            title_topic = topic_from_title(book.subtitle)
        if title_topic:
            add(title_topic, 2.5, "title")

        title_text = _normalize_for_match(book.title_with_subtitle())
        subject_text = _normalize_for_match(" ; ".join(book.subjects or []))
        desc_text = _normalize_for_match(book.description or "")

        for concept, pattern in _CONCEPT_PATTERNS:
            multiword = " " in concept
            score = 0.0
            if pattern.search(title_text):
                score += 3.0
            if pattern.search(subject_text):
                score += 2.0
            if score == 0.0 and pattern.search(desc_text):
                score += 1.0
            if score:
                # Single-word concepts ("Programming", "Statistics") are broad;
                # specific phrases make better playlist topics.
                if not multiword:
                    score *= 0.6
                add(concept, score + (0.2 if multiword else 0.0), "concept")

    # Rank candidates, then drop any that are broader duplicates of a pick.
    ranked = sorted(candidates.values(), key=lambda c: (-c["score"], c["name"].lower()))
    picked: list[dict] = []
    picked_tokens: list[set[str]] = []
    for cand in ranked:
        toks = topic_tokens(cand["name"])
        if not toks:
            continue
        if any(toks <= existing for existing in picked_tokens):
            # Broader or equal duplicate of something already picked.
            continue
        if any(len(existing) >= 2 and existing < toks for existing in picked_tokens):
            # More specific wording of an already picked multi-word topic,
            # e.g. "Linear Algebra Done Right" after "Linear Algebra".
            continue
        picked.append(cand)
        picked_tokens.append(toks)
        if len(picked) >= max_topics:
            break

    # Fallback: never return an empty plan when we have at least one book title.
    if not picked:
        for book in books:
            fallback = topic_from_title(book.title) or (book.title or "").strip()
            if fallback:
                picked.append({"name": fallback, "score": 1.0, "sources": {"title"}})
                break
        if not picked:
            picked.append({"name": "Independent Study", "score": 1.0, "sources": {"fallback"}})

    topics: list[Topic] = []
    for idx, cand in enumerate(picked):
        sources = cand.get("sources") or set()
        source = "title" if "title" in sources else next(iter(sources), "")
        topics.append(
            Topic(
                name=cand["name"],
                queries=build_queries(cand["name"], queries_per_topic),
                weight=round(max(0.3, 1.0 - 0.08 * idx), 2),
                source=source,
            )
        )
    return topics


def topic_names(topics: Iterable[Topic]) -> list[str]:
    return [t.name for t in topics]


def plan_summary(topics: Sequence[Topic]) -> str:
    """One-line summary used in playlist descriptions and logs."""
    return ", ".join(t.name for t in topics) if topics else "—"
