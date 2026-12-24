"""Score candidate videos and choose a balanced, high-quality playlist.

Scoring blends:

* **topic relevance** - how many topic words appear in the video title /
  description (with prefix matching so "algorithmic" matches "algorithm"),
* **educational signals** - words like "lecture", "explained", "full course",
* **penalties** - clickbait / entertainment wording ("reaction", "prank", ...),
* **popularity & freshness** - mild boosts for well-watched, recent uploads.

Selection is round-robin across topics so every topic gets its best video
before any topic gets a second one, which keeps playlists covering the whole
book rather than one chapter.
"""

from __future__ import annotations

import math
import re
from collections import Counter
from typing import Iterable, Mapping, Optional, Sequence

from .models import Topic, Video
from .topics import topic_tokens

EDU_SIGNALS: tuple[str, ...] = (
    "lecture", "course", "explained", "tutorial", "lesson", "crash course",
    "university", "professor", "introduction", "intro to", "fundamentals",
    "basics", "chapter", "full course", "masterclass", "overview", "theory",
    "review", "exam", "walkthrough", "beginner", "learn", "understanding",
    "principles", "concepts", "academy", "class", "study",
)

#: Wording that signals entertainment content. Deliberately excludes words that
#: are legitimate in academic titles ("reaction", "challenge", "drama", ...).
JUNK_SIGNALS: tuple[str, ...] = (
    "prank", "pranks", "vlog", "unboxing", "shopping", "meme", "compilation",
    "tiktok", "trailer", "gameplay", "fortnite", "music video", "lyrics",
    "parody", "fails", "shorts", "gossip", "mukbang", "asmr", "tier list",
    "podcast clip",
)


def _contains_phrase(haystack_low: str, phrase: str) -> bool:
    """Whole-word/phrase match (so 'course' does not match 'discourse')."""
    return re.search(r"(?<![a-z0-9])" + re.escape(phrase) + r"(?![a-z0-9])", haystack_low) is not None


def _tokens_match(a: str, b: str) -> bool:
    if a == b:
        return True
    if len(a) >= 4 and len(b) >= 4 and (a.startswith(b) or b.startswith(a)):
        return True
    return False


def _matched_tokens(tokens: set[str], targets: set[str]) -> set[str]:
    """Tokens from ``tokens`` that equal or prefix-match any target token."""
    if not tokens or not targets:
        return set()
    return {t for t in tokens if any(_tokens_match(t, target) for target in targets)}


def score_video(
    video: Video,
    topic_name: str,
    extra_terms: Sequence[str] = (),
) -> tuple[float, str]:
    """Return ``(score, reason)`` for a video against a topic."""
    topic_toks = topic_tokens(topic_name)
    extra_toks: set[str] = set()
    for term in extra_terms or ():
        extra_toks |= topic_tokens(term)
    targets = topic_toks | extra_toks
    if not targets:
        return 0.0, "empty topic"

    title_low = str(video.title or "").lower()
    desc_low = str(video.description or "").lower()
    title_toks = topic_tokens(title_low)
    desc_toks = topic_tokens(desc_low)

    core = topic_toks or targets
    title_hits = _matched_tokens(title_toks, targets)
    desc_hits = _matched_tokens(desc_toks, targets)

    reasons: list[str] = []
    score = 0.0

    # --- relevance ---------------------------------------------------------
    core_title = _matched_tokens(title_toks, core)
    rel_title = len(core_title) / len(core)
    score += 3.0 * rel_title
    if rel_title:
        reasons.append(f"{int(round(rel_title * 100))}% topic words in title")

    phrase = " ".join(str(topic_name or "").lower().split())
    if phrase and _contains_phrase(title_low, phrase):
        score += 1.5
        reasons.append("exact topic phrase in title")
    elif rel_title >= 0.999 and len(core) >= 2:
        score += 0.5
        reasons.append("all topic words in title")

    if extra_toks:
        extra_hits = title_hits - core_title
        if extra_hits:
            score += 0.4 * min(2, len(extra_hits))
            reasons.append("matches book terms")

    core_desc = _matched_tokens(desc_toks, core)
    if core_desc:
        score += 0.6 * len(core_desc) / len(core)
        reasons.append("topic in description")

    # --- educational signals ----------------------------------------------
    edu_title = sum(1 for sig in EDU_SIGNALS if _contains_phrase(title_low, sig))
    edu_desc = sum(1 for sig in EDU_SIGNALS if sig in desc_low)
    if edu_title:
        score += min(3, edu_title) * 0.45
        reasons.append("educational wording")
    if edu_desc:
        score += min(2, edu_desc) * 0.15

    # --- penalties ---------------------------------------------------------
    junk_hits = [sig for sig in JUNK_SIGNALS if _contains_phrase(title_low, sig)]
    if junk_hits:
        # Entertainment wording outweighs any relevance/views bonus.
        score -= 5.0 * min(2, len(junk_hits))
        reasons.append(f"off-topic wording: {junk_hits[0]}")

    if not core_title and not core_desc:
        if not title_hits and not desc_hits:
            score -= 1.5
            reasons.append("no topic terms found")
        else:
            reasons.append("weak topic match")

    # --- popularity / freshness -------------------------------------------
    if video.view_count > 0:
        score += min(1.0, math.log10(video.view_count + 1) * 0.16)
    if video.age_days is not None and 0 <= video.age_days <= 730:
        score += 0.2
        reasons.append("recent")

    return round(score, 3), "; ".join(reasons) or "no signals"


