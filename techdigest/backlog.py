"""One-off triage of the owner's X bookmark backlog. Runs locally, on the Mac with the archive.

    backlog import <archive.zip | folder | export.json>  -> backlog/raw/items.json  (gitignored)

X's own archive leaves bookmarks out, so the usual input is the file that
`tools/x-bookmarks-capture.js` saves (see docs/x-bookmarks.md), one per account; a folder of them
imports as one backlog, each row tagged with the account that bookmarked it. JSON from the
twitter-web-exporter userscript, the X archive's bookmark.js and X API bookmark pages are read too.
    backlog read                            -> backlog/raw/reads/       (linked pages, untrusted)
    backlog batches [--size 40]             -> backlog/raw/batches/batch-NNN.json (id lists)
      (triage subagents, tools Read+Write)  -> backlog/triage/batch-NNN.json
    backlog validate                        -> errors per batch file
    backlog report                          -> reports/bookmarks-summary.md, backlog/queue.json

Raw bookmark text, page text and per-bookmark verdicts never leave `backlog/raw/` and
`backlog/triage/` (gitignored). The report and the queue are committed and public: the owner
agreed on 2026-10-24. The queue holds only validated card text, links and titles made from it.
"""

from __future__ import annotations

import hashlib
import json
import re
import zipfile
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path
from urllib.parse import urlsplit

from .cards import load_projects, validate_card
from .picks import text_errors
from .text import parse_date, word_count
from .urls import canonical_key, clean_url

TOPICS = ("agentic coding", "models and pricing", "browser extensions", "on-device ML",
          "TCG tooling", "indie and business", "other")
VERDICTS = ("skip", "note", "try", "deep-dive")
X_HOSTS = ("x.com", "twitter.com", "mobile.twitter.com", "t.co")


class BacklogError(RuntimeError):
    pass


# --- Import ---------------------------------------------------------------------------------

def _js_payload(text: str):
    """`window.YTD.bookmark.part0 = [ ... ]` -> the JSON value."""
    i = text.find("=")
    if not text.lstrip().startswith("window.") or i < 0:
        return json.loads(text)
    return json.loads(text[i + 1:].strip().rstrip(";"))


def _archive_files(path: Path) -> dict[str, str]:
    """{name: text} for the archive's data files, from a .zip or an unzipped folder."""
    path = Path(path)
    out = {}
    if path.is_file() and path.suffix.lower() in (".js", ".json"):  # one exported file
        out[path.name] = path.read_text(encoding="utf-8", errors="replace")
    elif path.is_file() and zipfile.is_zipfile(path):
        with zipfile.ZipFile(path) as z:
            for n in z.namelist():
                if re.search(r"(^|/)data/[^/]+\.(js|json)$", n):
                    out[n] = z.read(n).decode("utf-8", "replace")
    elif path.is_dir():
        for p in sorted(path.rglob("*")):
            if p.suffix in (".js", ".json") and p.is_file():
                out[str(p.relative_to(path))] = p.read_text(encoding="utf-8", errors="replace")
    elif path.is_file() and path.suffix.lower() in (".csv", ".html", ".htm"):
        raise BacklogError(f"{path}: export as JSON (twitter-web-exporter's 'Export as' menu), "
                           "with 'Include all metadata' ticked")
    else:
        raise BacklogError(f"{path}: not a JSON export, zip file or folder")
    return out


def _unwrap(obj):
    """Archive entries are wrapped: {"bookmark": {...}} or {"tweet": {...}}."""
    if isinstance(obj, dict) and len(obj) == 1:
        (only,) = obj.values()
        if isinstance(only, dict):
            return only
    return obj


def _urls(obj: dict) -> list[str]:
    urls = []
    for key in ("entities", "extended_entities"):
        for u in (obj.get(key) or {}).get("urls", []) or []:
            v = u.get("unwound_url") or u.get("expanded_url") or u.get("expandedUrl") or u.get("url")
            if v:
                urls.append(v)
    for k in ("expandedUrl", "expanded_url"):
        if obj.get(k):
            urls.append(obj[k])
    if not urls and (obj.get("fullText") or obj.get("full_text") or obj.get("text")):
        urls += re.findall(r"https?://\S+", obj.get("fullText") or obj.get("full_text") or obj.get("text"))
    return list(dict.fromkeys(urls))


