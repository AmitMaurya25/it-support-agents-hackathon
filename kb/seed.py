"""Seed the global KB: 40 Q&A -> kb/articles/KBxxxx.md (template shape) -> vector index (one chunk per section).
Usage:  python -m kb.seed [--reset]
Citations then look like 'KB0008 §2' (section numbers match the article sections below)."""
import argparse
import csv
from app.config import settings
from app.retriever import KBIndex, GLOBAL

ESC = {
    "direct": "If these steps don't fix it, raise a ticket in IT Assist and mention what you tried.",
    "clarify": "Confirm the missing detail first ({note}); if it still fails after the steps, raise a ticket.",
    "escalate": "This needs approval or a privileged action. Raise a ticket; IT will complete it after checks.",
    "urgent": "Raise a ticket right away (priority P2 or higher) because of the urgency or wide impact.",
}


def article_md(r: dict) -> tuple[str, list[tuple[str, str]]]:
    note = r["note"] or "your operating system, device and exact error"
    esc = ESC.get(r["flow_tested"], ESC["direct"]).format(note=note)
    sections = [
        ("§1", f"Symptoms: {r['question']}\nCategory: {r['category']}. Applies to: {r['applies_to']}."),
        ("§2", f"Resolution: {r['answer']}"),
        ("§3", f"Escalate if: {esc}"),
    ]
    md = (f"# {r['kb_id']}: {r['question']}\n\nApplies to: {r['applies_to']}  \nCategory: {r['category']}  \n"
          f"Flow tested: {r['flow_tested']}\n\n" + "\n\n".join(f"## {s} {t.split(':', 1)[0]}\n{t.split(':', 1)[1].strip()}" for s, t in sections) + "\n")
    return md, sections


def main(reset: bool = False) -> int:
    rows = list(csv.DictReader(open(settings.kb_dir / "seed_qa.csv", encoding="utf-8")))
    idx = KBIndex()
    if reset:
        idx.reset(GLOBAL)
    art_dir = settings.kb_dir / "articles"
    art_dir.mkdir(exist_ok=True)
    chunks = []
    for r in rows:
        md, sections = article_md(r)
        (art_dir / f"{r['kb_id']}.md").write_text(md, encoding="utf-8")
        for s, text in sections:
            chunks.append({"id": f"{r['kb_id']}:{s}", "text": f"{r['question']}\n{text}",
                           "meta": {"source_id": r["kb_id"], "section": s, "title": r["question"], "category": r["category"],
                                    "flow_tested": r["flow_tested"], "applies_to": r["applies_to"]}})
    from app.tools.kb import load_published_chunks  # approved articles survive a reset
    published = load_published_chunks()
    idx.add(GLOBAL, chunks + published)
    if published:
        print(f"Re-indexed {len({c['meta']['source_id'] for c in published})} published article(s).")
    print(f"Seeded {len(rows)} articles / {len(chunks)} chunks into '{GLOBAL}' (total {idx.count()}).")
    return len(rows)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--reset", action="store_true")
    main(ap.parse_args().reset)
