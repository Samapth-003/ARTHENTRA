"""Compare search methods on questions whose right evidence is known. Writes docs/RETRIEVAL.md."""

from __future__ import annotations

import sys
from importlib.util import find_spec

from arthanetra.db import session_scope
from arthanetra.research import retrieval
from arthanetra.settings import ROOT

# question, sector, text that the right evidence must contain
QUESTIONS = [
    ("Who is the new head of BSNL?", "telecom.mobile_access", "Tarun Chhabra"),
    ("Which firm won the BSNL 4G order in West India?", "telecom.mobile_access", "ITI wins"),
    ("When did Jio Platforms go public?", "telecom.mobile_access", "Jio Platforms lists"),
    ("Airtel average revenue per user September quarter", "telecom.mobile_access", "ARPU of"),
    ("Vodafone Idea network expansion plan", "telecom.mobile_access", "finish its 4G rollout"),
    ("Complaint about blocked number portability", "telecom.mobile_access", "blocking number porting"),
    ("Regulator splits machine connections from phones", "telecom.mobile_access", "separates mobile from M2M"),
    ("Jio mobile subscriptions November 2026", "telecom.mobile_access", "487,039,424 mobile"),
    ("Total business of public sector banks", "banking.psu", "301.6 lakh crore"),
    ("SBI quarterly results", "banking.psu", "SBI reports"),
    ("Kandla port cargo growth over last year", "ports.major", "33.87%"),
    ("Mumbai Port tonnes November 2026", "ports.major", "Mumbai Port: 7,709,902"),
    ("New Kerala transshipment port in ministry data", "ports.non_major", "Vizhinjam"),
    ("Luxury Worli project sales", "realty.developers", "Three Sixty North"),
]


def score(session, method: str) -> tuple[int, int, float]:
    first = top3 = 0
    reciprocal = 0.0
    for question, sector, expected in QUESTIONS:
        found = retrieval.search(session, question, sector, limit=10, method=method)
        rank = next((i for i, e in enumerate(found, 1) if expected.lower() in e.text.lower()), None)
        first += rank == 1
        top3 += rank is not None and rank <= 3
        reciprocal += 1 / rank if rank else 0
    return first, top3, reciprocal / len(QUESTIONS)


def main() -> None:
    methods = ["keyword", "latent"] + (["minilm"] if find_spec("sentence_transformers") and find_spec("faiss") else [])
    names = {"keyword": "Keyword (BM25), the default", "latent": "Local latent semantic", "minilm": "MiniLM with FAISS"}
    lines = [
        "# Search comparison",
        "",
        f"{len(QUESTIONS)} hand-written questions with known evidence, some worded unlike "
        "the source on purpose. Written with `python scripts/evaluate_retrieval.py`.",
        "",
        "| Method | Right answer first | In the first three | Mean reciprocal rank |",
        "|---|---:|---:|---:|",
    ]
    with session_scope() as session:
        for method in methods:
            first, top3, reciprocal = score(session, method)
            lines.append(
                f"| {names[method]} | {first} of {len(QUESTIONS)} | {top3} of {len(QUESTIONS)} | {reciprocal:.2f} |"
            )
    if "minilm" not in methods:
        lines += [
            "",
            'MiniLM was not measured here. Install it with `pip install -e ".[semantic]"` and run this again.',
        ]
    lines += ["", "The question set is small, so treat close results as equal."]
    text = "\n".join(lines) + "\n"
    (ROOT / "docs" / "RETRIEVAL.md").write_text(text, encoding="utf-8")
    sys.stdout.write(text)


if __name__ == "__main__":
    main()