def _norm(obj: dict, authors: dict[str, str]) -> dict | None:
    obj = _unwrap(obj)
    if not isinstance(obj, dict):
        return None
    tid = str(obj.get("tweetId") or obj.get("tweet_id") or obj.get("id_str") or obj.get("id") or "")
    if not tid.isdigit():
        return None
    text = obj.get("fullText") or obj.get("full_text") or obj.get("text") or ""
    author = (obj.get("user") or {}).get("screen_name") or authors.get(str(obj.get("author_id", ""))) or ""
    created = parse_date(obj.get("createdAt") or obj.get("created_at"))
    return {"tweet_id": tid, "text": text.strip(), "author": author,
            "created": created.date().isoformat() if created else None, "urls": _urls(obj)}


# --- twitter-web-exporter (a userscript that saves what the Bookmarks page loads) -------------

WEB_EXPORTER_KEYS = {"id", "full_text", "screen_name", "url"}
QUOTED_CHARS = 1000


def _is_web_export(data) -> bool:
    return (isinstance(data, list) and bool(data) and isinstance(data[0], dict)
            and WEB_EXPORTER_KEYS <= set(data[0]))


def _graphql_tweet(obj):
    """X's web API wraps some posts: {"__typename": "TweetWithVisibilityResults", "tweet": {...}}."""
    if isinstance(obj, dict) and isinstance(obj.get("tweet"), dict) and "legacy" not in obj:
        obj = obj["tweet"]
    return obj if isinstance(obj, dict) and isinstance(obj.get("legacy"), dict) else None


def _graphql_parts(t: dict) -> tuple[str, str, list[str]]:
    """(author, text, outside links) of one web-API post; long posts keep their full text."""
    note = (((t.get("note_tweet") or {}).get("note_tweet_results") or {}).get("result") or {})
    legacy = t["legacy"]
    text = note.get("text") or legacy.get("full_text") or ""
    user = ((t.get("core") or {}).get("user_results") or {}).get("result") or {}
    author = (user.get("core") or {}).get("screen_name") or (user.get("legacy") or {}).get("screen_name") or ""
    urls = [u.get("expanded_url") for src in ((note.get("entity_set") or {}), (legacy.get("entities") or {}))
            for u in (src.get("urls") or []) if isinstance(u, dict) and u.get("expanded_url")]
    return author, text, list(dict.fromkeys(urls))


def _graphql_date(t: dict) -> str | None:
    raw = t["legacy"].get("created_at")  # "Wed Oct 10 20:19:24 +0000 2018"
    try:
        return datetime.strptime(raw, "%a %b %d %H:%M:%S %z %Y").date().isoformat() if raw else None
    except ValueError:
        return None


def _graphql_row(t: dict, fallback_id: str) -> dict:
    """A row from one web-API post. A retweet is read as the post it shares; a quoted post follows."""
    if isinstance((t["legacy"].get("retweeted_status_result") or {}).get("result"), dict):
        t = _graphql_tweet(t["legacy"]["retweeted_status_result"]["result"]) or t  # the original
    author, text, urls = _graphql_parts(t)
    quoted = _graphql_tweet((t.get("quoted_status_result") or {}).get("result"))
    if quoted:  # the post it quotes is part of what was saved; its links come after the post's own
        q_author, q_text, q_urls = _graphql_parts(quoted)
        text += f"\n\n[Quoting @{q_author}] {q_text[:QUOTED_CHARS]}"
        urls += [u for u in q_urls if u not in urls]
    tid = str(t.get("rest_id") or t["legacy"].get("id_str") or "")
    return {"tweet_id": tid if tid.isdigit() else fallback_id, "text": text.strip(), "author": author,
            "created": _graphql_date(t), "urls": urls}


