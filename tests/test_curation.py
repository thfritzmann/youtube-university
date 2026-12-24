import unittest

from youtube_university.curation import (
    filter_candidates,
    score_video,
    select_videos,
    selection_report,
)
from youtube_university.models import Topic, Video


def mkv(video_id, title, channel="Chan", duration=600, views=10_000, age_days=500.0, description=""):
    return Video(
        video_id=video_id,
        title=title,
        channel=channel,
        duration=duration,
        view_count=views,
        age_days=age_days,
        description=description,
    )


class TestScoring(unittest.TestCase):
    def test_lecture_beats_junk(self):
        good = mkv("g", "Organic Chemistry Lecture 1: Structure and Bonding", views=500_000)
        junk = mkv("j", "Organic Chemistry REACTION prank compilation", views=2_000_000)
        good_score, good_reason = score_video(good, "Organic Chemistry")
        junk_score, junk_reason = score_video(junk, "Organic Chemistry")
        self.assertGreater(good_score, 4.0)
        self.assertLess(junk_score, 1.0)  # below the default acceptance bar
        self.assertIn("exact topic phrase", good_reason)
        self.assertIn("off-topic", junk_reason)

    def test_unrelated_video_is_rejected(self):
        score, _ = score_video(mkv("u", "Cooking Pasta at Home"), "Organic Chemistry")
        self.assertLess(score, 1.0)

    def test_prefix_matching(self):
        lecture = mkv("p", "Lecture 1: Algorithmic Thinking, Peak Finding")
        score, reason = score_video(lecture, "Algorithms")
        self.assertGreater(score, 3.0, reason)
        self.assertIn("topic words in title", reason)

    def test_popularity_and_recency_boosts(self):
        low = score_video(mkv("a", "Calculus Lecture 1", views=10, age_days=2000), "Calculus")[0]
        high = score_video(mkv("b", "Calculus Lecture 1", views=2_000_000, age_days=30), "Calculus")[0]
        self.assertGreater(high, low)

    def test_phrase_match_not_substring(self):
        # "course" must not count as an educational signal inside "discourse"
        a = score_video(mkv("a", "Calculus discourse"), "Calculus")[0]
        b = score_video(mkv("b", "Calculus course"), "Calculus")[0]
        self.assertGreater(b, a)


class TestSelection(unittest.TestCase):
    def setUp(self):
        self.topics = [Topic(name="Organic Chemistry"), Topic(name="Biochemistry")]
        self.candidates = {
            "Organic Chemistry": [
                mkv("oc1", "Organic Chemistry Lecture 1", channel="Chan1", views=200_000),
                mkv("oc2", "Organic Chemistry Lecture 2", channel="Chan2", views=120_000),
                mkv("oc3", "Organic Chemistry Lecture 3", channel="Chan1", views=90_000),
            ],
            "Biochemistry": [
                mkv("bio1", "Biochemistry Lecture 1", channel="Chan3", views=150_000),
                mkv("bio2", "Biochemistry Lecture 2", channel="Chan4", views=80_000),
            ],
        }

    def test_round_robin_coverage(self):
        picked = select_videos(self.candidates, self.topics, per_topic=2, max_total=10, max_per_channel=2)
        self.assertEqual([v.video_id for v in picked], ["oc1", "bio1", "oc2", "bio2"])
        self.assertEqual([v.topic for v in picked], ["Organic Chemistry", "Biochemistry"] * 2)
        # every topic gets its best video before any topic gets a second one
        self.assertEqual(picked[0].topic, "Organic Chemistry")
        self.assertEqual(picked[1].topic, "Biochemistry")

    def test_max_total_caps(self):
        picked = select_videos(self.candidates, self.topics, per_topic=3, max_total=3, max_per_channel=5)
        self.assertEqual(len(picked), 3)
        self.assertEqual([v.video_id for v in picked], ["oc1", "bio1", "oc2"])

    def test_channel_cap_from_existing(self):
        picked = select_videos(
            self.candidates, self.topics, per_topic=2, max_total=10, max_per_channel=2,
            existing_channel_counts={"chan1": 2},
        )
        ids = [v.video_id for v in picked]
        self.assertNotIn("oc1", ids)
        self.assertNotIn("oc3", ids)
        self.assertEqual(ids, ["oc2", "bio1", "bio2"])

    def test_channel_cap_enforced_within_selection(self):
        picked = select_videos(self.candidates, self.topics, per_topic=3, max_total=10, max_per_channel=1)
        channels = [v.channel for v in picked]
        self.assertEqual(len(channels), len(set(channels)))
        self.assertNotIn("oc3", [v.video_id for v in picked])

    def test_exclude_ids(self):
        picked = select_videos(self.candidates, self.topics, per_topic=1, max_total=10, exclude_ids=["oc1", "bio1"])
        self.assertEqual([v.video_id for v in picked], ["oc2", "bio2"])

    def test_min_duration_and_score_filters(self):
        candidates = {
            "Organic Chemistry": [
                mkv("short", "Organic Chemistry Lecture (shorts)", duration=45),
                mkv("junk", "Organic Chemistry prank", duration=900),
                mkv("good", "Organic Chemistry Lecture 9", duration=900),
                mkv("live", "Organic Chemistry Live", duration=0),
            ]
        }
        picked = select_videos(candidates, [self.topics[0]], per_topic=5, max_total=5, min_duration=180)
        self.assertEqual([v.video_id for v in picked], ["good"])

    def test_empty_and_zero_total(self):
        self.assertEqual(select_videos({}, self.topics, per_topic=2, max_total=5), [])
        self.assertEqual(select_videos(self.candidates, self.topics, max_total=0), [])
        self.assertEqual(select_videos(self.candidates, [], max_total=5), [])

    def test_filter_candidates_sorted_and_annotated(self):
        raw = self.candidates["Organic Chemistry"]
        filtered = filter_candidates(raw, "Organic Chemistry", min_duration=180)
        self.assertEqual(filtered[0].video_id, "oc1")
        self.assertTrue(all(v.score >= 1.0 and v.reason for v in filtered))

    def test_report(self):
        picked = select_videos(self.candidates, self.topics, per_topic=1, max_total=10)
        report = selection_report(picked, self.topics)
        self.assertIn("2 videos", report)
        self.assertIn("Organic Chemistry: 1", report)


if __name__ == "__main__":
    unittest.main()
