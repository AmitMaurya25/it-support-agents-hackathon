"""Part 1 demo: python -m scripts.search_kb "VPN connects but I can't open internal sites" [--thread T1]"""
import argparse
from app.retriever import KBIndex, citation_label

ap = argparse.ArgumentParser()
ap.add_argument("query")
ap.add_argument("--thread", default=None)
ap.add_argument("-k", type=int, default=4)
a = ap.parse_args()
for d in KBIndex().search(a.query, a.k, a.thread):
    print(f"[{d.score:.2f}] {citation_label(d):<28} {d.text[:110].replace(chr(10), ' ')}")