def _norm_web_export(rec: dict) -> dict | None:
    if not isinstance(rec, dict) or not str(rec.get("id") or "").isdigit():
        return None
    t = _graphql_tweet(rec.get("metadata"))
    if t:
        row = _graphql_row(t, str(rec["id"]))
    else:  # exported without "Include all metadata": only the t.co links in the text
        text = rec.get("full_text") or ""
        row = {"tweet_id": str(rec["id"]), "text": text.strip(), "author": rec.get("screen_name") or "",
               "created": None, "urls": re.findall(r"https?://\S+", text)}
    if not row["created"]:
        m = re.match(r"^(\d{4}-\d{2}-\d{2})", str(rec.get("created_at") or ""))  # its default format
        row["created"] = m.group(1) if m else None
    return {**row, "_metadata": bool(t), "_bookmarked": rec.get("bookmarked")}


def _web_export_warnings(rows: list[dict]) -> list[str]:
    out = []
    if sum(1 for r in rows if not r["_metadata"]) > 0.5 * len(rows):
        out.append("most rows have no metadata, so their links are t.co short links that triage "
                   "can't follow. Export again with 'Include all metadata' ticked.")
    if sum(1 for r in rows if r["_bookmarked"] is False) > 0.5 * len(rows):
        out.append("most rows are not marked as bookmarked: this looks like a Likes or timeline "
                   "export. Export from the Bookmarks module.")
    return out


# --- tools/x-bookmarks-capture.js (the owner's own capture of the Bookmarks page) -------------

CAPTURE_FORMAT = "tech-digest/x-bookmarks-capture"
HANDLE = re.compile(r"^[A-Za-z0-9_]{1,15}$")


def _is_capture(data) -> bool:
    return isinstance(data, dict) and data.get("format") == CAPTURE_FORMAT


def _scan(node, found: dict) -> None:
    """Collect (key, entry) for each bookmarked post, a timeline entry ("tweet-<id>") holding
    tweet_results; the "Bottom" cursors X asks for the next page with; and whether there is an
    "instructions" list (a real timeline). Same rules as `scan` in tools/x-bookmarks-capture.js,
    so the import's counts match the panel's."""
    if isinstance(node, list):
        for n in node:
            _scan(n, found)
    elif isinstance(node, dict):
        content = node.get("content")
        item = content.get("itemContent") if isinstance(content, dict) else None
        if isinstance(node.get("entryId"), str) and isinstance(item, dict) and isinstance(item.get("tweet_results"), dict):
            found["entries"].append((node["entryId"].removeprefix("tweet-"), node))
            return
        if node.get("cursorType") == "Bottom" and isinstance(node.get("value"), str):
            found["bottoms"].append(node["value"])
        if isinstance(node.get("instructions"), list):
            found["timeline"] = True
        for v in node.values():
            _scan(v, found)


