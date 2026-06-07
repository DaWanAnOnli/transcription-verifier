"""Media probing/extraction via ffmpeg, with a 3-step binary resolution ladder.

Resolution order (first hit wins, cached for the process lifetime):

1. ``VERBATIM_FFMPEG`` / ``VERBATIM_FFPROBE`` env paths (offline escape hatch)
2. ``ffmpeg`` / ``ffprobe`` on the system PATH
3. The pip-installed ``static-ffmpeg`` package — downloads ~100 MB of
   binaries on its first call (needs network, one-time)

All subprocess calls pass args as a list (never ``shell=True``) and run
synchronously, so the process has fully exited — and released its file
handles, which matters on Windows — before any subsequent file operation.
"""
from __future__ import annotations

import json
import shutil
import subprocess
import wave
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from . import config
from .errors import MediaError


@dataclass(frozen=True)
class ResolvedBinaries:
    ffmpeg: str
    ffprobe: str
    source: str  # human-readable description of where each binary came from


_resolved: ResolvedBinaries | None = None


def _resolve_one(name: str, override: str | None) -> tuple[str, str] | tuple[None, None]:
    """Resolve a single binary via env override or PATH; (path, source) or (None, None)."""
    if override:
        if not Path(override).exists():
            raise MediaError(
                f"VERBATIM_{name.upper()} is set to '{override}' but no such file exists"
            )
        return override, "env override"
    found = shutil.which(name)
    if found:
        return found, "system PATH"
    return None, None


def resolve_binaries(refresh: bool = False) -> ResolvedBinaries:
    """Run the resolution ladder; raises MediaError when nothing resolves."""
    global _resolved
    if _resolved is not None and not refresh:
        return _resolved

    ffmpeg, ffmpeg_src = _resolve_one("ffmpeg", config.ffmpeg_override())
    ffprobe, ffprobe_src = _resolve_one("ffprobe", config.ffprobe_override())

    if ffmpeg is None or ffprobe is None:
        try:
            from static_ffmpeg import run as static_run

            s_ffmpeg, s_ffprobe = static_run.get_or_fetch_platform_executables_else_raise()
        except Exception as exc:
            raise MediaError(
                "ffmpeg/ffprobe could not be resolved: no VERBATIM_FFMPEG/VERBATIM_FFPROBE "
                "override, nothing on the system PATH, and the static-ffmpeg download "
                f"failed ({exc}). Install ffmpeg, set the env vars, or check your network, "
                "then retry the job."
            ) from exc
        if ffmpeg is None:
            ffmpeg, ffmpeg_src = str(s_ffmpeg), "static-ffmpeg"
        if ffprobe is None:
            ffprobe, ffprobe_src = str(s_ffprobe), "static-ffmpeg"

    source = (
        f"ffmpeg: {ffmpeg_src}"
        if ffmpeg_src == ffprobe_src
        else f"ffmpeg: {ffmpeg_src}, ffprobe: {ffprobe_src}"
    )
    _resolved = ResolvedBinaries(ffmpeg=ffmpeg, ffprobe=ffprobe, source=source)
    return _resolved


def prewarm(verbose: bool = False) -> tuple[bool, str, str]:
    """Resolve binaries once (e.g. at launch); returns ``(ok, source, detail)``.

    Never raises — on failure the server still starts and jobs fail to a
    clear error state with a Retry option.
    """
    try:
        resolved = resolve_binaries()
        if verbose:
            print(f"[verbatim] ffmpeg resolved ({resolved.source}): {resolved.ffmpeg}")
        return True, resolved.source, resolved.ffmpeg
    except MediaError as exc:
        if verbose:
            print(f"[verbatim] WARNING: {exc}")
            print(
                "[verbatim] The server will start, but media processing will fail "
                "until ffmpeg is available."
            )
        return False, "unresolved", str(exc)


