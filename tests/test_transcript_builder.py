from __future__ import annotations

import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

from app.transcription.transcriber import _is_likely_hallucination
from app.transcription.transcript_builder import (
    build_transcript_filename,
    build_transcript_markdown,
    flatten_segments,
    merge_consecutive_turns,
    slugify_meeting_name,
    write_transcript_files,
)


class TranscriptBuilderTests(unittest.TestCase):
    def test_slugify_and_filename_handles_german_umlauts(self) -> None:
        self.assertEqual(slugify_meeting_name("Übersicht & Pläne für Größe"), "uebersicht-plaene-fuer-groesse")
        dt = datetime(2026, 12, 14, 18, 30, tzinfo=timezone.utc)  # 19:30 CET
        filename = build_transcript_filename("Brainstorming: Produkt-Launch", dt, timezone_name="Europe/Berlin")
        self.assertEqual(filename, "2026-12-14_brainstorming-produkt-launch.md")

    def test_merges_consecutive_same_speaker_turns_in_chronological_order(self) -> None:
        transcript = [
            {
                "user_id": 1,
                "speaker_name": "Alex",
                "segments": [
                    {"start": 1.0, "end": 3.0, "text": "Hallo zusammen,"},
                    {"start": 3.5, "end": 6.0, "text": "lass uns loslegen."},
                    {"start": 20.0, "end": 23.0, "text": "Klingt super!"},
                ],
            },
            {
                "user_id": 2,
                "speaker_name": "Lukas",
                "segments": [
                    {"start": 8.0, "end": 12.0, "text": "Ich habe drei Ideen mitgebracht."},
                ],
            },
        ]
        turns = merge_consecutive_turns(flatten_segments(transcript))
        self.assertEqual(len(turns), 3)
        self.assertEqual(turns[0]["speaker_name"], "Alex")
        self.assertEqual(turns[0]["text"], "Hallo zusammen, lass uns loslegen.")
        self.assertEqual(turns[1]["speaker_name"], "Lukas")
        self.assertEqual(turns[2]["speaker_name"], "Alex")
        self.assertEqual(turns[2]["text"], "Klingt super!")

    def test_builds_clean_markdown_with_metadata_and_writes_named_file(self) -> None:
        transcript = [
            {
                "user_id": 1,
                "speaker_name": "Alex",
                "segments": [{"start": 4.0, "end": 9.0, "text": "Wir starten heute mit dem Prototyp."}],
            }
        ]
        started = datetime(2026, 12, 14, 18, 0, tzinfo=timezone.utc)
        ended = datetime(2026, 12, 14, 18, 42, tzinfo=timezone.utc)
        info = {
            "meeting_name": "Produkt Brainstorming",
            "voice_channel_name": "Brainstorming & Meetings",
            "started_at": started,
            "ended_at": ended,
        }
        with tempfile.TemporaryDirectory() as tmp:
            md_path = write_transcript_files(
                transcript,
                Path(tmp),
                meeting_info=info,
                timezone_name="Europe/Berlin",
            )
            self.assertEqual(md_path.name, "2026-12-14_produkt-brainstorming.md")
            content = md_path.read_text(encoding="utf-8")
            self.assertIn("# Produkt Brainstorming", content)
            self.assertIn("2026-12-14 19:00–19:42 CET", content)
            self.assertIn("42m 00s", content)
            self.assertIn("Brainstorming & Meetings", content)
            self.assertIn("Alex", content)
            self.assertIn("**[00:04] Alex:** Wir starten heute mit dem Prototyp.", content)
            self.assertTrue((Path(tmp) / "transcript_raw.json").exists())

    def test_empty_markdown_message(self) -> None:
        md = build_transcript_markdown([], meeting_info={"meeting_name": "Leeres Meeting"})
        self.assertIn("# Leeres Meeting", md)
        self.assertIn("Es wurde keine Sprache erkannt", md)

    def test_hallucination_filter_catches_phantom_subtitles_only(self) -> None:
        self.assertTrue(
            _is_likely_hallucination(
                "Untertitel der Amara.org-Community",
                no_speech_prob=0.5,
                duration=1.0,
            )
        )
        self.assertTrue(
            _is_likely_hallucination("Irgendetwas", no_speech_prob=0.92, duration=2.0)
        )
        self.assertFalse(
            _is_likely_hallucination(
                "Lass uns morgen das Deployment machen.",
                no_speech_prob=0.05,
                duration=2.5,
            )
        )


if __name__ == "__main__":
    unittest.main()
