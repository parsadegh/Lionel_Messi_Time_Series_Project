#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""MessiStats dataset builder v3.2.1

- Uses the locally installed Google Chrome in HEADLESS mode.
- Waits for the target table instead of relying on DOMContentLoaded.
- Reads only the desktop table to avoid Stacktable's duplicated mobile rows.
- Resumes complete CSV tables and retries failed pages independently.
- Links event rows to matches using the MessiStats detail URL ID.
- Keeps only the explicitly titled "Messi in this game" section on detail pages.
"""

from __future__ import annotations

import argparse
import csv
import json
import re
import shutil
import sys
import time
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urljoin, urlparse

from validate_dataset import validate_dataset

from playwright.sync_api import TimeoutError as PlaywrightTimeoutError
from playwright.sync_api import sync_playwright

BASE_URL = "https://www.messistats.com"
CHROME_PATH = r"C:\Program Files\Google\Chrome\Application\chrome.exe"
VERSION = "3.2.1"
DETAIL_SCHEMA_VERSION = "2"

TABLES: dict[str, str] = {
    "matches": "/en/games",
    "goals": "/en/goals",
    "assists": "/en/assists",
    "assists_received": "/en/received",
    "penalties": "/en/penalty",
    "absences": "/en/notplayed",
    "season_stats": "/en/season",
    "year_stats": "/en/year",
}

OUTPUT_NAMES = {
    "matches": "messi_matches.csv",
    "goals": "messi_goals.csv",
    "assists": "messi_assists.csv",
    "assists_received": "messi_assists_received.csv",
    "penalties": "messi_penalties.csv",
    "absences": "messi_absences.csv",
    "season_stats": "messi_season_stats.csv",
    "year_stats": "messi_year_stats.csv",
    "match_details": "messi_match_details.csv",
}

# Header aliases are based on the labels actually present in MessiStats tables.
ALIASES = {
    "#": "index",
    "# index": "index",
    "cmp": "competition",
    "go": "goals",
    "as": "assists",
    "ca": "cards",
    "js": "jersey",
    "lu": "lineup",
    "ga": "games",
    "wi": "wins",
    "dr": "draws",
    "df": "defeats",
    "co": "coefficient",
    "ye": "yellow_cards",
    "yr": "yellow_red_cards",
    "re": "red_cards",
    "fk": "free_kicks",
    "pe": "penalties",
    "pm": "penalties_missed",
    "date date": "date",
    "cmp competition": "competition",
    "home team home team": "home_team",
    "home home": "home_team",
    "home": "home_team",
    "result result": "result",
    "away team away team": "away_team",
    "away away": "away_team",
    "away": "away_team",
    "lu lineup": "lineup",
    "mi minutes": "minutes_played_source",
    "mi minute": "minute",
    "go goals": "goals",
    "as assists": "assists",
    "ca cards": "cards",
    "js jersey": "jersey",
    "assist on assist on": "assist_on",
    "assist from assist from": "assist_from",
    "score score": "score",
    "what what": "what",
    "how how": "how",
    "sea season": "season",
    "ga games": "games",
    "wi wins": "wins",
    "dr draws": "draws",
    "df defeats": "defeats",
    "co coefficient": "coefficient",
    "ye yellow cards": "yellow_cards",
    "yr yellow red cards": "yellow_red_cards",
    "re red cards": "red_cards",
    "fk free kick": "free_kicks",
    "pe penalties": "penalties",
    "pm penalties missed": "penalties_missed",
}

TABLE_SELECTOR = "table.nextlevel.stacktable.large-only"
TABLE_WAIT_JS = """() => {
  const desktop = document.querySelector('table.nextlevel.stacktable.large-only');
  if (desktop && desktop.querySelectorAll('tbody tr').length > 0) return true;
  const candidates = [...document.querySelectorAll('table')]
    .filter(t => t.querySelectorAll('tr[data-href]').length > 0);
  return candidates.length > 0;
}"""


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def clean_text(value: Any) -> str:
    if value is None:
        return ""
    return re.sub(r"\s+", " ", str(value)).strip()


def slugify_header(header: str, position: int, table_name: str = "") -> str:
    raw = clean_text(header)
    if not raw:
        return f"column_{position + 1}"
    if raw.lower() == "mi":
        return "minutes_played_source" if table_name in {"matches", "absences"} else "minute"
    key = ALIASES.get(raw.lower())
    if key:
        return key
    # Remove common two/three-letter source abbreviations while preserving meaning.
    raw = re.sub(r"^[A-Z#]{1,4}\s+", "", raw)
    raw = raw.lower()
    raw = re.sub(r"[^a-z0-9]+", "_", raw).strip("_")
    return raw or f"column_{position + 1}"


def match_id_from_url(url: str | None) -> str:
    if not url:
        return ""
    match = re.search(r"/detail/(\d+)(?:/|$)", urlparse(url).path)
    return match.group(1) if match else ""


def row_detail_url(row: dict[str, Any]) -> str:
    for key in ("detail_url", "source_detail_url", "data_href", "href", "url"):
        value = clean_text(row.get(key, ""))
        if "/detail/" in value:
            return value
    return ""


def read_csv(path: Path) -> list[dict[str, str]]:
    if not path.exists() or path.stat().st_size == 0:
        return []
    try:
        with path.open("r", encoding="utf-8-sig", newline="") as handle:
            return list(csv.DictReader(handle))
    except Exception:
        return []


def write_csv(path: Path, rows: list[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if not rows:
        # Do not destroy a previous good file by writing an empty replacement.
        return
    columns: list[str] = []
    for row in rows:
        for key in row:
            if key not in columns:
                columns.append(key)
    temporary = path.with_suffix(path.suffix + ".tmp")
    with temporary.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=columns, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)
    temporary.replace(path)


def indices_are_contiguous(rows: list[dict[str, Any]]) -> bool:
    if not rows:
        return False
    values: list[int] = []
    for row in rows:
        raw = clean_text(row.get("index", ""))
        if not raw.isdigit():
            return False
        values.append(int(raw))
    unique = set(values)
    return len(unique) == len(values) and min(values) == 1 and max(values) == len(values)


def prepare_existing_rows(rows: list[dict[str, str]], table_name: str) -> list[dict[str, Any]]:
    prepared: list[dict[str, Any]] = []
    for old in rows:
        row: dict[str, Any] = dict(old)
        for old_key, new_key in (("home", "home_team"), ("away", "away_team")):
            if old_key in row:
                row.setdefault(new_key, row.pop(old_key))
        if table_name == "absences" and "minute" in row:
            row.setdefault("minutes_played_source", row.pop("minute"))
        # v3.1 did not normalize the source's bare '#' header; recover it so
        # complete legacy event CSVs can still be resumed safely.
        if not clean_text(row.get("index", "")):
            for candidate in ("#", "column_1", "index_1"):
                candidate_value = clean_text(row.get(candidate, ""))
                if candidate_value.isdigit():
                    row["index"] = candidate_value
                    break
        detail_url = row_detail_url(row)
        if detail_url:
            row["detail_url"] = detail_url
        if not clean_text(row.get("match_id", "")):
            row["match_id"] = match_id_from_url(detail_url)
        if table_name in {"matches", "absences"} and not row.get("minutes_quality"):
            row["minutes_quality"] = "unverified_source_value"
        prepared.append(row)
    return prepared


def capture_filter_state(page) -> dict[str, Any]:
    try:
        return page.evaluate("""() => {
          const form = document.querySelector('#spsForm') || document.querySelector('form');
          if (!form) return {form_found:false, selected:{}};
          const selected = {};
          for (const el of form.querySelectorAll('select')) {
            const option = el.selectedOptions && el.selectedOptions[0];
            selected[el.name || el.id || 'unnamed_select'] = {
              value: el.value,
              label: option ? (option.textContent || '').trim() : ''
            };
          }
          return {form_found:true, selected};
        }""")
    except Exception as exc:
        return {"form_found": False, "error": str(exc)}


def navigate_until_table(page, url: str, retries: int = 3) -> dict[str, Any]:
    """Navigate without waiting for DOMContentLoaded, then wait for the real table."""
    last_error = ""
    for attempt in range(1, retries + 1):
        last_error = ""
        try:
            # Never let a failed navigation reuse the preceding page's table.
            page.goto("about:blank", wait_until="commit")
            # 'commit' avoids waiting indefinitely for third-party resources/scripts.
            page.goto(url, wait_until="commit", timeout=45_000)
        except PlaywrightTimeoutError as exc:
            # A navigation timeout does not necessarily mean the document failed.
            last_error = f"goto timeout: {exc}"
        except Exception as exc:
            last_error = f"goto error: {exc}"

        try:
            expected = urlparse(url).path.rstrip("/")
            actual = urlparse(page.url).path.rstrip("/")
            if actual != expected and not actual.startswith(expected + "/"):
                raise RuntimeError(f"Unexpected page after navigation: {page.url}")
            page.wait_for_function(TABLE_WAIT_JS, timeout=30_000)
            # Ensure the table has actual data rows before reading it.
            page.wait_for_function("""() => {
              const t = document.querySelector('table.nextlevel.stacktable.large-only')
                || [...document.querySelectorAll('table')].find(x => x.querySelector('tr[data-href]'));
              return !!t && t.querySelectorAll('tbody tr').length > 0;
            }""", timeout=15_000)
            return {"ok": True, "attempt": attempt, "navigation_note": last_error}
        except Exception as exc:
            last_error = f"table wait failed: {exc}; navigation note: {last_error}"
            if attempt < retries:
                try:
                    page.wait_for_timeout(1200 * attempt)
                except Exception:
                    pass
    return {"ok": False, "attempts": retries, "error": last_error}


def enforce_all_seasons(page, table_name: str) -> dict[str, Any]:
    """Force All seasons on match and goal pages, then verify the submitted filter."""
    if table_name not in {"matches", "goals"}:
        return {"applied": False, "reason": "not_required"}

    current = page.evaluate("""() => {
      const form = document.querySelector('#spsForm') || document.querySelector('form');
      const select = form?.querySelector('select[name="var_seas"]');
      return select ? {value: select.value, label: select.selectedOptions?.[0]?.textContent?.trim() || ''} : null;
    }""")
    if not current:
        raise RuntimeError(f"{table_name}: season selector var_seas was not found; refusing to export a potentially filtered table.")

    if str(current.get("value")) != "0":
        try:
            with page.expect_navigation(wait_until="commit", timeout=45_000):
                changed = page.evaluate("""() => {
                  const form = document.querySelector('#spsForm') || document.querySelector('form');
                  const select = form?.querySelector('select[name="var_seas"]');
                  if (!form || !select) return false;
                  select.value = '0';
                  form.submit();
                  return true;
                }""")
            if not changed:
                raise RuntimeError("Could not submit the All seasons filter.")
        except PlaywrightTimeoutError:
            # Some site responses commit without a conventional navigation event.
            pass

        page.wait_for_function(TABLE_WAIT_JS, timeout=30_000)

    verified = page.evaluate("""() => {
      const form = document.querySelector('#spsForm') || document.querySelector('form');
      const select = form?.querySelector('select[name="var_seas"]');
      return select ? {value: select.value, label: select.selectedOptions?.[0]?.textContent?.trim() || ''} : null;
    }""")
    if not verified or str(verified.get("value")) != "0":
        raise RuntimeError(f"{table_name}: failed to verify All seasons filter; actual state={verified!r}")
    return {"applied": True, "selected": verified}


def verify_filters(state: dict[str, Any], table_name: str) -> None:
    if not state.get("form_found"):
        raise RuntimeError("Cannot verify table filters: source filter form is missing.")
    selected = state.get("selected", {})
    expected = {
        "var_team": "0", "var_comp": "all", "var_seas": "0",
        "var_opp": "0", "var_home": "t", "var_jrsy": "0",
        "var_first": "0", "var_play": "0", "var_what": "all",
        "var_how": "all", "var_from": "all",
        "var_info": "17" if table_name == "absences" else "0",
    }
    for key, target in expected.items():
        if key in selected and str(selected[key].get("value", "")).casefold() != target:
            raise RuntimeError(f"{table_name}: active filter {key}={selected[key]!r}")


def extract_current_table(page, table_name: str) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Extract the desktop table by DOM evaluation (no page.content during navigation)."""
    data = page.evaluate("""() => {
      let table = document.querySelector('table.nextlevel.stacktable.large-only');
      if (!table) {
        const candidates = [...document.querySelectorAll('table')]
          .filter(t => t.querySelectorAll('tr[data-href]').length > 0);
        candidates.sort((a,b) => b.querySelectorAll('tbody tr').length - a.querySelectorAll('tbody tr').length);
        table = candidates[0] || null;
      }
      if (!table) return {found:false, headers:[], rows:[], table_class:''};
      const headerRows = [...table.querySelectorAll('thead tr')];
      const headerRow = headerRows.length ? headerRows[headerRows.length - 1] : null;
      const headers = headerRow
        ? [...headerRow.querySelectorAll('th,td')].map(x => (x.textContent || '').trim())
        : [];
      const rows = [...table.querySelectorAll('tbody tr')].filter(tr => {
        const cells = tr.querySelectorAll('td');
        return cells.length > 0 && (tr.hasAttribute('data-href') || tr.querySelector('a[href]'));
      }).map(tr => {
        const cells = [...tr.querySelectorAll('td')].map(td => {
          // Competition/lineup cells contain a code followed by a CSS tooltip.
          // Read the code explicitly so delayed stylesheets cannot change data.
          const spans = [...td.children];
          const source = spans.length === 2 && spans.every(el => el.tagName === 'SPAN')
            ? spans[0] : td;
          return (source.textContent || '').replace(/\\s+/g,' ').trim();
        });
        let href = tr.getAttribute('data-href') || '';
        if (!href) {
          const a = tr.querySelector('a[href]');
          href = a ? a.getAttribute('href') || '' : '';
        }
        return {cells, href};
      });
      return {found:true, headers, rows, table_class:table.className || ''};
    }""")

    if not data.get("found"):
        raise RuntimeError("Target table was not found after the wait completed.")

    headers = data.get("headers") or []
    source_rows = data.get("rows") or []
    keys: list[str] = []
    used = Counter()
    for i, header in enumerate(headers):
        key = slugify_header(header, i, table_name)
        used[key] += 1
        if used[key] > 1:
            key = f"{key}_{used[key]}"
        keys.append(key)

    rows: list[dict[str, Any]] = []
    for source_row in source_rows:
        cells = source_row.get("cells") or []
        if not cells:
            continue
        if len(cells) != len(headers):
            raise RuntimeError(f"{table_name}: row/header width mismatch ({len(cells)} != {len(headers)})")
        row: dict[str, Any] = {}
        for i, value in enumerate(cells):
            key = keys[i] if i < len(keys) else f"column_{i + 1}"
            if key.startswith("_blank") or (key.startswith("column_") and not value):
                continue
            row[key] = value
        href = clean_text(source_row.get("href", ""))
        detail_url = urljoin(page.url, href) if href else ""
        row["detail_url"] = detail_url
        row["match_id"] = match_id_from_url(detail_url)
        row["source_url"] = page.url
        if table_name in {"matches", "absences"}:
            row["minutes_quality"] = "unverified_source_value"
        rows.append(row)

    if not indices_are_contiguous(rows):
        raise RuntimeError(f"{table_name}: missing, duplicate or non-numeric row indices")

    report = {
        "table_found": True,
        "table_class": data.get("table_class", ""),
        "headers": headers,
        "row_count": len(rows),
        "detail_urls": sum(bool(r.get("detail_url")) for r in rows),
        "rows_with_match_id": sum(bool(r.get("match_id")) for r in rows),
        "index_min": None,
        "index_max": None,
        "index_unique": None,
        "index_contiguous_from_1": None,
    }
    index_values = [int(r["index"]) for r in rows if clean_text(r.get("index", "")).isdigit()]
    if index_values:
        report["index_min"] = min(index_values)
        report["index_max"] = max(index_values)
        report["index_unique"] = len(index_values) == len(set(index_values))
        report["index_contiguous_from_1"] = indices_are_contiguous(rows)
    return rows, report