def _run(cmd: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")


class MediaBackend(Protocol):
    def probe(self, media_path: Path) -> int:
        """Return duration in ms; raise MediaError (incl. 'no audio stream')."""
        ...

    def extract_audio(self, media_path: Path, out_dir: Path) -> tuple[Path, str]:
        """Extract a browser-friendly audio track; return (path, mime)."""
        ...


class StaticFfmpegBackend:
    """Real backend: ffprobe/ffmpeg resolved through the ladder."""

    def probe(self, media_path: Path) -> int:
        binaries = resolve_binaries()
        proc = _run(
            [
                binaries.ffprobe,
                "-v", "error",
                "-print_format", "json",
                "-show_format",
                "-show_streams",
                str(media_path),
            ]
        )
        if proc.returncode != 0:
            raise MediaError(f"ffprobe could not read the media file: {_tail(proc.stderr)}")
        try:
            info = json.loads(proc.stdout)
        except json.JSONDecodeError as exc:
            raise MediaError("ffprobe produced unreadable output") from exc

        streams = info.get("streams") or []
        if not any(s.get("codec_type") == "audio" for s in streams):
            raise MediaError("media has no audio stream")

        duration_s = (info.get("format") or {}).get("duration")
        if duration_s is None:
            stream_durations = []
            for s in streams:
                try:
                    stream_durations.append(float(s["duration"]))
                except (KeyError, TypeError, ValueError):
                    continue
            duration_s = max(stream_durations, default=None)
        if duration_s is None:
            raise MediaError("could not determine media duration")
        try:
            duration_ms = int(round(float(duration_s) * 1000))
        except (TypeError, ValueError) as exc:
            raise MediaError("could not determine media duration") from exc
        if duration_ms <= 0:
            raise MediaError("media reports a zero/negative duration")
        return duration_ms

    def extract_audio(self, media_path: Path, out_dir: Path) -> tuple[Path, str]:
        binaries = resolve_binaries()
        out_m4a = out_dir / "audio.m4a"
        proc = _run(
            [
                binaries.ffmpeg, "-y",
                "-i", str(media_path),
                "-vn", "-ac", "1",
                "-c:a", "aac", "-b:a", config.AUDIO_BITRATE,
                "-movflags", "+faststart",
                str(out_m4a),
            ]
        )
        if proc.returncode == 0 and out_m4a.exists() and out_m4a.stat().st_size > 0:
            return out_m4a, "audio/mp4"
        aac_err = _tail(proc.stderr)

        # AAC unavailable in this build (or container refused): fall back to MP3.
        out_mp3 = out_dir / "audio.mp3"
        proc2 = _run(
            [
                binaries.ffmpeg, "-y",
                "-i", str(media_path),
                "-vn", "-ac", "1",
                "-c:a", "libmp3lame", "-b:a", config.AUDIO_BITRATE,
                str(out_mp3),
            ]
        )
        if proc2.returncode == 0 and out_mp3.exists() and out_mp3.stat().st_size > 0:
            out_m4a.unlink(missing_ok=True)  # remove any zero-byte AAC leftover
            return out_mp3, "audio/mpeg"

        raise MediaError(
            f"audio extraction failed (aac: {aac_err or 'n/a'}; mp3: {_tail(proc2.stderr) or 'n/a'})"
        )


class FakeBackend:
    """Deterministic no-ffmpeg backend for tests (``VERBATIM_FAKE_MEDIA=1``).

    - content starting with ``FAKE:NOAUDIO`` simulates media without an audio stream
    - content starting with ``FAKE:BROKEN`` simulates an unreadable file
    - WAV bytes are probed for their real duration via the stdlib
    - anything else gets a fixed 60s duration
    - "extraction" copies the input bytes verbatim
    """

    DEFAULT_DURATION_MS = 60_000

    def probe(self, media_path: Path) -> int:
        with open(media_path, "rb") as f:
            head = f.read(16)
        if head.startswith(b"FAKE:NOAUDIO"):
            raise MediaError("media has no audio stream")
        if head.startswith(b"FAKE:BROKEN"):
            raise MediaError("ffprobe could not read the media file: simulated failure")
        try:
            with wave.open(str(media_path), "rb") as w:
                frames, rate = w.getnframes(), w.getframerate()
            if rate > 0:
                return max(int(round(frames * 1000 / rate)), 1)
        except Exception:
            pass
        return self.DEFAULT_DURATION_MS

    def extract_audio(self, media_path: Path, out_dir: Path) -> tuple[Path, str]:
        out = out_dir / "audio.m4a"
        shutil.copyfile(media_path, out)
        return out, "audio/mp4"


def get_backend() -> MediaBackend:
    return FakeBackend() if config.fake_media() else StaticFfmpegBackend()


def _tail(text: str | None, limit: int = 400) -> str:
    text = (text or "").strip()
    return text[-limit:] if len(text) > limit else text
