"""Show feedback people left on the web page, newest first.

    python show_feedback.py            reports and thumbs-down only
    python show_feedback.py --all      also thumbs-up
    python show_feedback.py -n 50      show up to 50 (default 20)
"""

import argparse
import json
from pathlib import Path


FEEDBACK_FILE = Path(__file__).resolve().parent / ".private" / "feedback.jsonl"
LABELS = {"report": "REPORTED WRONG INFO", "down": "Not helpful", "up": "Helpful"}


def read_feedback() -> list[dict]:
    if not FEEDBACK_FILE.exists():
        return []
    items = []
    for line in FEEDBACK_FILE.read_text(encoding="utf-8").splitlines():
        try:
            items.append(json.loads(line))
        except ValueError:
            continue  # skip a damaged line instead of stopping
    return items


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--all", action="store_true", help="include thumbs-up")
    parser.add_argument("-n", type=int, default=20, help="how many to show")
    args = parser.parse_args()

    items = [item for item in read_feedback() if args.all or item.get("rating") != "up"]
    if not items:
        print("No feedback yet." if not FEEDBACK_FILE.exists() else "Nothing to show.")
        return 0
    counts = {rating: sum(item.get("rating") == rating for item in read_feedback()) for rating in LABELS}
    print(f"Total: {counts['report']} reports, {counts['down']} not helpful, {counts['up']} helpful\n")
    for item in reversed(items[-args.n:]):
        print(f"[{item.get('received', '?')[:16].replace('T', ' ')}] {LABELS.get(item.get('rating'), '?')}")
        print(f"  Question: {item.get('question', '')}")
        answer = " ".join(item.get("answer", "").split())
        print(f"  Answer:   {answer[:300]}{'…' if len(answer) > 300 else ''}")
        if item.get("note"):
            print(f"  Note:     {item['note']}")
        for source in item.get("sources", []):
            row = f", row {source['row']}" if source.get("row") else ""
            print(f"  Source [{source.get('number')}]: {source.get('source')}{row}")
        print()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