def attach_event_match_ids(
    event_tables: dict[str, list[dict[str, Any]]],
    match_rows: list[dict[str, Any]],
) -> dict[str, dict[str, int]]:
    """Join on exact MessiStats detail ID; use exact match tuple only as safe fallback."""
    match_ids = {
        clean_text(row.get("match_id", ""))
        for row in match_rows
        if clean_text(row.get("match_id", ""))
    }
    matches_by_id: dict[str, list[dict[str, Any]]] = {}
    for row in match_rows:
        matches_by_id.setdefault(clean_text(row.get("match_id")), []).append(row)
    tuple_map: dict[tuple[str, str, str, str], set[str]] = {}
    for row in match_rows:
        mid = clean_text(row.get("match_id", ""))
        key = tuple(clean_text(row.get(k, "")).casefold() for k in ("date", "home_team", "result", "away_team"))
        if mid and all(key):
            tuple_map.setdefault(key, set()).add(mid)

    results: dict[str, dict[str, int]] = {}
    for table_name, rows in event_tables.items():
        linked = missing = ambiguous = conflicts = 0
        for row in rows:
            detail_url = row_detail_url(row)
            mid = match_id_from_url(detail_url)
            if mid:
                row["match_id"] = mid
                if mid in match_ids:
                    matches = matches_by_id[mid]
                    keys = ("date", "home_team", "result", "away_team")
                    if len(matches) == 1 and all(
                        clean_text(row.get(k)).casefold() == clean_text(matches[0].get(k)).casefold()
                        for k in keys
                    ):
                        linked += 1
                    else:
                        conflicts += 1
                else:
                    missing += 1
                continue
            key = tuple(clean_text(row.get(k, "")).casefold() for k in ("date", "home_team", "result", "away_team"))
            candidates = tuple_map.get(key, set()) if all(key) else set()
            if len(candidates) == 1:
                row["match_id"] = next(iter(candidates))
                linked += 1
            elif len(candidates) > 1:
                row["match_id"] = ""
                ambiguous += 1
            else:
                row["match_id"] = ""
                missing += 1
        results[table_name] = {"linked": linked, "unmatched": missing, "ambiguous": ambiguous, "conflicts": conflicts}
    return results