def _capture_rows(data: dict, name: str) -> tuple[list[dict], dict, list[str]]:
    """(rows, a summary of the capture, warnings) for one saved capture file."""
    if data.get("version") != 1:
        raise BacklogError(f"{name}: capture version {data.get('version')!r}; this import reads version 1")
    account = str(data.get("account") or "").removeprefix("@")
    pages = [p for p in (data.get("pages") or []) if isinstance(p, dict)]
    rows, seen, unavailable = [], set(), 0
    bottoms: set[str] = set()  # "next page" cursors handed out so far
    gaps: dict = {}  # cursor -> status, for failed pages no later retry answered
    first_page = reached_end = False
    for p in pages:
        cursor = p.get("cursor")  # None for the first page
        if cursor is not None and not isinstance(cursor, str):
            raise BacklogError(f"{name}: a page's cursor is {cursor!r}, not text. Save the capture again.")
        body = p.get("body")
        found = {"entries": [], "bottoms": [], "timeline": False}
        if isinstance(body, dict) and isinstance(body.get("data"), dict):
            _scan(body, found)
        errors = isinstance(body, dict) and isinstance(body.get("errors"), list) and bool(body["errors"])
        if (p.get("status") != 200 or not (isinstance(body, dict) and isinstance(body.get("data"), dict))
                or (errors and not found["entries"])):
            gaps.pop(cursor, None)
            gaps[cursor] = p.get("status")
            continue
        gaps.pop(cursor, None)  # a retry of the same page filled the gap
        first_page = first_page or cursor is None
        entries = found["entries"]
        if cursor is not None and cursor in bottoms and found["timeline"] and not entries:
            reached_end = True  # X answered "next page" with an empty page
        elif any(e not in seen for e, _ in entries):
            reached_end = False  # more posts after an "end": it was not the end
        bottoms.update(found["bottoms"])
        for entry_id, entry in entries:
            if entry_id in seen:  # the same page arrives twice when X reloads it
                continue
            seen.add(entry_id)
            result = ((((entry.get("content") or {}).get("itemContent") or {}).get("tweet_results") or {})
                      .get("result"))
            t = _graphql_tweet(result)
            if not t:  # deleted, suspended or protected since it was bookmarked
                unavailable += 1
                continue
            rows.append({**_graphql_row(t, entry_id), "account": account or None})
    summary = {"file": name, "account": account or None, "pages": len(pages), "posts": len(seen),
               "unavailable": unavailable, "failed_pages": len(gaps), "first_page": first_page,
               "reached_end": reached_end}
    warnings = []
    if not HANDLE.match(account):
        warnings.append(f"{name}: it has no valid account name, so its rows can't be told apart by "
                        "account. Save the capture again and enter the handle.")
    if not first_page:
        warnings.append(f"{name}: the first page (your newest bookmarks) is missing. Follow the "
                        "first-page step in docs/x-bookmarks.md and save again.")
    if gaps:
        statuses = ", ".join(sorted({str(s) for s in gaps.values()}))
        warnings.append(f"{name}: {len(gaps)} page(s) failed (status {statuses}) and never loaded again "
                        "(X may be limiting requests). Wait, scroll again and save again.")
    if not reached_end:
        warnings.append(f"{name}: X never answered a request for the next page with an empty page, so "
                        "the capture may stop before the end of the list. If you stopped early, scroll to "
                        "the end and save again. If X stopped loading first, compare the count with yours.")
    panel = data.get("posts_seen")
    if isinstance(panel, int) and panel != len(seen):
        warnings.append(f"{name}: the panel counted {panel} posts but the file holds {len(seen)}.")
    return rows, summary, warnings


def parse_archive(path: Path) -> tuple[list[dict], dict]:
    """Bookmarks from capture files, an X archive (zip or folder), X API bookmark pages, or a
    twitter-web-exporter JSON file (or a folder holding any of these)."""
    files = _archive_files(path)
    found, notes = [], {"files": [], "warnings": [], "captures": []}
    for name, text in files.items():
        base = name.rsplit("/", 1)[-1].lower()
        try:
            data = _js_payload(text)
        except (json.JSONDecodeError, ValueError):
            continue
        if _is_capture(data):
            rows, summary, warnings = _capture_rows(data, name)
            notes["captures"].append(summary)
            notes["warnings"] += warnings
        elif _is_web_export(data):
            rows = [r for r in (_norm_web_export(o) for o in data) if r]
            if rows:
                notes["warnings"] += [f"{name}: {w}" for w in _web_export_warnings(rows)]
            for r in rows:
                del r["_metadata"], r["_bookmarked"]
        elif isinstance(data, dict) and isinstance(data.get("data"), list):  # an X API page
            users = {u["id"]: u.get("username", "") for u in (data.get("includes") or {}).get("users", [])}
            rows = [_norm(o, users) for o in data["data"]]
        elif "bookmark" in base and isinstance(data, list):
            rows = [_norm(o, {}) for o in data]
        else:
            continue
        rows = [r for r in rows if r]
        if rows:
            notes["files"].append(f"{name}: {len(rows)}")
            found += rows
    if not found:
        names = ", ".join(sorted(n.rsplit('/', 1)[-1] for n in files)[:40])
        raise BacklogError("no bookmarks found. Data files seen: " + (names or "none"))
    return found, notes


