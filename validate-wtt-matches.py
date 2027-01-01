#!/usr/bin/env python3
"""Validate downloaded WTT match JSONs in data/wtt_matches/.

For every non-final knockout/qualification match in a tournament, the winner
must appear in a strictly later stage of the same sub-event unless the player
was disqualified, injured, retired, or withdrew (or the match had no winner due
to a double walkover / IRM).

Reports every broken progression link per tournament. If a tournament has
downloaded matches and zero broken links, it is valid.
"""

import argparse
import collections
import glob
import json
import os
import re
import sys
from typing import Any, Dict, List, Optional, Tuple

import pandas as pd

MATCHES_ROOT = "data/wtt_matches"
TOURNAMENTS_TSV = "data/tournaments_wtt.tsv"

# Ordering of progression stages within a sub-event (higher = later round).
STAGE_ORDER: Dict[str, int] = {
    "GP": 10,
    "RND1": 20,
    "RND2": 25,
    "RND3": 30,
    "RND4": 35,
    "QER0": 40,
    "QER": 45,
    "R256": 50,
    "R128": 60,
    "R64": 70,
    "R32": 80,
    "R16": 90,
    "8FNL": 90,
    "QFNL": 100,
    "SFNL": 110,
    "FNL": 120,
}

# Stages that are terminal or outside the main progression to FNL.
TERMINAL_STAGES = {"FNL", "34", "56", "78", "910", "1112", "1314", "1616"}
NON_KNOCKOUT_PREFIXES = ("GP", "CON")
PLACEMENT_STAGES = {"58", "912", "916"}

# IRM / score markers indicating disqualification, injury, retirement, or withdrawal.
EXEMPT_MARKERS = ("WO", "W/O", "INJ", "DSQ", "DNS", "RET", "WD", "DNF")

# Matches leading "X-Y" overall score, while rejecting comma-separated game lists like "0-0,0-0,0-0".
SCORE_RE = re.compile(r"^\s*(\d+)\s*-\s*(\d+)(?:\s|$|\()")
GAME_LIST_RE = re.compile(r"^\s*\d+\s*-\s*\d+\s*,")


def load_event_names() -> Dict[str, str]:
    names: Dict[str, str] = {}
    if os.path.exists(TOURNAMENTS_TSV):
        try:
            tf = pd.read_csv(TOURNAMENTS_TSV, sep="\t")
            for row in tf.itertuples():
                names[str(row.EventId)] = str(row.EventName)
        except Exception:
            pass
    return names


def stage_order(stage: str) -> int:
    if stage.startswith("GP"):
        return STAGE_ORDER["GP"]
    return STAGE_ORDER.get(stage, -1)


def comp_key(comp: Optional[Dict[str, Any]]) -> Optional[str]:
    if not comp:
        return None
    cid = comp.get("competitiorId")
    if cid is not None and str(cid).strip():
        return str(cid).strip()
    players = comp.get("players") or []
    ids = sorted(str(p.get("playerId")) for p in players if p.get("playerId"))
    return "|".join(ids) if ids else None


def comp_label(comp: Optional[Dict[str, Any]]) -> str:
    if not comp:
        return "UNKNOWN"
    name = comp.get("competitiorName") or "UNKNOWN"
    cid = comp_key(comp) or "?"
    return f"{name} ({cid})"


def extract_exempt_marker(text: Optional[str]) -> Optional[str]:
    if not text:
        return None
    upper = str(text).upper()
    for marker in EXEMPT_MARKERS:
        if re.search(rf"(?<![A-Z]){re.escape(marker)}(?![A-Z])", upper):
            return marker
    return None