def extract_messi_detail_section(page) -> dict[str, Any]:
    """Read the semantic totals section, including carousel text hidden by CSS."""
    return page.evaluate(r"""() => {
      const text = el => (el?.textContent || '').replace(/\s+/g, ' ').trim();
      const norm = el => text(el).toLowerCase();
      const heading = [...document.querySelectorAll('h1,h2,h3,h4,h5,h6')]
        .find(el => norm(el) === 'messi in this game');
      const empty = {found:false, section_text:'', section_tables:[], stats:{}};
      if (!heading) return empty;
      // Stop at the section boundary; never walk into main/body seeking a table.
      const root = heading.closest('section,article,[role="region"]');
      if (!root || root.querySelector('h2') !== heading) return empty;
      const names = {
        'minutes played':'minutes_played_source', 'goals':'goals',
        'assists given':'assists', 'assists received':'assists_received', 'cards':'cards'
      };
      const stats = {};
      const seen = new Set();
      for (const slide of root.querySelectorAll('.slide')) {
        if (slide.closest('.cloned')) continue;
        const label = slide.querySelector('h3');
        const key = names[norm(label)];
        if (!key) continue;
        const copy = slide.cloneNode(true);
        copy.querySelectorAll('h3').forEach(el => el.remove());
        const value = text(copy);
        if (!/^\d+$/.test(value) || seen.has(key)) return empty;
        stats[key] = value;
        seen.add(key);
      }
      if (seen.size !== Object.keys(names).length) return empty;
      // Construct stable text from the five values, independent of carousel state.
      const sectionText = ['Messi in this game', ...Object.entries(names)
        .map(([label,key]) => `${label} ${stats[key]}`)].join(' | ');
      return {found:true, section_text:sectionText, section_tables:[], stats};
    }""")


