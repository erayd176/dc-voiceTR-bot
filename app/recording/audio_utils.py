from __future__ import annotations

import time
from pathlib import Path


def cleanup_expired_raw_audio(sessions_dir: Path, delete_after_days: int) -> int:
    if delete_after_days <= 0 or not sessions_dir.exists():
        return 0

    cutoff = time.time() - (delete_after_days * 24 * 60 * 60)
    deleted = 0
    for wav_file in sessions_dir.rglob("speaker_*.wav"):
        try:
            if wav_file.stat().st_mtime < cutoff:
                wav_file.unlink()
                deleted += 1
        except FileNotFoundError:
            continue
    return deleted
