"""One-off helper: fetch Wikidata type information for the classes your events use.

1. Caches the superclass (P279) chain of every class in the database's
   class_parents table, the same cache `python3 -m anthology reclassify` uses,
   so reclassify won't need to fetch it again.
2. Saves each class's English label and description, with how many events
   use it, to data/class_info.json for reviewing exclusions and domain mappings.

It doesn't change any events. Safe to stop and re-run: finished work is kept.
Run from the project folder:  python3 scripts/fetch_class_info.py
"""

import json
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from anthology import db  # noqa: E402
from anthology.cli import make_client  # noqa: E402
from anthology.config import load_settings  # noqa: E402
from anthology.hierarchy import ClassHierarchy  # noqa: E402

API = "https://www.wikidata.org/w/api.php"
OUT = Path(__file__).resolve().parent.parent / "data" / "class_info.json"


def main() -> None:
    settings = load_settings()
    conn = db.connect(settings.database)
    client = make_client(settings)

    usage: Counter = Counter()
    tier12: Counter = Counter()
    for row in conn.execute("SELECT classes, tier FROM events"):
        for c in json.loads(row["classes"] or "[]"):
            usage[c] += 1
            if row["tier"] in (1, 2):
                tier12[c] += 1
    used = sorted(usage)
    print(f"{len(used)} classes used by events")

    hierarchy = ClassHierarchy(conn, persist=True, batch_size=50)
    step = 250
    for i in range(0, len(used), step):
        hierarchy.ensure(client, used[i:i + step])
        print(f"hierarchy: {min(i + step, len(used))}/{len(used)} classes "
              f"({len(hierarchy.parents)} cached incl. ancestors)", flush=True)

    info = json.loads(OUT.read_text()) if OUT.exists() else {}
    all_classes = sorted(hierarchy.parents)
    todo = [q for q in all_classes if q not in info]
    print(f"labels: {len(todo)} to fetch")
    for i in range(0, len(todo), 50):
        chunk = todo[i:i + 50]
        data = client.request_json(API, params={
            "action": "wbgetentities", "ids": "|".join(chunk),
            "props": "labels|descriptions", "languages": "en", "format": "json",
        })
        for q in chunk:
            ent = data.get("entities", {}).get(q, {})
            info[q] = {
                "label": ent.get("labels", {}).get("en", {}).get("value"),
                "description": ent.get("descriptions", {}).get("en", {}).get("value"),
            }
        if (i // 50) % 20 == 0 or i + 50 >= len(todo):
            OUT.write_text(json.dumps(info, ensure_ascii=False))
            print(f"labels: {min(i + 50, len(todo))}/{len(todo)}", flush=True)

    for q in all_classes:
        info.setdefault(q, {})
        info[q]["parents"] = hierarchy.parents.get(q, [])
        info[q]["events"] = usage.get(q, 0)
        info[q]["tier12"] = tier12.get(q, 0)
    OUT.write_text(json.dumps(info, ensure_ascii=False))
    print(f"done: {len(info)} classes written to {OUT}")


if __name__ == "__main__":
    main()