def extract_details(page, match_rows: list[dict[str, Any]], out_path: Path, limit: int, resume: bool = True) -> dict[str, Any]:
    unique: dict[str, str] = {}
    for row in match_rows:
        mid = clean_text(row.get("match_id", ""))
        url = row_detail_url(row)
        if mid and url:
            unique.setdefault(mid, url)
    items = list(unique.items())
    if limit == 0:
        return {"requested": 0, "processed": 0, "messi_section_found": 0, "messi_section_missing": 0, "skipped": True}
    if limit > 0:
        items = items[:limit]
    requested = len(items)

    existing = {clean_text(r.get("match_id", "")): r for r in read_csv(out_path)}
    # Do not repeat detail pages that already yielded the requested Messi section.
    # Missing/failed pages remain eligible for a retry on the next run.
    pending = []
    for mid, url in items:
        prior = existing.get(mid, {})
        if (resume and prior.get("detail_schema_version") == DETAIL_SCHEMA_VERSION
                and clean_text(prior.get("messi_section_found", "")).lower() == "true"):
            # v3.2 records claimed success while containing unrelated page content.
            continue
        pending.append((mid, url))
    if limit > 0:
        pending = pending[:limit]
    items = pending

    results: list[dict[str, Any]] = []
    found = missing = errors = 0
    total = len(items)
    for idx, (mid, url) in enumerate(items, start=1):
        try:
            page.goto(url, wait_until="commit", timeout=45_000)
            if match_id_from_url(page.url) != mid:
                raise RuntimeError(f"Detail page redirected to an unexpected match: {page.url}")
            page.locator("body").wait_for(state="attached", timeout=20_000)
            # The detail section may render after the initial document commit.
            try:
                page.wait_for_function("""() => document.querySelectorAll('section#totals .slide').length >= 5""", timeout=15_000)
            except PlaywrightTimeoutError:
                pass
            section = extract_messi_detail_section(page)
            record = {
                "match_id": mid,
                "detail_url": url,
                "messi_section_found": bool(section.get("found")),
                "messi_section_text": clean_text(section.get("section_text", "")),
                "messi_section_tables_json": json.dumps(section.get("section_tables", []), ensure_ascii=False),
                "detail_schema_version": DETAIL_SCHEMA_VERSION,
                **section.get("stats", {}),
                "minutes_quality": "unverified_source_value",
                "source_url": page.url,
            }
            results.append(record)
            if record["messi_section_found"]:
                found += 1
            else:
                missing += 1
        except Exception as exc:
            errors += 1
            results.append({
                "match_id": mid,
                "detail_url": url,
                "messi_section_found": False,
                "messi_section_text": "",
                "messi_section_tables_json": "[]",
                "detail_schema_version": DETAIL_SCHEMA_VERSION,
                "source_url": "",
                "error": str(exc),
            })
        print(f"    Detail {idx}/{total}: match_id={mid}, Messi section={'yes' if results[-1]['messi_section_found'] else 'no'}")
        # Save a checkpoint after every page so an interruption does not discard completed work.
        existing[mid] = results[-1]
        write_csv(out_path, list(existing.values()))
        try:
            page.wait_for_timeout(350)
        except Exception:
            pass

    return {
        "requested": requested,
        "reused": requested - len(items),
        "processed": len(results),
        "messi_section_found": found,
        "messi_section_missing": missing,
        "errors": errors,
        "note": "Only the explicitly titled Messi in this game section is exported.",
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Build a MessiStats match-by-match dataset (headless Chrome).")
    parser.add_argument("--output", default=".", help="Output folder (default: current working directory)")
    parser.add_argument("--details-limit", type=int, default=3,
                        help="Number of match detail pages to test (default: 3); 0=skip; -1=all")
    cache = parser.add_mutually_exclusive_group()
    cache.add_argument("--resume", action="store_true", help="Explicitly reuse indexed CSVs (may be stale)")
    cache.add_argument("--no-resume", action="store_true", help="Re-fetch tables (the default)")
    parser.add_argument("--browser-path", help="Optional Chrome/Chromium executable path")
    parser.add_argument("--validate-only", action="store_true", help="Check existing CSVs without opening a browser")
    args = parser.parse_args()
    if args.details_limit < -1:
        parser.error("--details-limit must be -1 or a non-negative number")

    output_dir = Path(args.output).expanduser().resolve()
    output_dir.mkdir(parents=True, exist_ok=True)
    if args.validate_only:
        from validate_dataset import load_dataset
        validation = validate_dataset(load_dataset(output_dir))
        (output_dir / "validation_report.json").write_text(json.dumps(validation, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"Validation: {validation['checks']} checks; {len(validation['errors'])} errors")
        return 0 if validation["ok"] else 1
    report: dict[str, Any] = {
        "script_version": VERSION,
        "source": BASE_URL,
        "source_credit_required": "www.messistats.com",
        "started_at_utc": utc_now(),
        "browser": "Installed Google Chrome, headless=True",
        "resume_enabled": args.resume,
        "tables": {},
        "warnings": [],
    }

    all_rows: dict[str, list[dict[str, Any]]] = {}
    table_reports: dict[str, dict[str, Any]] = {}

    join_report: dict[str, Any] = {}
    details_report: dict[str, Any] = {}
    if args.resume:
        report["warnings"].append("Explicit --resume: contiguous indices do not establish freshness or completeness of the source.")

    try:
        with sync_playwright() as p:
            executable = args.browser_path or (CHROME_PATH if Path(CHROME_PATH).is_file() else
                shutil.which("google-chrome") or shutil.which("chromium") or shutil.which("chromium-browser"))
            browser = p.chromium.launch(
                headless=True,
                executable_path=executable,
                args=["--disable-dev-shm-usage", "--no-first-run", "--no-default-browser-check"],
            )
            context = browser.new_context(
                viewport={"width": 1440, "height": 1000},
                locale="en-US",
                ignore_https_errors=False,
            )
            page = context.new_page()
            page.set_default_timeout(20_000)

            for table_name, path in TABLES.items():
                output_path = output_dir / OUTPUT_NAMES[table_name]
                old_rows = prepare_existing_rows(read_csv(output_path), table_name)
                can_resume = (
                    args.resume
                    and bool(old_rows)
                    and indices_are_contiguous(old_rows)
                )
                if can_resume:
                    all_rows[table_name] = old_rows
                    table_reports[table_name] = {
                        "status": "reused_indexed_csv_unverified_freshness",
                        "row_count": len(old_rows),
                        "output_rows": len(old_rows),
                        "index_contiguous_from_1": True,
                        "url": BASE_URL + path,
                    }
                    write_csv(output_path, old_rows)
                    print(f"[REUSE] {table_name}: {len(old_rows)} rows (freshness not checked)")
                    continue

                url = BASE_URL + path
                print(f"[FETCH] {table_name}: {url}")
                nav = navigate_until_table(page, url, retries=3)
                if not nav.get("ok"):
                    message = nav.get("error", "Unknown navigation/table error")
                    table_reports[table_name] = {"status": "failed", "error": message, "output_rows": 0, "url": url}
                    report["warnings"].append(f"{table_name}: {message}")
                    if old_rows:
                        all_rows[table_name] = old_rows
                        table_reports[table_name]["previous_csv_preserved_rows"] = len(old_rows)
                    print(f"[FAIL] {table_name}: {message[:500]}")
                    continue

                try:
                    season_fix = enforce_all_seasons(page, table_name)
                    filters = capture_filter_state(page)
                    verify_filters(filters, table_name)
                    rows, table_report = extract_current_table(page, table_name)
                    table_report.update({
                        "all_seasons_enforcement": season_fix,
                        "status": "success",
                        "url": page.url,
                        "navigation_attempt": nav.get("attempt"),
                        "navigation_note": nav.get("navigation_note", ""),
                        "all_filter_state": filters,
                    })
                    if table_name == "matches":
                        for row in rows:
                            row["minutes_quality"] = "unverified_source_value"
                    if rows:
                        write_csv(output_path, rows)
                    elif old_rows:
                        rows = old_rows
                        table_report["status"] = "empty_fetch_kept_previous_csv"
                    table_report["output_rows"] = len(rows)
                    all_rows[table_name] = rows
                    table_reports[table_name] = table_report
                    print(f"[OK] {table_name}: {len(rows)} rows; detail IDs: {table_report.get('rows_with_match_id', 0)}")
                except Exception as exc:
                    message = str(exc)
                    table_reports[table_name] = {"status": "failed", "error": message, "output_rows": 0, "url": page.url}
                    report["warnings"].append(f"{table_name}: {message}")
                    if old_rows:
                        all_rows[table_name] = old_rows
                        table_reports[table_name]["previous_csv_preserved_rows"] = len(old_rows)
                    print(f"[FAIL] {table_name}: {message}")

            # Ensure all CSVs in this run have match_id values when their row links allow it.
            match_rows = all_rows.get("matches", [])
            event_tables = {
                name: all_rows.get(name, [])
                for name in ("goals", "assists", "assists_received", "penalties")
            }
            join_report = attach_event_match_ids(event_tables, match_rows)
            for name, rows in event_tables.items():
                if rows:
                    write_csv(output_dir / OUTPUT_NAMES[name], rows)

            if match_rows:
                # Persist the normalized source ID and preserve source minutes as unverified.
                for row in match_rows:
                    if not clean_text(row.get("match_id", "")):
                        row["match_id"] = match_id_from_url(row_detail_url(row))
                    row["minutes_quality"] = "unverified_source_value"
                write_csv(output_dir / OUTPUT_NAMES["matches"], match_rows)

            match_detail_path = output_dir / OUTPUT_NAMES["match_details"]
            details_report = extract_details(page, match_rows, match_detail_path, args.details_limit, resume=args.resume) if match_rows else {
                "requested": 0, "processed": 0, "messi_section_found": 0,
                "messi_section_missing": 0, "note": "Skipped because match rows are unavailable."
            }
            browser.close()

    except Exception as exc:
        report["fatal_error"] = str(exc)
        report["warnings"].append(f"fatal: {exc}")
        print(f"[FATAL] {exc}", file=sys.stderr)
        table_reports = table_reports or {}
        join_report = {}
        details_report = {"processed": 0}

    report["tables"] = table_reports
    report["event_match_id_join"] = join_report
    report["match_details"] = details_report
    validation_rows = dict(all_rows)
    validation_rows["match_details"] = read_csv(output_dir / OUTPUT_NAMES["match_details"])
    integrity = validate_dataset(validation_rows)
    report["integrity"] = integrity
    (output_dir / "validation_report.json").write_text(json.dumps(integrity, ensure_ascii=False, indent=2), encoding="utf-8")
    report["validation"] = {
        "matches_rows": len(all_rows.get("matches", [])),
        "matches_with_match_id": sum(bool(r.get("match_id")) for r in all_rows.get("matches", [])),
        "goals_rows": len(all_rows.get("goals", [])),
        "assists_rows": len(all_rows.get("assists", [])),
        "assists_received_rows": len(all_rows.get("assists_received", [])),
        "penalties_rows": len(all_rows.get("penalties", [])),
        "absences_rows": len(all_rows.get("absences", [])),
        "minutes_policy": "minutes_played_source is retained but explicitly unverified; replace from a reliable independent source before analysis.",
        "important": "A continuous index sequence checks row-index coverage only; it does not prove factual correctness.",
    }
    report["finished_at_utc"] = utc_now()
    report_path = output_dir / "extraction_report_v3_2.json"
    report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    print("\nFinished.")
    print(f"Report: {report_path}")
    print(f"Output folder: {output_dir}")
    print("Source credit: www.messistats.com")
    failed = any(r.get("status") in {"failed", "empty_fetch_kept_previous_csv"} for r in table_reports.values())
    failed = failed or any(details_report.get(k, 0) for k in ("errors", "messi_section_missing"))
    return 1 if report.get("fatal_error") or failed or not integrity["ok"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
