"""
actions/_spotify_match.py — Pure, import-light Spotify query parsing, candidate scoring,
confidence tiering, and playback verification.

No Qt imports. Lazy-imports rapidfuzz inside scoring functions with difflib fallback.
Multilingual-safe: preserves non-Latin Unicode scripts and falls back to raw input
if normalization empties the string.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field
from typing import Any, Optional

_NOISE_VARIANTS = frozenset(
    {
        "live",
        "remix",
        "acoustic",
        "instrumental",
        "karaoke",
        "cover",
        "sped up",
        "slowed",
        "reverb",
        "unplugged",
        "demo",
        "radio edit",
    }
)

_NUMBER_WORDS = {
    "zero": "0",
    "one": "1",
    "two": "2",
    "three": "3",
    "four": "4",
    "five": "5",
    "six": "6",
    "seven": "7",
    "eight": "8",
    "nine": "9",
    "ten": "10",
}

_BUILTIN_PLAYLISTS = (
    "liked songs",
    "discover weekly",
    "release radar",
    "on repeat",
    "repeat rewind",
)

_DAILY_MIX_RE = re.compile(r"\bdaily\s+mix\s*(\d+)\b", re.IGNORECASE)


def _fuzzy_ratio(a: str, b: str) -> float:
    """Return 0..100 similarity using rapidfuzz (lazy) or difflib fallback."""
    if not a or not b:
        return 0.0
    if a == b:
        return 100.0
    try:
        from rapidfuzz import fuzz

        return float(fuzz.token_sort_ratio(a, b))
    except Exception:
        from difflib import SequenceMatcher

        ta = " ".join(sorted(a.split()))
        tb = " ".join(sorted(b.split()))
        return SequenceMatcher(None, ta, tb).ratio() * 100.0


def norm(text: str) -> str:
    """
    Normalize text for multilingual-safe comparison.
    - NFKC Unicode normalization + lowercase
    - Normalizes feat/ft/featuring, &, and small number words
    - Preserves non-Latin Unicode word characters
    - Falls back to stripped lowercase raw input if normalization empties it
    """
    raw = str(text or "").strip()
    if not raw:
        return ""
    s = unicodedata.normalize("NFKC", raw).lower()
    s = s.replace("&", " and ")
    s = re.sub(r"\b(feat\.?|ft\.?|featuring)\b", "feat", s)
    # Replace Unicode punctuation/symbols with spaces while preserving letters, numbers, and combining marks (e.g. Tamil/Hindi)
    s = "".join(" " if unicodedata.category(ch)[0] in ("P", "S", "Z") else ch for ch in s)
    tokens = []
    for tok in s.split():
        if tok == "_":
            continue
        tokens.append(_NUMBER_WORDS.get(tok, tok))
    out = " ".join(tokens).strip()
    return out if out else raw.lower()


def _strip_parentheticals(text: str) -> str:
    """Remove (...) and [...] suffixes for clean base-title comparison."""
    cleaned = re.sub(r"\s*[\(\[].*?[\)\]]", " ", str(text or ""))
    return re.sub(r"\s+", " ", cleaned).strip()


def _extract_variants(text: str) -> set[str]:
    low = unicodedata.normalize("NFKC", str(text or "")).lower()
    found: set[str] = set()
    for v in _NOISE_VARIANTS:
        if re.search(rf"\b{re.escape(v)}\b", low):
            found.add(v)
    return found


@dataclass
class ParsedQuery:
    raw: str
    track: str
    artist: str = ""
    album: str = ""
    scope: str = "track"  # track | album | playlist | artist
    mine: bool = False
    shuffle: bool = False
    queue: bool = False
    requested_variants: set[str] = field(default_factory=set)
    is_builtin_playlist: bool = False


def parse_query(
    query: str,
    scope: str = "",
    artist: str = "",
    shuffle: bool = False,
    queue: bool = False,
) -> ParsedQuery:
    """Parse a free-text Spotify voice query into structured scope, entity, and modifiers."""
    raw = str(query or "").strip()
    work = raw
    det_scope = (scope or "").strip().lower()
    det_artist = (artist or "").strip()
    det_shuffle = bool(shuffle)
    det_queue = bool(queue)
    det_mine = False
    is_builtin = False

    # Detect queue / shuffle modifiers
    if re.match(r"^(?:queue|add\s+to\s+queue)\s+", work, re.IGNORECASE):
        det_queue = True
        work = re.sub(r"^(?:queue|add\s+to\s+queue)\s+", "", work, flags=re.IGNORECASE).strip()

    if re.match(r"^shuffle\s+", work, re.IGNORECASE):
        det_shuffle = True
        work = re.sub(r"^shuffle\s+", "", work, flags=re.IGNORECASE).strip()

    # Strip leading "play " and trailing "in spotify" / "on spotify"
    work = re.sub(r"^play\s+", "", work, flags=re.IGNORECASE).strip()
    work = re.sub(r"\s+(?:in|on)\s+spotify$", "", work, flags=re.IGNORECASE).strip()

    # Detect personal library cues
    if re.search(r"\bmy\b", work, re.IGNORECASE):
        det_mine = True

    low_work = work.lower()
    for bp in _BUILTIN_PLAYLISTS:
        if bp in low_work:
            det_scope = det_scope or "playlist"
            det_mine = True
            is_builtin = True
            break
    if _DAILY_MIX_RE.search(low_work):
        det_scope = det_scope or "playlist"
        det_mine = True
        is_builtin = True

    # Detect explicit scope words
    if not det_scope:
        if re.search(r"\bplaylist\b", low_work):
            det_scope = "playlist"
        elif re.search(r"\balbum\b", low_work):
            det_scope = "album"
        elif re.search(r"\b(songs\s+by|music\s+by|tracks\s+by|artist)\b", low_work):
            det_scope = "artist"
        else:
            det_scope = "track"

    # Clean scope & ownership filler words from entity query
    cleaned = work
    cleaned = re.sub(r"^(?:the\s+|my\s+)+", "", cleaned, flags=re.IGNORECASE).strip()
    cleaned = re.sub(r"^(?:album|playlist|song|track|artist)\s+", "", cleaned, flags=re.IGNORECASE).strip()
    cleaned = re.sub(r"\s+(?:album|playlist|song|track)$", "", cleaned, flags=re.IGNORECASE).strip() or cleaned
    if det_scope == "artist":
        cleaned = re.sub(r"^(?:songs|music|tracks)\s+by\s+", "", cleaned, flags=re.IGNORECASE).strip()

    # Extract "X by Y" or "X from Y" if artist/album not explicitly supplied
    det_album = ""
    if not det_artist and det_scope in ("track", "album"):
        m_by = re.match(r"^(.+?)\s+\bby\b\s+(.+)$", cleaned, flags=re.IGNORECASE)
        if m_by:
            cleaned = m_by.group(1).strip()
            det_artist = m_by.group(2).strip()
    if det_scope == "track":
        m_from = re.match(r"^(.+?)\s+\bfrom\b\s+(?:the\s+(?:movie|album|film)\s+)?(.+)$", cleaned, flags=re.IGNORECASE)
        if m_from:
            cleaned = m_from.group(1).strip()
            det_album = m_from.group(2).strip()

    if det_scope == "artist" and not det_artist:
        det_artist = cleaned

    variants = _extract_variants(raw)

    return ParsedQuery(
        raw=raw,
        track=cleaned or raw,
        artist=det_artist,
        album=det_album,
        scope=det_scope if det_scope in ("track", "album", "playlist", "artist") else "track",
        mine=det_mine,
        shuffle=det_shuffle,
        queue=det_queue,
        requested_variants=variants,
        is_builtin_playlist=is_builtin,
    )


def _candidate_artists(cand: dict[str, Any]) -> list[str]:
    artists_raw = cand.get("artists")
    out: list[str] = []
    if isinstance(artists_raw, list):
        for a in artists_raw:
            if isinstance(a, dict) and a.get("name"):
                out.append(str(a["name"]))
            elif isinstance(a, str) and a.strip():
                out.append(a.strip())
    single = str(cand.get("artist") or "").strip()
    if single and single not in out:
        out.append(single)
    return out


def score_candidate(cand: dict[str, Any], pq: ParsedQuery) -> float:
    """
    Score a Spotify candidate against ParsedQuery on a 0..100 scale.
    - Title similarity (base + full): weighted heavily
    - Artist similarity: across all credited artists
    - Spoken variant bonus (+14) when user asked for live/remix/acoustic etc.
    - Noise penalty (-22) when candidate has unintended live/remix/karaoke/cover
    - Popularity tie-breaker: ~10% weight
    """
    title_raw = str(cand.get("title") or cand.get("name") or "")
    q_norm = norm(pq.track)
    t_norm = norm(title_raw)
    t_base_norm = norm(_strip_parentheticals(title_raw))

    title_sim = max(_fuzzy_ratio(q_norm, t_norm), _fuzzy_ratio(q_norm, t_base_norm))

    cand_artists = _candidate_artists(cand)
    if pq.artist:
        a_norm = norm(pq.artist)
        artist_sims = [_fuzzy_ratio(a_norm, norm(ca)) for ca in cand_artists]
        artist_sim = max(artist_sims) if artist_sims else 0.0
        base_score = 0.55 * title_sim + 0.35 * artist_sim
    else:
        base_score = 0.90 * title_sim

    # Popularity tie-breaker (~10% weight)
    pop = cand.get("popularity", 50)
    try:
        pop_val = max(0.0, min(100.0, float(pop)))
    except Exception:
        pop_val = 50.0
    score = base_score + (pop_val / 100.0) * 10.0

    # Album / movie context bonus when user specified "from <album/movie>"
    if pq.album:
        alb_norm = norm(pq.album)
        cand_context = norm(f"{title_raw} {cand.get('album_name', '')} {cand.get('snippet', '')}")
        if alb_norm and alb_norm in cand_context:
            score += 8.0

    # Variant bonus vs. noise penalty
    cand_variants = _extract_variants(title_raw)
    if cand_variants:
        matched_variants = cand_variants & pq.requested_variants
        unwanted_variants = cand_variants - pq.requested_variants
        if matched_variants:
            score += 14.0
        if unwanted_variants:
            score -= 22.0
    elif pq.requested_variants:
        # User asked for a specific variant (e.g., "live"), slight penalty for plain studio
        score -= 4.0

    return max(0.0, min(100.0, round(score, 2)))


@dataclass
class Decision:
    tier: str  # "auto" | "ask" | "reject"
    best: Optional[dict[str, Any]]
    alternatives: list[dict[str, Any]]
    score: float
    margin: float
    reason: str = ""
    candidates: list[dict[str, Any]] = field(default_factory=list)

    def spoken_prompt(self) -> str:
        if self.tier == "ask" and self.best:
            b_title = self.best.get("title") or self.best.get("name") or "that track"
            b_art = self.best.get("artist") or ""
            first = f"'{b_title}' by {b_art}" if b_art else f"'{b_title}'"
            if self.alternatives:
                alt = self.alternatives[0]
                a_title = alt.get("title") or alt.get("name") or "the other version"
                a_art = alt.get("artist") or ""
                second = f"'{a_title}' by {a_art}" if a_art else f"'{a_title}'"
                return f"Did you mean {first}, or {second}?"
            return f"Did you mean {first}?"
        if self.tier == "reject":
            if self.reason == "REGION_UNAVAILABLE":
                q = (self.best or {}).get("title") or "that track"
                return f"'{q}' isn't available in your region on Spotify."
            if self.best:
                b_title = self.best.get("title") or self.best.get("name") or ""
                b_art = self.best.get("artist") or ""
                desc = f"'{b_title}' by {b_art}" if b_art else f"'{b_title}'"
                return f"I wasn't sure about that match — closest was {desc}. Could you repeat the song name?"
            return "I couldn't find a matching track on Spotify. Could you repeat it?"
        return ""


def decide(candidates: list[dict[str, Any]], pq: ParsedQuery) -> Decision:
    """Rank candidates, handle region-locked items, and classify into auto / ask / reject."""
    if not candidates:
        return Decision(
            tier="reject",
            best=None,
            alternatives=[],
            score=0.0,
            margin=0.0,
            reason="NOT_FOUND",
            candidates=[],
        )

    scored: list[tuple[float, dict[str, Any]]] = []
    for c in candidates:
        s = score_candidate(c, pq)
        c_copy = dict(c)
        c_copy["_match_score"] = s
        scored.append((s, c_copy))

    scored.sort(key=lambda x: x[0], reverse=True)

    # Filter out region-locked (is_playable is explicitly False) and promote playable edition
    playable = [(s, c) for s, c in scored if c.get("is_playable") is not False and c.get("uri")]
    if not playable:
        top_score, top_item = scored[0]
        return Decision(
            tier="reject",
            best=top_item,
            alternatives=[],
            score=top_score,
            margin=0.0,
            reason="REGION_UNAVAILABLE",
            candidates=[c for _, c in scored[:3]],
        )

    best_score, best_cand = playable[0]
    second_score = playable[1][0] if len(playable) > 1 else 0.0
    margin = round(best_score - second_score, 2) if len(playable) > 1 else 100.0
    alternatives = [c for _, c in playable[1:3]]

    if best_score >= 85.0 and margin >= 8.0:
        tier = "auto"
    elif best_score >= 65.0:
        tier = "ask"
    else:
        tier = "reject"

    return Decision(
        tier=tier,
        best=best_cand,
        alternatives=alternatives,
        score=best_score,
        margin=margin,
        reason="",
        candidates=[best_cand] + alternatives,
    )


def verify_track_match(
    active_title: str,
    requested_track: str,
    matched_title: str = "",
    artist: str = "",
) -> bool:
    """
    Strictly verify that `active_title` is a real playing track (never idle)
    and matches the requested/matched track using the same norm() + rapidfuzz logic.
    """
    if not active_title:
        return False
    low_idle = re.sub(r"\s+", " ", str(active_title)).strip().lower()
    if low_idle in {
        "",
        "spotify",
        "spotify free",
        "spotify premium",
        "spotify desktop",
        "spotify - web player",
        "spotify web player",
        "advertisement",
    } or low_idle.startswith(("spotify free", "spotify premium")):
        return False

    active_norm = norm(active_title)
    if not active_norm:
        return False

    # Spotify desktop window titles are typically "Artist - Song (From 'Movie')"
    parts = [p.strip() for p in re.split(r"\s+[-–—]\s+", str(active_title), maxsplit=1)]
    raw_song = parts[1] if len(parts) == 2 else str(active_title)
    active_song_norm = norm(raw_song)
    active_song_base = norm(_strip_parentheticals(raw_song))
    active_artist_norm = norm(parts[0]) if len(parts) == 2 else active_norm

    for ref in (matched_title, requested_track):
        ref_norm = norm(ref)
        ref_base = norm(_strip_parentheticals(ref))
        if not ref_norm:
            continue
        if (
            ref_norm in active_norm
            or active_song_norm in ref_norm
            or ref_norm in active_song_norm
            or (ref_base and active_song_base and (ref_base in active_song_base or active_song_base in ref_base))
        ):
            if not artist:
                return True
            art_norm = norm(artist)
            if not art_norm or art_norm in active_norm or _fuzzy_ratio(art_norm, active_artist_norm) >= 75.0:
                return True
        sim = max(
            _fuzzy_ratio(ref_norm, active_song_norm),
            _fuzzy_ratio(ref_norm, active_norm),
            _fuzzy_ratio(ref_base or ref_norm, active_song_base or active_song_norm),
        )
        if sim >= 75.0:
            if not artist:
                return True
            art_norm = norm(artist)
            if not art_norm or art_norm in active_norm or _fuzzy_ratio(art_norm, active_artist_norm) >= 70.0:
                return True

    return False
