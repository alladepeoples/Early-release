#!/usr/bin/env python3
"""
audiobook_split.py  (MediaForge edition)

Splits audiobook files into per-chapter MP3 files, preserving cover art
and metadata. Falls back to silence-detection or fixed-interval splits
when no embedded chapters are found.

New in MediaForge edition:
  • ABSPLIT_CHAPTER_PREFIX   — custom chapter filename prefix
  • ABSPLIT_SILENCE_THRESH   — silence detection threshold (dB)
  • ABSPLIT_SILENCE_DURATION — minimum silence length to split on (seconds)
  • ABSPLIT_ID3_MODE         — 'keep' existing tags or 'write' new ones if absent
  • ABSPLIT_DELETE_ORIGINAL  — delete source file after all chunks verified
  • ABSPLIT_RECURSIVE        — scan subfolders (default: on)
  • Book title auto-detected from ID3 tags before falling back to filename
  • Chapter count summary printed on completion

Supported formats: m4b, mp3, flac, ogg, opus, aac, wma, wav, m4a, mp4

Requirements (Termux):
    pkg install ffmpeg

Environment variables (set by MediaForge TUI or manually):
    ABSPLIT_INPUT            Source file or folder
    ABSPLIT_OUT_ROOT         Output root folder
    ABSPLIT_TARGET_KBPS      Output bitrate in kbps  (default: 64)
    ABSPLIT_CHAPTER_PREFIX   Prefix for chapter filenames (default: "Chapter")
    ABSPLIT_SILENCE_THRESH   Silence dB threshold    (default: -40)
    ABSPLIT_SILENCE_DURATION Min silence seconds     (default: 2.0)
    ABSPLIT_ID3_MODE         'keep' or 'write'       (default: keep)
    ABSPLIT_DELETE_ORIGINAL  '1' to delete source after verify (default: 0)
    ABSPLIT_RECURSIVE        '1' to scan subfolders  (default: 1)
    ABSPLIT_MIN_CHAPTER_MIN  Min chapter length in minutes for silence detection;
                             shorter segments are merged into the next one
                             (default: 10 — ignored for embedded chapters)
"""

import argparse
import hashlib
import hmac
import json
import os
import re
import shutil
import signal
from mf_deps import ensure_pkg
import subprocess
import sys
import tempfile
import time
from pathlib import Path


# ── Config ─────────────────────────────────────────────────────────────────────

DEFAULT_INPUT    = Path(os.environ.get("ABSPLIT_INPUT",
                        "/storage/emulated/0/termux/audiobooks/"))
DEFAULT_OUT_ROOT = Path(os.environ.get("ABSPLIT_OUT_ROOT",
                        "/storage/emulated/0/termux/completed/audiobooks/"))
DEFAULT_OUT_SUBDIR = "_split"

TARGET_KBPS        = int(os.environ.get("ABSPLIT_TARGET_KBPS", "32"))
CHANNELS = os.environ.get("ABSPLIT_CHANNELS", "source").lower()
def _audio_extra():
    a = []
    if CHANNELS == "mono": a += ["-ac", "1"]
    elif CHANNELS == "stereo": a += ["-ac", "2"]
    if TARGET_KBPS < 32: a += ["-ar", "22050"]
    return a

FALLBACK_INTERVAL  = 30       # minutes
MAX_CHAPTER_MIN    = 45       # cap: sub-split chapters longer than this
MIN_CHAPTER_MIN    = int(os.environ.get("ABSPLIT_MIN_CHAPTER_MIN", "10"))  # silence-detection only

# ── New MediaForge options ──────────────────────────────────────────────────────
CHAPTER_PREFIX    = os.environ.get("ABSPLIT_CHAPTER_PREFIX",   "Chapter")
SILENCE_THRESH    = float(os.environ.get("ABSPLIT_SILENCE_THRESH",   "-40"))
SILENCE_DURATION  = float(os.environ.get("ABSPLIT_SILENCE_DURATION", "2.0"))
ID3_MODE          = os.environ.get("ABSPLIT_ID3_MODE",          "keep")   # 'keep' | 'write'
def _truthy(val: str) -> bool:
    return val.strip().lower() in ("1", "true", "yes", "on")

DELETE_ORIGINAL   = _truthy(os.environ.get("ABSPLIT_DELETE_ORIGINAL",   "0"))
RECURSIVE         = _truthy(os.environ.get("ABSPLIT_RECURSIVE",         "1"))