def parse_winner_and_status(
    m: Dict[str, Any],
) -> Tuple[Optional[Dict[str, Any]], Optional[Dict[str, Any]], Optional[str], Optional[str]]:
    """Return (winner_comp, loser_comp, score_str, exempt_marker)."""
    comps = m.get("competitiors") or []
    if len(comps) < 2:
        return None, None, None, None

    overall = m.get("overallScores")
    res_overall = m.get("resultOverallScores")

    marker = (
        extract_exempt_marker(overall)
        or extract_exempt_marker(res_overall)
        or extract_exempt_marker(comps[0].get("irm"))
        or extract_exempt_marker(comps[1].get("irm"))
    )

    # Prefer overallScores over resultOverallScores (team matches can have bogus resultOverallScores).
    for field in (overall, res_overall):
        if not field:
            continue
        s = str(field).strip()
        if GAME_LIST_RE.match(s):
            continue
        match = SCORE_RE.match(s)
        if match:
            s0, s1 = int(match.group(1)), int(match.group(2))
            if s0 != s1:
                winner_idx = 0 if s0 > s1 else 1
                return comps[winner_idx], comps[1 - winner_idx], s, marker

    # Fallback: derive match winner from gameScores / resultsGameScores when overallScores is "0-0".
    for gfield in (m.get("gameScores"), m.get("resultsGameScores")):
        if not gfield:
            continue
        g0 = g1 = 0
        for part in str(gfield).split(","):
            gm = re.match(r"^\s*(\d+)\s*-\s*(\d+)\s*$", part)
            if gm:
                a, b = int(gm.group(1)), int(gm.group(2))
                if a > b:
                    g0 += 1
                elif b > a:
                    g1 += 1
        if g0 != g1:
            winner_idx = 0 if g0 > g1 else 1
            return comps[winner_idx], comps[1 - winner_idx], f"{g0}-{g1} (from games)", marker

    return None, None, str(overall or res_overall or ""), marker