def _item_id(tweet_id: str) -> str:
    return hashlib.sha1(f"x:{tweet_id}".encode()).hexdigest()[:10]


def _primary_link(urls: list[str]) -> str | None:
    for u in urls:
        if not isinstance(u, str):
            continue
        parts = urlsplit(u.strip())
        if parts.scheme not in ("http", "https"):
            continue
        host = (parts.hostname or "").lower().removeprefix("www.")
        if host and host not in X_HOSTS:
            return clean_url(u)
    return None


def normalise(rows: list[dict]) -> tuple[dict[str, dict], dict]:
    """Dedupe (same post, or same linked page, across accounts too) into {id: item}; plus counts.
    Each item lists the accounts that bookmarked it or a post merged into it."""
    items: dict[str, dict] = {}
    by_link: dict[str, str] = {}
    by_post: dict[str, str] = {}  # post id -> the item it went into
    accounts_of: dict[str, set[str]] = defaultdict(set)  # post id -> accounts that bookmarked it
    dupes = 0
    for r in rows:
        account = r.get("account")
        if account:
            accounts_of[r["tweet_id"]].add(account)
        merged_into = by_post.get(r["tweet_id"])
        if not merged_into:
            link = _primary_link(r["urls"])
            key = canonical_key(link) if link else None
            merged_into = by_link.get(key) if key else None
            if merged_into:  # several bookmarks of the same article: one item
                items[merged_into]["also"].append(r["tweet_id"])
                by_post[r["tweet_id"]] = merged_into
        if merged_into:
            dupes += 1
            if account and account not in items[merged_into]["accounts"]:
                items[merged_into]["accounts"] = sorted([*items[merged_into]["accounts"], account])
            continue
        iid = _item_id(r["tweet_id"])
        post_url = f"https://x.com/{r['author'] or 'i/web'}/status/{r['tweet_id']}"
        text = re.sub(r"\s*https://t\.co/\S+", "", r["text"]).strip()
        items[iid] = {
            "id": iid, "tweet_id": r["tweet_id"], "also": [], "author": r["author"],
            "created": r["created"], "text": r["text"], "post_url": post_url,
            "url": link or post_url, "source": "x-bookmark",
            "source_name": f"@{r['author']}" if r["author"] else "X bookmark",
            "link_name": urlsplit(link).hostname.removeprefix("www.") if link else "X",
            "title": (text[:90] + "…") if len(text) > 90 else (text or "(no text)"),
            "summary": text, "accounts": [account] if account else [],
        }
        by_post[r["tweet_id"]] = iid
        if key:
            by_link[key] = iid
    vals = list(items.values())
    hosts = Counter(urlsplit(i["url"]).hostname.removeprefix("www.") for i in vals if i["url"] != i["post_url"])
    dates = sorted(i["created"] for i in vals if i["created"])
    stats = {"bookmarks": len(rows), "items": len(vals), "merged_duplicates": dupes,
             "with_text": sum(1 for i in vals if i["text"]), "ids_only": sum(1 for i in vals if not i["text"]),
             "with_link": sum(1 for i in vals if i["url"] != i["post_url"]),
             "top_link_hosts": hosts.most_common(12),
             "date_range": [dates[0], dates[-1]] if dates else None,
             "posts_by_account": dict(sorted(Counter(a for s in accounts_of.values() for a in s).items())),
             "posts_in_several_accounts": sum(1 for s in accounts_of.values() if len(s) > 1)}
    return items, stats