FILE_LIST         = os.environ.get("ABSPLIT_FILE_LIST", "").strip()
SHORT_NAME_ENV    = os.environ.get("ABSPLIT_SHORT_NAME", "").strip()
NAME_FORMAT       = os.environ.get("ABSPLIT_NAME_FORMAT", "").strip() or "{num} - {name}"
NAME_SOURCE       = os.environ.get("ABSPLIT_NAME_SOURCE", "tags").strip().lower()
NAME_STYLE        = os.environ.get("ABSPLIT_NAME_STYLE", "plain").strip().lower()

BOOK_IDX, BOOK_N  = 1, 1


def prog(bar, pct, label=""):
    """Machine-readable progress line for the web UI."""
    print(f"##P {bar} {max(0.0, min(100.0, pct)):.1f} {label}", flush=True)


def job_pct(done, total, frac=0.0):
    return ((BOOK_IDX - 1 + (done + frac) / max(total, 1)) / max(BOOK_N, 1)) * 100.0


SUPPORTED_FORMATS = {
    ".m4b", ".mp3", ".flac", ".ogg", ".opus",
    ".aac", ".wma", ".wav", ".m4a", ".mp4",
}

# ── Resume config ───────────────────────────────────────────────────────────────
RESUME_FILENAME = ".audiobook_resume.json"
RESUME_VERSION  = 2


# ── Colours ────────────────────────────────────────────────────────────────────
USE_COLOUR = sys.stdout.isatty()
def _c(code, t): return f"\033[{code}m{t}\033[0m" if USE_COLOUR else t
GREEN   = lambda t: _c("32", t)
YELLOW  = lambda t: _c("33", t)
RED     = lambda t: _c("31", t)
CYAN    = lambda t: _c("36", t)
DIM     = lambda t: _c("2",  t)
BOLD    = lambda t: _c("1",  t)
MAGENTA = lambda t: _c("35", t)


# ── Secure resume state ─────────────────────────────────────────────────────────

def _file_fingerprint(path: Path) -> str:
    stat = path.stat()
    raw  = f"{path.resolve()}|{stat.st_size}|{stat.st_mtime_ns}"
    return hashlib.sha256(raw.encode()).hexdigest()


def _state_mac(data: dict, secret: bytes) -> str:
    payload = json.dumps(data, sort_keys=True, separators=(",", ":")).encode()
    return hmac.new(secret, payload, hashlib.sha256).hexdigest()


def _resume_secret(out_root: Path) -> bytes:
    secret_file = out_root / ".audiobook_resume.key"
    if secret_file.exists():
        return secret_file.read_bytes()
    secret = os.urandom(32)
    out_root.mkdir(parents=True, exist_ok=True)
    secret_file.write_bytes(secret)
    try:
        secret_file.chmod(0o600)
    except OSError:
        pass
    return secret