def score_video_value(video: Video, topic_name: str, extra_terms: Sequence[str] = ()) -> float:
    """Convenience wrapper returning only the numeric score."""
    return score_video(video, topic_name, extra_terms)[0]


def filter_candidates(
    candidates: Sequence[Video],
    topic_name: str,
    *,
    exclude_ids: Iterable[str] = (),
    min_duration: int = 180,
    max_duration: int = 0,
    min_score: float = 1.0,
    extra_terms: Sequence[str] = (),
) -> list[Video]:
    """Score candidates for one topic and return the acceptable ones, best first."""
    excluded = set(exclude_ids)
    scored: list[tuple[Video, float]] = []
    for video in candidates:
        if not video.video_id or video.video_id in excluded:
            continue
        if video.duration <= 0:  # live / upcoming / unknown
            continue
        if min_duration and video.duration < min_duration:
            continue
        if max_duration and video.duration > max_duration:
            continue
        score, reason = score_video(video, topic_name, extra_terms)
        if score < min_score:
            continue
        video.score = score
        video.reason = reason
        scored.append((video, score))
    scored.sort(key=lambda pair: (-pair[1], -pair[0].view_count, pair[0].title))
    return [video for video, _ in scored]


def select_videos(
    candidates_by_topic: Mapping[str, Sequence[Video]],
    topics: Sequence[Topic],
    *,
    per_topic: int = 2,
    max_total: int = 25,
    max_per_channel: int = 2,
    min_duration: int = 180,
    max_duration: int = 0,
    exclude_ids: Iterable[str] = (),
    min_score: float = 1.0,
    existing_channel_counts: Optional[Mapping[str, int]] = None,
    extra_terms: Sequence[str] = (),
) -> list[Video]:
    """Pick a round-robin, channel-diverse selection of videos across topics.

    ``candidates_by_topic`` maps topic name -> raw candidate videos (as found
    by the scraper). Already-present videos (``exclude_ids``) are ignored.
    """
    per_topic = max(1, int(per_topic))
    max_total = max(0, int(max_total))
    if max_total == 0 or not topics:
        return []

    excluded = set(exclude_ids)
    channel_counts: Counter[str] = Counter(
        {str(k).strip().lower(): int(v) for k, v in (existing_channel_counts or {}).items() if str(k).strip()}
    )
    channel_cap = int(max_per_channel or 0)

    queues: dict[str, list[Video]] = {}
    for topic in topics:
        raw = list(candidates_by_topic.get(topic.name) or [])
        queues[topic.name] = filter_candidates(
            raw,
            topic.name,
            exclude_ids=excluded,
            min_duration=min_duration,
            max_duration=max_duration,
            min_score=min_score,
            extra_terms=extra_terms,
        )

    selected: list[Video] = []
    picked_ids: set[str] = set(excluded)
    picked_counts: dict[str, int] = {t.name: 0 for t in topics}

    while len(selected) < max_total:
        progressed = False
        for topic in topics:
            if len(selected) >= max_total:
                break
            if picked_counts[topic.name] >= per_topic:
                continue
            queue = queues[topic.name]
            while queue:
                video = queue.pop(0)
                if video.video_id in picked_ids:
                    continue
                channel_key = (video.channel or "").strip().lower()
                if channel_cap and channel_key and channel_counts[channel_key] >= channel_cap:
                    continue
                video.topic = topic.name
                picked_ids.add(video.video_id)
                picked_counts[topic.name] += 1
                if channel_key:
                    channel_counts[channel_key] += 1
                selected.append(video)
                progressed = True
                break
        if not progressed:
            break

    return selected


def selection_report(selected: Sequence[Video], topics: Sequence[Topic]) -> str:
    """Short human-readable summary of a selection (used in logs)."""
    if not selected:
        return "No videos selected."
    counts = Counter(v.topic for v in selected)
    parts = [f"{t.name}: {counts.get(t.name, 0)}" for t in topics]
    channels = len({v.channel for v in selected if v.channel})
    return f"{len(selected)} videos across {channels} channels — " + ", ".join(parts)