def validate_event(event_id: str, event_name: Optional[str] = None) -> Dict[str, Any]:
    event_dir = os.path.join(MATCHES_ROOT, str(event_id))
    meta_path = os.path.join(event_dir, "metadata.json")
    if not event_name and os.path.exists(meta_path):
        try:
            meta = json.load(open(meta_path, encoding="utf-8"))
            event_name = meta.get("event_name")
        except Exception:
            pass

    json_files = sorted(
        p for p in glob.glob(os.path.join(event_dir, "*.json"))
        if os.path.basename(p) != "metadata.json"
    )

    broken_links: List[Dict[str, Any]] = []
    if not json_files:
        broken_links.append({
            "type": "empty_tournament",
            "message": "No match JSON files downloaded",
        })
        return {
            "event_id": str(event_id),
            "event_name": event_name or f"Event {event_id}",
            "match_count": 0,
            "valid": False,
            "broken_links": broken_links,
        }

    matches_by_sub: Dict[str, List[Dict[str, Any]]] = collections.defaultdict(list)

    for path in json_files:
        try:
            with open(path, encoding="utf-8") as f:
                raw = json.load(f)
        except Exception as exc:
            broken_links.append({
                "type": "invalid_json",
                "file": os.path.basename(path),
                "message": f"Failed to parse JSON: {exc}",
            })
            continue

        m = raw.get("match_card") or raw
        doc = raw.get("documentCode") or m.get("documentCode") or os.path.basename(path)[:-5]
        file_event_id = m.get("eventId") or raw.get("eventId")

        if file_event_id is not None and str(file_event_id) != str(event_id):
            broken_links.append({
                "type": "mismatched_event_id",
                "doc": doc,
                "message": f"Match file has eventId={file_event_id}, expected {event_id}",
            })

        if m.get("resultStatus") == "LIVE":
            broken_links.append({
                "type": "live_match",
                "doc": doc,
                "message": "Match resultStatus is LIVE (unfinished)",
            })

        sub = doc[:15].rstrip("-")
        stage = doc[22:26].rstrip("-")
        winner, loser, score_str, marker = parse_winner_and_status(m)
        comps = m.get("competitiors") or []

        matches_by_sub[sub].append({
            "doc": doc,
            "stage": stage,
            "order": stage_order(stage),
            "winner": winner,
            "loser": loser,
            "winner_key": comp_key(winner),
            "comp_keys": [comp_key(c) for c in comps],
            "score": score_str,
            "marker": marker,
        })

    for sub, mlist in sorted(matches_by_sub.items()):
        # Map each competitor key to all (stage_order, stage, doc) appearances in this sub-event.
        appearances: Dict[str, List[Tuple[int, str, str]]] = collections.defaultdict(list)
        for item in mlist:
            for ck in item["comp_keys"]:
                if ck:
                    appearances[ck].append((item["order"], item["stage"], item["doc"]))

        for item in sorted(mlist, key=lambda x: (x["order"], x["doc"])):
            st = item["stage"]
            if (
                st in TERMINAL_STAGES
                or st in PLACEMENT_STAGES
                or any(st.startswith(pref) for pref in NON_KNOCKOUT_PREFIXES)
                or item["order"] < 0
            ):
                continue

            winner = item["winner"]
            wk = item["winner_key"]

            if not winner or not wk:
                # Double walkover / injury / disqualification with no winner is exempt.
                if item["marker"] in EXEMPT_MARKERS:
                    continue
                broken_links.append({
                    "type": "missing_winner",
                    "sub_event": sub,
                    "stage": st,
                    "doc": item["doc"],
                    "score": item["score"],
                    "message": f"{sub} {st} ({item['doc']}): could not determine winner (score={item['score']!r})",
                })
                continue

            # If the winner themselves has an exempt IRM (e.g. DSQ/INJ/WO/DNS/RET/WD), exempt them.
            winner_irm = extract_exempt_marker(winner.get("irm"))
            if winner_irm in EXEMPT_MARKERS:
                continue

            later_matches = [
                app for app in appearances[wk] if app[0] > item["order"]
            ]
            if not later_matches:
                broken_links.append({
                    "type": "missing_next_match",
                    "sub_event": sub,
                    "stage": st,
                    "doc": item["doc"],
                    "winner": comp_label(winner),
                    "loser": comp_label(item["loser"]),
                    "score": item["score"],
                    "message": (
                        f"{sub} {st} ({item['doc']}): winner {comp_label(winner)} "
                        f"defeated {comp_label(item['loser'])} ({item['score']}) "
                        f"but has no subsequent match in a later stage"
                    ),
                })

    return {
        "event_id": str(event_id),
        "event_name": event_name or f"Event {event_id}",
        "match_count": len(json_files),
        "valid": len(broken_links) == 0,
        "broken_links": broken_links,
    }


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Validate WTT match downloads by checking winner progression links."
    )
    parser.add_argument(
        "event_ids",
        nargs="*",
        help="Specific event IDs to validate (defaults to all directories in data/wtt_matches).",
    )
    parser.add_argument(
        "--only-invalid",
        action="store_true",
        help="Only print invalid tournaments.",
    )
    parser.add_argument(
        "--recent",
        type=int,
        default=None,
        help="Validate only the N highest event IDs.",
    )
    parser.add_argument(
        "--json",
        dest="as_json",
        action="store_true",
        help="Output results as JSON.",
    )
    args = parser.parse_args()

    event_names = load_event_names()

    if args.event_ids:
        event_ids = [str(eid) for eid in args.event_ids]
    else:
        event_ids = sorted(
            (
                os.path.basename(d)
                for d in glob.glob(os.path.join(MATCHES_ROOT, "*"))
                if os.path.isdir(d)
            ),
            key=lambda x: int(x) if x.isdigit() else 0,
        )
        if args.recent is not None:
            event_ids = event_ids[-args.recent:]

    results = [validate_event(eid, event_names.get(eid)) for eid in event_ids]
    valid_count = sum(1 for r in results if r["valid"])
    invalid_count = len(results) - valid_count

    if args.as_json:
        output = [r for r in results if not (args.only_invalid and r["valid"])]
        print(json.dumps(output, indent=2, ensure_ascii=False))
    else:
        for r in results:
            if r["valid"]:
                if not args.only_invalid:
                    print(f"[VALID]   Event {r['event_id']} ({r['event_name']}) - {r['match_count']} matches")
            else:
                print(
                    f"[INVALID] Event {r['event_id']} ({r['event_name']}) - "
                    f"{r['match_count']} matches, {len(r['broken_links'])} broken link(s):"
                )
                for bl in r["broken_links"]:
                    print(f"    - {bl['message']}")

        print(f"\nSummary: {valid_count} valid, {invalid_count} invalid ({len(results)} total)")

    return 0 if invalid_count == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