class ResumeState:
    """Secure, atomic resume state stored as a signed JSON file."""

    def __init__(self, out_root: Path):
        self._path   = out_root / RESUME_FILENAME
        self._secret = _resume_secret(out_root)
        self._dirty  = False
        self._data   = self._load()

    def _load(self) -> dict:
        empty = {"version": RESUME_VERSION, "state": {"books": {}}}
        if not self._path.exists():
            return empty
        try:
            raw = json.loads(self._path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            print(YELLOW("   ⚠ Resume file unreadable — starting fresh."))
            return empty
        if raw.get("version") != RESUME_VERSION:
            print(YELLOW("   ⚠ Resume file version mismatch — starting fresh."))
            return empty
        stored_mac = raw.get("mac", "")
        state_blob = raw.get("state", {})
        expected   = _state_mac(state_blob, self._secret)
        if not hmac.compare_digest(stored_mac, expected):
            print(RED("   ✗ Resume file integrity check FAILED — starting fresh."))
            return empty
        return {"version": RESUME_VERSION, "state": state_blob}

    def save(self) -> None:
        state_blob = self._data["state"]
        mac        = _state_mac(state_blob, self._secret)
        on_disk    = {"version": RESUME_VERSION, "mac": mac, "state": state_blob}
        payload    = json.dumps(on_disk, indent=2, ensure_ascii=False)
        tmp_fd, tmp_path = tempfile.mkstemp(
            dir=self._path.parent, prefix=".resume_tmp_", suffix=".json"
        )
        try:
            os.write(tmp_fd, payload.encode("utf-8"))
            os.fsync(tmp_fd)
            os.close(tmp_fd)
            Path(tmp_path).replace(self._path)
        except OSError as e:
            os.close(tmp_fd)
            Path(tmp_path).unlink(missing_ok=True)
            print(RED(f"   ✗ Could not save resume state: {e}"))
        finally:
            self._dirty = False

    def reset(self) -> None:
        self._data  = {"version": RESUME_VERSION, "state": {"books": {}}}
        self._dirty = True
        self.save()
        print(YELLOW("   Resume state cleared."))

    def _book_key(self, src: Path) -> str:
        return _file_fingerprint(src)

    def _book(self, src: Path) -> dict | None:
        return self._data["state"]["books"].get(self._book_key(src))

    def _ensure_book(self, src: Path, out_dir: Path) -> dict:
        key   = self._book_key(src)
        books = self._data["state"]["books"]
        if key not in books:
            books[key] = {
                "src":              str(src.resolve()),
                "src_fingerprint":  _file_fingerprint(src),
                "out_dir":          str(out_dir.resolve()),
                "completed_chunks": [],
                "failed_chunks":    [],
                "started_at":       time.strftime("%Y-%m-%dT%H:%M:%S"),
                "finished_at":      None,
            }
            self._dirty = True
        return books[key]

    def is_book_done(self, src: Path) -> bool:
        book = self._book(src)
        return bool(book and book.get("finished_at"))

    def source_changed(self, src: Path) -> bool:
        book = self._book(src)
        if not book:
            return False
        return book["src_fingerprint"] != _file_fingerprint(src)

    def completed_chunks(self, src: Path) -> set:
        book = self._book(src)
        return set(book["completed_chunks"]) if book else set()

    def is_chunk_done(self, src: Path, chunk_name: str, out_dir: Path) -> bool:
        dst = out_dir / chunk_name
        if chunk_name in self.completed_chunks(src) and dst.exists():
            return True
        if dst.exists() and dst.stat().st_size > 0:
            self.mark_chunk_done(src, chunk_name, out_dir)
            return True
        return False

    def scan_existing_chunks(self, src: Path, out_dir: Path,
                             expected_names: list[str]) -> int:
        if not out_dir.is_dir():
            return 0
        expected  = set(expected_names)
        recovered = 0
        for f in out_dir.iterdir():
            if (f.is_file() and f.suffix.lower() == ".mp3"
                    and f.name in expected
                    and f.stat().st_size > 0
                    and f.name not in self.completed_chunks(src)):
                self.mark_chunk_done(src, f.name, out_dir)
                recovered += 1
        return recovered

    def mark_chunk_done(self, src: Path, chunk_name: str, out_dir: Path) -> None:
        book = self._ensure_book(src, out_dir)
        if chunk_name not in book["completed_chunks"]:
            book["completed_chunks"].append(chunk_name)
            self._dirty = True
        self.save()

    def mark_chunk_failed(self, src: Path, chunk_name: str, out_dir: Path,
                          error: str) -> None:
        book = self._ensure_book(src, out_dir)
        book["failed_chunks"].append({
            "name":  chunk_name,
            "error": error,
            "ts":    time.strftime("%Y-%m-%dT%H:%M:%S"),
        })
        self._dirty = True
        self.save()

    def mark_book_done(self, src: Path, out_dir: Path) -> None:
        book = self._ensure_book(src, out_dir)
        book["finished_at"] = time.strftime("%Y-%m-%dT%H:%M:%S")
        self._dirty = True
        self.save()

    def stats(self, src: Path) -> tuple[int, int]:
        book = self._book(src)
        if not book:
            return 0, 0
        return len(book["completed_chunks"]), len(book["failed_chunks"])


# ── ffprobe helpers ────────────────────────────────────────────────────────────

def probe_full(path: Path) -> dict | None:
    cmd = [
        "ffprobe", "-v", "quiet",
        "-print_format", "json",
        "-show_chapters",
        "-show_streams",
        "-show_format",
        str(path),
    ]
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
        return json.loads(r.stdout) if r.returncode == 0 else None
    except Exception:
        return None


def get_duration_seconds(info: dict) -> float | None:
    dur = info.get("format", {}).get("duration")
    if dur:
        return float(dur)
    for s in info.get("streams", []):
        if s.get("codec_type") == "audio" and s.get("duration"):
            return float(s["duration"])
    return None


def get_chapters(info: dict) -> list[dict]:
    chapters = []
    for i, ch in enumerate(info.get("chapters", [])):
        start = float(ch.get("start_time", 0))
        end   = float(ch.get("end_time",   0))
        if end - start < 1.0:
            continue
        tags  = ch.get("tags", {})
        title = (
            tags.get("title") or tags.get("TITLE") or tags.get("name") or ""
        ).strip()
        chapters.append({"index": i, "start": start, "end": end, "title": title})
    return chapters


def get_global_tags(info: dict) -> dict:
    return info.get("format", {}).get("tags", {})


def get_book_title_from_tags(info: dict, src: Path) -> str:
    if NAME_SOURCE == "filename":
        return src.stem
    """
    Auto-detect book title: ID3 album tag first, then ID3 title tag,
    then fall back to the source filename stem.
    """
    tags = get_global_tags(info)
    title = (
        tags.get("album") or tags.get("ALBUM")
        or tags.get("title") or tags.get("TITLE")
        or ""
    ).strip()
    return title if title else src.stem


def make_fallback_chapters(duration: float, interval_minutes: int) -> list[dict]:
    interval = interval_minutes * 60.0
    chapters, start, idx = [], 0.0, 0
    while start < duration:
        end = min(start + interval, duration)
        chapters.append({"index": idx, "start": start, "end": end, "title": ""})
        start = end
        idx  += 1
    return chapters


def cap_chapters(chapters: list[dict], max_minutes: int) -> list[dict]:
    if max_minutes <= 0:
        return chapters
    max_sec = max_minutes * 60.0
    capped  = []
    for ch in chapters:
        dur = ch["end"] - ch["start"]
        if dur <= max_sec:
            capped.append(dict(ch))
            continue
        n        = int(dur / max_sec) + (1 if dur % max_sec > 5 else 0)
        part_dur = dur / n
        base     = ch["title"] or f"Part {ch['index'] + 1}"
        for p in range(n):
            sub_start = ch["start"] + p * part_dur
            sub_end   = min(ch["start"] + (p + 1) * part_dur, ch["end"])
            capped.append({
                "index": 0,
                "start": sub_start,
                "end":   sub_end,
                "title": f"{base} ({p + 1}/{n})",
            })
    for i, ch in enumerate(capped):
        ch["index"] = i
    return capped


def has_cover_art(info: dict) -> bool:
    for s in info.get("streams", []):
        if s.get("codec_type") == "video":
            return True
        if s.get("disposition", {}).get("attached_pic"):
            return True
    return False


# ── Silence-based chapter detection ────────────────────────────────────────────

def detect_silence_chapters(src: Path, duration: float) -> list[dict]:
    """
    Use ffmpeg's silencedetect filter to find split points.
    Returns a list of chapter dicts based on silence gaps.

    Segments shorter than MIN_CHAPTER_MIN are accumulated — the detector
    keeps extending the current chunk across silence boundaries until the
    accumulated duration reaches MIN_CHAPTER_MIN, then commits it.  This
    correctly handles books with many frequent short silences (e.g. between
    sentences or paragraphs) that the old per-segment check missed.
    """
    cmd = [
        "ffmpeg", "-i", str(src),
        "-af", f"silencedetect=noise={SILENCE_THRESH}dB:d={SILENCE_DURATION}",
        "-f", "null", "-",
    ]
    try:
        result = subprocess.run(cmd, capture_output=True, text=True, timeout=300)
        output = result.stderr
    except Exception:
        return []

    # Parse silence_end timestamps — these are the natural split points
    ends = []
    for line in output.splitlines():
        m = re.search(r"silence_end:\s*([\d.]+)", line)
        if m:
            ends.append(float(m.group(1)))

    if not ends:
        return []

    # Build raw boundaries, dropping trivial gaps under 5 seconds
    boundaries = [0.0] + ends + [duration]
    split_points: list[float] = [0.0]
    for i in range(len(boundaries) - 1):
        if boundaries[i + 1] - boundaries[i] >= 5.0:
            split_points.append(boundaries[i + 1])
    if split_points[-1] != duration:
        split_points.append(duration)

    if len(split_points) < 2:
        return []

    # Accumulator merge: walk the split points and keep extending the current
    # chunk until it reaches MIN_CHAPTER_MIN, only then commit it and start
    # a new one.  This handles runs of many consecutive short silences.
    min_sec = MIN_CHAPTER_MIN * 60.0
    merged: list[list[float]] = []
    chunk_start = split_points[0]

    for i in range(1, len(split_points)):
        candidate_end = split_points[i]
        accumulated   = candidate_end - chunk_start
        is_last       = (i == len(split_points) - 1)

        if accumulated >= min_sec or is_last:
            # Commit this chunk
            if merged and is_last and accumulated < min_sec:
                # Final chunk too short — absorb into the previous one
                merged[-1][1] = candidate_end
            else:
                merged.append([chunk_start, candidate_end])
            chunk_start = candidate_end

    chapters = []
    for i, (start, end) in enumerate(merged):
        chapters.append({"index": i, "start": start, "end": end, "title": ""})

    return chapters


# ── Naming helpers ─────────────────────────────────────────────────────────────

def safe_filename(s: str) -> str:
    s = re.sub(r'[\\/*?:"<>|]', "", s)
    s = re.sub(r"\s+", " ", s).strip()
    return s or "untitled"


def fmt_time(seconds: float) -> str:
    h = int(seconds) // 3600
    m = (int(seconds) % 3600) // 60
    return f"{h:02d}h{m:02d}m"


class _SafeDict(dict):
    def __missing__(self, k):
        return ""


def chapter_label(ch: dict, total: int, book_title: str = "",
                  short_name: str = "", slug: bool = True) -> str:
    """Apply the name template. Tokens: num n total name chapter prefix."""
    pad  = len(str(total))
    name = short_name or book_title or CHAPTER_PREFIX
    vals = _SafeDict(
        num=str(ch["index"] + 1).zfill(pad), num3=str(ch["index"] + 1).zfill(3), n=ch["index"] + 1,
        total=total, name=name,
        chapter=(ch.get("title", "") or "").strip() or f"{CHAPTER_PREFIX} {ch['index'] + 1}", prefix=CHAPTER_PREFIX,
    )
    try:
        out = NAME_FORMAT.format_map(vals)
    except Exception:
        out = "{num} - {name}".format_map(vals)
    out = out.strip()
    if slug and NAME_STYLE == "slug":
        out = re.sub(r"[\W_]+", "-", out.lower()).strip("-")
    else:
        out = re.sub(r"(?:\s*[-_]\s*){2,}", " - ", out).strip(" -_")
    return out or vals["num"]


def chapter_filename(ch: dict, total: int, fallback: bool,
                     book_title: str = "", short_name: str = "") -> str:
    pad = len(str(total))
    num = str(ch["index"] + 1).zfill(pad)

    # Label is always: short_name (or book_title) — number leads in filename
    label = short_name if short_name else (book_title if book_title else CHAPTER_PREFIX)

    return safe_filename(chapter_label(ch, total, book_title, short_name)) + ".mp3"


# ── ffmpeg chapter extractor ────────────────────────────────────────────────────

def extract_chapter(
    src: Path,
    dst: Path,
    start: float,
    end: float,
    cover: bool,
    global_tags: dict,
    chapter_title: str,
    track_num: int,
    total_tracks: int,
    verbose: bool,
    book_title: str = "",
) -> tuple[bool, str]:
    dst.parent.mkdir(parents=True, exist_ok=True)

    tmp_fd, tmp_str = tempfile.mkstemp(suffix=".mp3", dir=dst.parent, prefix=".tmp_ab_")
    os.close(tmp_fd)
    tmp = Path(tmp_str)

    cmd = ["ffmpeg", "-y"]
    if not verbose:
        cmd += ["-loglevel", "error"]

    cmd += ["-ss", str(start), "-to", str(end), "-i", str(src)]

    if cover:
        cmd += [
            "-map", "0:a", "-map", "0:v?",
            "-c:v", "copy", "-disposition:v", "attached_pic",
        ]
    else:
        cmd += ["-map", "0:a"]

    cmd += [
        "-c:a", "libmp3lame",
        "-b:a", f"{TARGET_KBPS}k",
        *_audio_extra(),
        "-id3v2_version", "3",
    ]

    if ID3_MODE == "write":
        # Write new tags using book title from ID3/filename + chapter title
        tag_map = {
            "artist":       global_tags.get("artist") or global_tags.get("ARTIST", ""),
            "album_artist": global_tags.get("album_artist") or global_tags.get("ALBUM_ARTIST", ""),
            "album":        book_title or global_tags.get("album") or global_tags.get("ALBUM", ""),
            "date":         global_tags.get("date") or global_tags.get("DATE", ""),
            "genre":        global_tags.get("genre") or global_tags.get("GENRE", "Audiobook"),
            "title":        chapter_title,
            "track":        f"{track_num}/{total_tracks}",
            "comment":      global_tags.get("comment") or global_tags.get("COMMENT", ""),
        }
        for k, v in tag_map.items():
            if v:
                cmd += ["-metadata", f"{k}={v}"]
    else:
        # ID3_MODE == "keep": copy all existing tags, only override title+track
        cmd += ["-map_metadata", "0"]
        cmd += ["-metadata", f"title={chapter_title}"]
        cmd += ["-metadata", f"track={track_num}/{total_tracks}"]
        if book_title:
            cmd += ["-metadata", f"album={book_title}"]

    cmd.append(str(tmp))

    cmd = cmd[:2] + ["-progress", "pipe:1", "-nostats"] + cmd[2:]
    want = max(end - start, 0.001)
    last = -5.0
    proc = None
    try:
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, text=True)
        for ln in proc.stdout:
            if ln.startswith(("out_time_us=", "out_time_ms=")):
                try:
                    pct = float(ln.split("=", 1)[1]) / 1e6 / want * 100.0
                except ValueError:
                    continue
                if pct - last >= 1.0:
                    last = pct
                    prog("sub", pct, chapter_title)
        err = proc.stderr.read()
        proc.wait()
        if verbose and err:
            print(err)
        if proc.returncode != 0:
            lines = (err or "").strip().splitlines()
            tmp.unlink(missing_ok=True)
            return False, lines[-1] if lines else "ffmpeg failed"
        tmp.replace(dst)
        return True, ""
    except BaseException as exc:
        if proc and proc.poll() is None:
            proc.kill()
        tmp.unlink(missing_ok=True)
        if isinstance(exc, Exception):
            return False, str(exc)
        raise