def import_archive(path: Path, root: Path = Path("backlog")) -> dict:
    rows, notes = parse_archive(path)
    items, stats = normalise(rows)
    raw = Path(root) / "raw"
    raw.mkdir(parents=True, exist_ok=True)
    (raw / "items.json").write_text(json.dumps(items, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    stats["files"] = notes["files"]
    if notes["captures"]:
        stats["captures"] = notes["captures"]
    warnings = list(notes["warnings"])
    if stats["items"] and stats["ids_only"] > 0.5 * stats["items"]:
        warnings.append("most bookmarks have no text (the archive holds only ids): triage would "
                        "have nothing to read. Stop and choose a fallback (X API lookup) first.")
    if warnings:
        stats["warning"] = " ".join(warnings)
    return stats


def make_batches(root: Path = Path("backlog"), size: int = 40) -> list[Path]:
    raw = Path(root) / "raw"
    items = json.loads((raw / "items.json").read_text(encoding="utf-8"))
    ids = sorted(items, key=lambda i: (items[i]["created"] or "", i), reverse=True)  # newest first
    out = raw / "batches"
    out.mkdir(parents=True, exist_ok=True)
    for old in out.glob("batch-*.json"):
        old.unlink()
    paths = []
    for n in range(0, len(ids), size):
        p = out / f"batch-{n // size + 1:03d}.json"
        p.write_text(json.dumps(ids[n:n + size]) + "\n")
        paths.append(p)
    return paths


# --- Triage output --------------------------------------------------------------------------

def validate_triage(path: Path, batch_ids: list[str], projects: list[str]) -> list[str]:
    """Errors in one backlog/triage/batch-NNN.json. Every batch id needs exactly one verdict.

    The session with the shell reads these messages, so they never repeat anything the subagent
    wrote: only ids from the batch itself, field names and rules.
    """
    p = Path(path)
    if p.is_symlink() or not p.is_file():
        return [f"{p.name}: must be a regular file"]
    try:
        rows = json.loads(p.read_text(encoding="utf-8"))
    except json.JSONDecodeError as e:
        return [f"{p.name}: invalid JSON at line {e.lineno}"]
    except (OSError, UnicodeDecodeError):
        return [f"{p.name}: could not be read as UTF-8 JSON"]
    if not isinstance(rows, list):
        return [f"{p.name}: must be a JSON list"]
    errs = []
    seen = set()
    for n, r in enumerate(rows, 1):
        if not isinstance(r, dict):
            errs.append("each entry must be an object")
            continue
        rid = r.get("id")
        where = rid if rid in batch_ids else f"entry {n}"
        if rid not in batch_ids:
            errs.append(f"{where}: not in this batch")
        else:
            if rid in seen:
                errs.append(f"{where}: appears twice")
            seen.add(rid)
        if r.get("verdict") not in VERDICTS:
            errs.append(f"{where}.verdict: one of {list(VERDICTS)}")
        if r.get("topic") not in TOPICS:
            errs.append(f"{where}.topic: one of {list(TOPICS)}")
        errs += text_errors(where, "reason", r.get("reason"))
        if isinstance(r.get("reason"), str) and word_count(r["reason"]) > 25:
            errs.append(f"{where}.reason: at most 25 words")
        sub = r.get("subtopic", "")
        if sub not in ("", None):
            errs += text_errors(where, "subtopic", sub)
            if isinstance(sub, str) and word_count(sub) > 5:
                errs.append(f"{where}.subtopic: at most 5 words")
        if r.get("verdict") in ("try", "deep-dive"):
            card = r.get("card")
            if not isinstance(card, dict):
                errs.append(f"{where}.card: required for try and deep-dive")
            else:
                errs += validate_card({"id": rid, **{k: v for k, v in card.items() if k != "id"}},
                                      set(batch_ids), projects)
        extra = set(r) - {"id", "verdict", "topic", "subtopic", "reason", "card"}
        if extra:
            errs.append(f"{where}: {len(extra)} unknown field(s)")
    missing = [i for i in batch_ids if i not in seen]
    if missing:
        errs.append(f"no verdict for {len(missing)} id(s): {', '.join(missing[:10])}")
    return errs


def validate_all(root: Path = Path("backlog"), profile: Path = Path("profile.md")) -> dict[str, list[str]]:
    root = Path(root)
    projects = load_projects(profile)
    report = {}
    batches = sorted((root / "raw/batches").glob("batch-*.json"))
    expected = {b.name for b in batches}
    for b in batches:
        ids = json.loads(b.read_text(encoding="utf-8"))
        t = root / "triage" / b.name
        report[b.name] = validate_triage(t, ids, projects) if t.exists() or t.is_symlink() else ["not triaged yet"]
    triage_dir = root / "triage"
    if triage_dir.exists() and triage_dir.is_dir():
        unnamed = 0  # the subagent chose these names, so they are counted, never repeated
        for extra in sorted(triage_dir.iterdir()):
            if extra.name in expected or (extra.name == ".DS_Store" and extra.is_file() and not extra.is_symlink()):
                continue
            if re.fullmatch(r"batch-[0-9]{3,6}\.json", extra.name):
                report[extra.name] = ["unexpected file in triage/ with no matching batch in raw/batches/"]
            else:
                unnamed += 1
        if unnamed:
            report["(other)"] = [f"{unnamed} unexpected file(s) in triage/ whose name is not batch-NNN.json"]
    return report


def build_report(root: Path = Path("backlog")) -> tuple[str, list[dict]]:
    """(summary Markdown, ranked queue of try/deep-dive cards) from validated triage files."""
    root = Path(root)
    items = json.loads((root / "raw/items.json").read_text(encoding="utf-8"))
    rows = []
    for b in sorted((root / "raw/batches").glob("batch-*.json")):
        t = root / "triage" / b.name
        if t.is_symlink() or not t.is_file():
            raise BacklogError(f"{b.name}: missing or invalid triage file")
        rows += json.loads(t.read_text(encoding="utf-8"))
    by_topic: dict[str, list[dict]] = defaultdict(list)
    for r in rows:
        by_topic[r["topic"]].append(r)
    verdicts = Counter(r["verdict"] for r in rows)
    L = ["# What's in my bookmarks", "",
         f"{len(rows)} bookmarks triaged: " + ", ".join(f"{verdicts[v]} {v}" for v in VERDICTS) + ".", "",
         "<!-- SYNTHESIS: the lead session writes a short overview here from the sections below. -->", ""]
    from .render import _esc, _href
    for topic in sorted(by_topic, key=lambda t: -len(by_topic[t])):
        rs = by_topic[topic]
        c = Counter(r["verdict"] for r in rs)
        L += [f"## {_esc(topic.capitalize())} ({len(rs)})", "",
              f"{c['deep-dive']} deep-dive, {c['try']} try, {c['note']} note, {c['skip']} skip.", ""]
        subs = Counter(r.get("subtopic") for r in rs if r.get("subtopic"))
        if subs:
            L += ["Recurring: " + ", ".join(f"{_esc(s)} ({n})" for s, n in subs.most_common(6)) + ".", ""]
        for r in sorted(rs, key=lambda r: VERDICTS.index(r["verdict"]), reverse=True):
            if r["verdict"] == "skip":
                continue
            it = items[r["id"]]
            url = it["url"] if re.match(r"^https?://", str(it.get("url", ""))) else it["post_url"]
            L.append(f"- **{r['verdict']}** · {_esc(r['reason'])} ([{_esc(it['link_name'])}]({_href(url)}) · "
                     f"[post]({_href(it['post_url'])}))")
        L.append("")
    queue = []
    for r in rows:
        if r["verdict"] in ("try", "deep-dive"):
            it = items[r["id"]]
            card = {k: v for k, v in r["card"].items() if k not in ("id", "flags")}
            host = it["link_name"]
            url = it["url"] if re.match(r"^https?://", str(it.get("url", ""))) else it["post_url"]
            queue.append({"id": r["id"], **card, "flagged": bool(r["card"].get("flags")),
                          # a title from validated card text, never the raw post text
                          "title": (" ".join(card["what"].split()[:12]) + "…") if host == "X" else
                                   f"{host}: " + " ".join(card["what"].split()[:10]) + "…",
                          "url": url,
                          "source_name": it["link_name"], "source": "x-bookmark",
                          "verdict": r["verdict"], "topic": r["topic"], "status": "queued"})
    from .cards import CONFIDENCE, EFFORTS
    queue.sort(key=lambda q: (q["verdict"] != "deep-dive", CONFIDENCE.index(q["confidence"]),
                              EFFORTS.index(q["effort"])))
    return "\n".join(L), queue
