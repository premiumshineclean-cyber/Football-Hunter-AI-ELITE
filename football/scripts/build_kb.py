"""Merge per-video notes into kb/knowledge_base.json (with titles and topics) and print stats."""
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
meta = {}
for line in (ROOT / "kb/video_list.tsv").read_text().splitlines():
    vid, topic, title = line.split("\t", 2)
    meta[vid] = {"topic": topic, "title": title}

videos, rules, formulas, warns = [], [], [], []
for f in sorted((ROOT / "kb/videos").glob("notes_b*.jsonl")):
    for line in f.read_text().splitlines():
        d = json.loads(line)
        d.update(meta.get(d["id"], {}))
        d["url"] = f"https://www.youtube.com/watch?v={d['id']}"
        videos.append(d)
        if d.get("q", 0) >= 3:
            rules += [{"rule": r, "topic": d.get("topic"), "src": d["id"]} for r in d.get("rules", [])]
            formulas += [{"formula": x, "src": d["id"]} for x in d.get("formulas", [])]
        warns += [{"warning": w, "src": d["id"]} for w in d.get("warn", [])]

kb = {
    "about": "Key points from 100 statistical-betting videos, filler removed. q = usefulness 1-5.",
    "stats": {"videos": len(videos), "useful_q3plus": sum(v["q"] >= 3 for v in videos),
              "skipped": sum(1 for v in videos if v.get("skip"))},
    "rules": rules, "formulas": formulas, "red_flags": warns,
    "videos": sorted(videos, key=lambda v: (-v["q"], v.get("topic", ""))),
}
(ROOT / "kb/knowledge_base.json").write_text(json.dumps(kb, indent=1, ensure_ascii=False))
print(json.dumps(kb["stats"]), "rules:", len(rules), "formulas:", len(formulas))