# ── Per-book processor ─────────────────────────────────────────────────────────

def process_book(
    src: Path,
    out_root: Path,
    interval_minutes: int,
    max_chapter_minutes: int,
    dry_run: bool,
    verbose: bool,
    resume: ResumeState,
    short_name: str = "",
) -> tuple[int, int]:
    print(BOLD(f"\n📖  {src.name}"))

    if resume.is_book_done(src):
        print(DIM("   ↷ Already complete — skipping (use --reset-resume to redo)"))
        done, _ = resume.stats(src)
        return done, 0

    if resume.source_changed(src):
        print(YELLOW("   ⚠ Source file changed since last run — progress reset for this book."))

    info = probe_full(src)
    if not info:
        print(RED("   ffprobe failed — skipping"))
        return 0, 0

    duration = get_duration_seconds(info)
    if not duration:
        print(RED("   Could not determine duration — skipping"))
        return 0, 0

    # Auto-detect book title from ID3 tags, fall back to filename
    book_title  = get_book_title_from_tags(info, src)
    global_tags = get_global_tags(info)
    cover       = has_cover_art(info)

    print(DIM(f"   Book title : {book_title}"))
    print(DIM(f"   Duration   : {fmt_time(duration)}"))
    print(DIM(f"   Cover art  : {'yes' if cover else 'no'}"))
    print(DIM(f"   ID3 mode   : {ID3_MODE}"))

    # Chapter detection priority:
    # 1. Embedded chapters
    # 2. Silence detection (if threshold set)
    # 3. Fixed-interval fallback
    chapters = get_chapters(info)
    fallback = False
    method   = "embedded chapters"

    if chapters:
        print(GREEN(f"   ✓ {len(chapters)} embedded chapter(s) detected"))
    else:
        # Try silence detection first
        if SILENCE_THRESH and SILENCE_DURATION > 0:
            print(CYAN("   Attempting silence detection…"))
            chapters = detect_silence_chapters(src, duration)
            if chapters:
                method = f"silence detection ({len(chapters)} splits found)"
                print(GREEN(f"   ✓ {len(chapters)} silence-based chapter(s) detected"))
            else:
                print(YELLOW("   No silence splits found — falling back to fixed interval"))

        if not chapters:
            fallback  = True
            chapters  = make_fallback_chapters(duration, interval_minutes)
            method    = f"fixed interval ({interval_minutes} min)"
            print(YELLOW(f"   ⚠ Splitting into {len(chapters)} × {interval_minutes}-min part(s)"))

    # Cap oversized chapters
    if max_chapter_minutes > 0:
        before   = len(chapters)
        chapters = cap_chapters(chapters, max_chapter_minutes)
        added    = len(chapters) - before
        if added:
            print(CYAN(f"   ✂ {added} chapter(s) sub-split to stay under {max_chapter_minutes}-min cap"
                       f" → {len(chapters)} total"))

    total    = len(chapters)
    folder   = safe_filename(short_name) if short_name else (src.stem + DEFAULT_OUT_SUBDIR)
    out_dir  = out_root / folder
    print(DIM(f"   Output     : {out_dir}"))
    print(DIM(f"   Bitrate    : {TARGET_KBPS}kbps  |  Method: {method}"))

    if out_dir.is_dir():
        for _t in out_dir.glob(".tmp_ab_*.mp3"):
            _t.unlink(missing_ok=True)

    # Filesystem recovery
    _seen = set()
    for _c in chapters:
        _n = chapter_filename(_c, total, fallback, book_title, short_name)
        if _n in _seen:
            _c["title"] = ((_c.get("title") or "") + " " + str(_c["index"] + 1)).strip()
        _seen.add(chapter_filename(_c, total, fallback, book_title, short_name))
    all_names = [chapter_filename(ch, total, fallback, book_title, short_name) for ch in chapters]
    recovered = resume.scan_existing_chunks(src, out_dir, all_names)
    if recovered:
        print(CYAN(f"   ↻ Recovered {recovered} already-split file(s) from disk"))

    prev_done, _ = resume.stats(src)
    if prev_done:
        print(CYAN(f"   ↻ Resuming: {prev_done}/{total} chunk(s) done, {total - prev_done} remaining"))

    if dry_run:
        for ch in chapters:
            fname = chapter_filename(ch, total, fallback, book_title, short_name)
            done_marker = DIM(" [done]") if resume.is_chunk_done(src, fname, out_dir) else ""
            print(DIM(f"     [{str(ch['index']+1).zfill(len(str(total)))}/{total}]"
                      f"  {fmt_time(ch['start'])} → {fmt_time(ch['end'])}"
                      f"  {fname}{done_marker}"))
        return total, 0

    ok = fail = 0

    for ch in chapters:
        fname = chapter_filename(ch, total, fallback, book_title, short_name)
        dst   = out_dir / fname
        # Title tag: "001 - Short Name"
        pad   = len(str(total))
        num   = str(ch["index"] + 1).zfill(pad)
        label = short_name if short_name else (book_title if book_title else CHAPTER_PREFIX)
        title = chapter_label(ch, total, book_title, short_name, slug=False)

        if resume.is_chunk_done(src, fname, out_dir):
            print(f"   [{num}/{total}] {DIM(fname)}  {DIM('↷ skipped')}")
            ok += 1
            prog("main", job_pct(ok + fail, total), f"Book {BOOK_IDX}/{BOOK_N} - chapter {num}/{total} (skipped)")
            continue

        print(f"   [{num}/{total}] {CYAN(fname)}", flush=True)
        prog("sub", 0, title)

        success, err = extract_chapter(
            src=src, dst=dst,
            start=ch["start"], end=ch["end"],
            cover=cover, global_tags=global_tags,
            chapter_title=title,
            track_num=ch["index"] + 1, total_tracks=total,
            verbose=verbose,
            book_title=short_name if short_name else book_title,
        )

        if success:
            ok += 1
            size_kb     = dst.stat().st_size / 1024
            duration_ch = ch["end"] - ch["start"]
            print("      " + GREEN("✓") + DIM(f"  {duration_ch/60:.1f}min  {size_kb:.0f}KB"))
            resume.mark_chunk_done(src, fname, out_dir)
            prog("main", job_pct(ok + fail, total), f"Book {BOOK_IDX}/{BOOK_N} - chapter {num}/{total} done")
        else:
            fail += 1
            print("      " + RED(f"✗  {err}"))
            resume.mark_chunk_failed(src, fname, out_dir, err)

    if fail == 0:
        resume.mark_book_done(src, out_dir)

    # ── Chapter count summary ──────────────────────────────────────────────────
    print(f"\n   {'─'*40}")
    print(f"   📊  Chapter summary for: {BOLD(book_title)}")
    print(f"        Total chapters : {total}")
    print(f"        Completed      : {GREEN(str(ok))}")
    if fail:
        print(f"        Failed         : {RED(str(fail))}")
    print(f"        Detection      : {method}")
    print(f"        Output folder  : {out_dir}")
    print(f"   {'─'*40}")

    # ── Delete original if all chunks verified ─────────────────────────────────
    if DELETE_ORIGINAL and fail == 0:
        try:
            src.unlink()
            print(GREEN(f"   🗑  Original deleted: {src.name}"))
        except OSError as e:
            print(YELLOW(f"   ⚠ Could not delete original: {e}"))

    return ok, fail


