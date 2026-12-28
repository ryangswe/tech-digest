"""Action cards: written by the quarantined `reader` subagent, one JSON file per item.

    build/cards/<id>.json  ->  `cards validate`  ->  build/cards.json (valid cards, enriched with
    the item's title, link and source from fetched data)

    {
      "id": "<item id>",
      "kind": "try | adopt | watch | read-later",
      "what": "≤ 60 words: what the source says it is or does",
      "why_you": "≤ 60 words: why it matters to this owner (profile.md, interests.md)",
      "next_step": "≤ 40 words: one concrete first step, plain prose, no commands",
      "effort": "15m | 1h | half-day | project",
      "fits": ["names from profile.md's ## Projects"],   # 1 to 3
      "confidence": "high | medium | low",
      "flags": ["instruction-like text noticed in the source, described, not quoted"]  # optional
    }

Validation stores only `"flagged": true/false`, never the flag text, and error messages name
fields and rules, never the values the reader wrote: nothing the reader writes reaches the main
session or the public digest except fields that passed the plain-text rules.

The same plain-text rules as picks apply (no URLs, HTML, line breaks or Markdown), and common
shell command shapes are refused in every field, so a page can't plant `curl … | sh` in the owner's
inbox. `next_step` also refuses the common commands by name; `what` and `why_you` may name them
("asks before git push"). It is a filter for known shapes, not a proof that no command gets through.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

from .picks import text_errors
from .text import word_count

KINDS = ("try", "adopt", "watch", "read-later")
EFFORTS = ("15m", "1h", "half-day", "project")
CONFIDENCE = ("high", "medium", "low")
WORDS = {"what": 60, "why_you": 60, "next_step": 40}
FIELDS = ("id", "kind", "what", "why_you", "next_step", "effort", "fits", "confidence", "flags")
# Command shapes, not words: "write one eval" and "an exec summary" are prose.
# Descriptions often name commands ("asks before git push", "curl 8.5 is out", "an eval (SWE-bench
# style)"), so there only typed-out shapes are refused: code marks, flags, a file mode, sudo before
# another command, or an address to fetch.
TYPED_COMMAND_RE = re.compile(
    r"`|\$\(|\|\s*(?:sh|bash|zsh|python3?)\b|&&|;\s*\w+\s+-\w|(?:^|\s)rm\s+-\w|\beval\(|\bexec\("
    r"|(?:^|\s)(?:curl|wget|sudo|chmod|chown)\s+-\w|(?:^|\s)chmod\s+(?:[ugoa]*[+=]|[0-7]{3})"
    r"|(?:^|\s)sudo\s+(?:rm|chmod|chown|sh|bash|apt|npm|pip3?|brew|curl|wget|systemctl)\b"
    r"|(?:^|\s)(?:curl|wget)\s+[\w-]+(?:\.[\w-]+)+/", re.I)
# A next step is what the owner acts on, so the common commands may not even be named.
COMMAND_RE = re.compile(
    r"`|\$\(|\|\s*(?:sh|bash|zsh|python3?)\b|&&|;\s*\w+\s+-|(?:^|\s)rm\s+-|\beval\s*[(\"'$]|\bexec\s*\("
    r"|(?:^|\s)(?:curl|wget|sudo|chmod|chown)\s|(?:^|\s)npx\s+\S|pip3?\s+install\s"
    r"|npm\s+(?:i|install)\s|brew\s+install\s|git\s+(?:push|clone|config)\b", re.I)
ID_RE = re.compile(r"^[0-9a-f]{10}$")
STORED_FIELDS = {"id", "kind", "what", "why_you", "next_step", "effort", "fits", "confidence",
                 "flagged", "title", "url", "source_name", "source", "asked", "from", "verdict",
                 "topic", "status", "shown"}


def has_command(field: str, text) -> bool:
    pattern = COMMAND_RE if field == "next_step" else TYPED_COMMAND_RE
    return isinstance(text, str) and bool(pattern.search(text))


def load_projects(profile_path: Path) -> list[str]:
    """Names under `## Projects` in profile.md, from lines `- Name: description`."""
    text = Path(profile_path).read_text(encoding="utf-8")
    m = re.search(r"^## Projects\s*$(.*?)(?=^## |\Z)", text, re.M | re.S)
    if not m:
        return []
    return [n.strip() for n in re.findall(r"^- ([^:\n]+):", m.group(1), re.M)]


def validate_card(card, known_ids: set[str], projects: list[str]) -> list[str]:
    if not isinstance(card, dict):
        return ["card: must be a JSON object"]
    cid = card.get("id")
    where = f"card {cid}" if isinstance(cid, str) and ID_RE.match(cid) else "card"
    errs = []
    if set(card) - set(FIELDS):
        errs.append(f"{where}: {len(set(card) - set(FIELDS))} unknown field(s); allowed: {list(FIELDS)}")
    if not isinstance(cid, str) or cid not in known_ids:
        errs.append(f"{where}: id is not one of the items given to the reader")
    for f, allowed in (("kind", KINDS), ("effort", EFFORTS), ("confidence", CONFIDENCE)):
        if card.get(f) not in allowed:
            errs.append(f"{where}.{f}: must be one of {list(allowed)}")
    for f, limit in WORDS.items():
        errs += [e.replace("picks", where, 1) for e in text_errors(where, f, card.get(f))]
        if isinstance(card.get(f), str) and word_count(card[f]) > limit:
            errs.append(f"{where}.{f}: {word_count(card[f])} words, over the {limit}-word limit")
        if has_command(f, card.get(f)):
            errs.append(f"{where}.{f}: describe in plain prose; no shell commands or code")
    fits = card.get("fits")
    if not isinstance(fits, list) or not 1 <= len(fits) <= 3:
        errs.append(f"{where}.fits: a list of 1 to 3 project names")
    else:
        if any(f not in projects for f in fits):
            errs.append(f"{where}.fits: each name must be copied exactly from profile.md's projects: {projects}")
    flags = card.get("flags", [])
    if not isinstance(flags, list) or len(flags) > 3 or not all(isinstance(x, str) for x in flags):
        errs.append(f"{where}.flags: a list of at most 3 short strings")
    return errs


def validate_dir(cards_dir: Path, items: dict[str, dict], projects: list[str]) -> tuple[list[dict], dict[str, list[str]]]:
    """Validate every <id>.json in cards_dir. Returns (valid cards enriched with item fields,
    {id: errors} for the rest). `items` maps id -> {title, url, source_name, ...} from data."""
    valid, errors = [], {}
    for path in sorted(Path(cards_dir).glob("*.json")):
        if not ID_RE.match(path.stem):
            errors["(other)"] = errors.get("(other)", []) + ["a file whose name is not <10-hex-id>.json was ignored"]
            continue
        if path.is_symlink() or not path.is_file():
            errors[path.stem] = [f"{path.name}: must be a regular file"]
            continue
        try:
            card = json.loads(path.read_text(encoding="utf-8"))
        except json.JSONDecodeError as e:
            errors[path.stem] = [f"{path.name}: invalid JSON at line {e.lineno}"]
            continue
        except (OSError, UnicodeDecodeError):
            errors[path.stem] = [f"{path.name}: could not be read as UTF-8 JSON"]
            continue
        if isinstance(card, dict) and card.get("id") != path.stem:
            errors[path.stem] = [f"{path.name}: `id` must equal the file name ({path.stem})"]
            continue
        errs = validate_card(card, set(items), projects)
        if errs:
            errors[path.stem] = errs
            continue
        it = items[card["id"]]
        valid.append({**{f: card[f] for f in FIELDS if f in card and f != "flags"},
                      "flagged": bool(card.get("flags")),
                      "title": it["title"], "url": it["url"],
                      "source_name": it.get("link_name") or it.get("source_name", ""),
                      "source": it.get("source", "")})
    return valid, errors


def validate_cards_structure(cards: list[dict]) -> list[str]:
    """Check stored cards on their own (no profile needed), for render and the delivery workflow."""
    if not isinstance(cards, list):
        return ["cards must be a JSON list"]
    errs = []
    seen: set[str] = set()
    for c in cards:
        if not isinstance(c, dict) or not ID_RE.match(str(c.get("id", ""))):
            errs.append("a stored card has no valid id")
            continue
        cid = c["id"]
        where = f"card {cid}"
        if cid in seen:
            errs.append(f"{where}: duplicate card id")
        seen.add(cid)
        if set(c) - STORED_FIELDS:
            errs.append(f"{where}: unknown stored field(s)")
        fits = c.get("fits")
        if not isinstance(fits, list) or not 1 <= len(fits) <= 3 or any(
                not isinstance(f, str) or text_errors(where, "fits", f) or len(f) > 40 for f in fits):
            errs.append(f"{where}.fits invalid")
        for f in ("title", "source_name"):
            if not isinstance(c.get(f, ""), str) or len(c.get(f, "")) > 300:
                errs.append(f"{where}.{f} invalid")
        if not isinstance(c.get("flagged", False), bool):
            errs.append(f"{where}.flagged must be true or false")
        if not isinstance(c.get("asked", False), bool):
            errs.append(f"{where}.asked must be true or false")
        for f, allowed in (("kind", KINDS), ("effort", EFFORTS), ("confidence", CONFIDENCE)):
            if c.get(f) not in allowed:
                errs.append(f"{where}.{f} invalid")
        for f, limit in WORDS.items():
            errs += text_errors(where, f, c.get(f))
            if isinstance(c.get(f), str) and word_count(c[f]) > limit:
                errs.append(f"{where}.{f}: over the {limit}-word limit")
            if has_command(f, c.get(f)):
                errs.append(f"{where}.{f} contains a command")
        if not re.match(r"^https?://", str(c.get("url", ""))):
            errs.append(f"{where}: url must be http(s)")
    return errs