# ── Scanner ────────────────────────────────────────────────────────────────────

def collect_books(input_path: Path) -> list[Path]:
    if FILE_LIST:
        try:
            lines = Path(FILE_LIST).read_text(encoding="utf-8").splitlines()
        except OSError:
            lines = []
        picked = [Path(x.strip()) for x in lines if x.strip()]
        return [q for q in picked
                if q.is_file() and q.suffix.lower() in SUPPORTED_FORMATS]
    if input_path.is_file():
        if input_path.suffix.lower() in SUPPORTED_FORMATS:
            return [input_path]
        print(RED(f"Unsupported format: {input_path.suffix}"))
        return []
    if RECURSIVE:
        candidates = input_path.rglob("*")
    else:
        candidates = input_path.glob("*")
    return sorted(
        p for p in candidates
        if p.is_file() and p.suffix.lower() in SUPPORTED_FORMATS
    )


# ── CLI ────────────────────────────────────────────────────────────────────────

def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(
        description="MediaForge — Audiobook Chapter Splitter",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p.add_argument("input", nargs="?", type=Path, default=DEFAULT_INPUT,
                   help=f"Audiobook file or folder (default: {DEFAULT_INPUT})")
    p.add_argument("--out", "-o", type=Path, default=None, metavar="DIR",
                   help=f"Root output folder (default: {DEFAULT_OUT_ROOT})")
    p.add_argument("--interval", "-i", type=int, default=FALLBACK_INTERVAL,
                   metavar="MIN", help=f"Fallback split interval in minutes (default: {FALLBACK_INTERVAL})")
    p.add_argument("--dry-run", "-n", action="store_true",
                   help="Show what would be created without writing files")
    p.add_argument("--verbose", "-v", action="store_true",
                   help="Show full ffmpeg output")
    p.add_argument("--max-chapter", "-m", type=int, default=MAX_CHAPTER_MIN,
                   metavar="MIN", help=f"Sub-split chapters longer than N min (default: {MAX_CHAPTER_MIN}, 0=off)")
    p.add_argument("--min-chapter", type=int, default=MIN_CHAPTER_MIN,
                   metavar="MIN", help=f"Minimum chapter length in minutes for silence detection; "
                                       f"shorter segments are merged (default: {MIN_CHAPTER_MIN}, 0=off)")
    p.add_argument("--reset-resume", action="store_true",
                   help="Clear all saved resume progress")
    return p.parse_args()


# ── Main ───────────────────────────────────────────────────────────────────────

def main() -> None:
    args = parse_args()
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(143))
    input_path: Path = args.input.expanduser().resolve()

    if not input_path.exists():
        print(RED(f"Error: path not found: {input_path}"))
        sys.exit(1)

    if not (ensure_pkg("ffmpeg") and shutil.which("ffprobe")):
        print(RED("Error: ffmpeg/ffprobe missing and auto-install failed. Run: pkg install ffmpeg"))
        sys.exit(1)

    out_root = (args.out.expanduser().resolve() if args.out else DEFAULT_OUT_ROOT)
    out_root.mkdir(parents=True, exist_ok=True)

    # Allow CLI to override the env-var defaults
    global MIN_CHAPTER_MIN, BOOK_IDX, BOOK_N
    MIN_CHAPTER_MIN = args.min_chapter

    resume = ResumeState(out_root)
    if args.reset_resume:
        resume.reset()

    books = collect_books(input_path)
    if not books:
        print(YELLOW("No supported audiobook files found."))
        sys.exit(0)

    print(BOLD("\n🎧  MediaForge — Audiobook Chapter Splitter"))
    print(f"   Input          : {input_path}")
    print(f"   Output         : {out_root}")
    print(f"   Books found    : {len(books)}")
    print(f"   Bitrate        : {TARGET_KBPS}kbps MP3")
    print(f"   Chapter prefix : {CHAPTER_PREFIX}")
    print(f"   Silence thresh : {SILENCE_THRESH}dB  |  Min duration: {SILENCE_DURATION}s")
    print(f"   ID3 mode       : {ID3_MODE}")
    print(f"   Delete original: {'yes' if DELETE_ORIGINAL else 'no'}")
    print(f"   Recursive      : {'yes' if RECURSIVE else 'no'}")
    print(f"   Fallback intv  : {args.interval} min")
    print(f"   Min chapter    : {MIN_CHAPTER_MIN} min (silence-detection only, 0 = off)")
    print(f"   Max chapter    : {args.max_chapter} min (0 = disabled)")
    print(f"   Dry-run        : {'yes' if args.dry_run else 'no'}")

    print(BOLD("\n── Short name setup " + "─" * 29))
    print("   Enter a short folder/album name for each book.")
    print("   Press Enter to use the auto-detected title.\n")

    short_names: dict[Path, str] = {}
    for book in books:
        info = probe_full(book)
        if info:
            auto = get_book_title_from_tags(info, book)
        else:
            auto = book.stem
        raw = (input(f"   {CYAN(book.name)}\n   Short name [{auto}]: ").strip() if sys.stdin.isatty() else "")
        short_names[book] = raw if raw else (SHORT_NAME_ENV if (SHORT_NAME_ENV and len(books) == 1) else auto)
        print()

    total_ok = total_fail = 0

    BOOK_N = len(books)
    for _i, book in enumerate(books, 1):
        BOOK_IDX = _i
        ok, fail = process_book(
            src=book,
            out_root=out_root,
            interval_minutes=args.interval,
            max_chapter_minutes=args.max_chapter,
            dry_run=args.dry_run,
            verbose=args.verbose,
            resume=resume,
            short_name=short_names[book],
        )
        total_ok   += ok
        total_fail += fail
        prog("main", BOOK_IDX / BOOK_N * 100, f"Book {BOOK_IDX}/{BOOK_N} finished")

    print(BOLD("\n── Final Summary " + "─" * 32))
    print(f"  Books processed : {len(books)}")
    print(f"  {GREEN('Chunks OK')}      : {total_ok}")
    if total_fail:
        print(f"  {RED('Failed')}        : {total_fail}")
    print()


if __name__ == "__main__":
    main()
