"""Offline FAQ regression report. Run as a standalone process."""
import argparse
import hashlib
import json
from pathlib import Path
from statistics import mean

from app.eval.answer_eval import evaluate

DATA = Path(__file__).with_name("quality_cases.json")


def benchmark(dataset, k):
    cases = dataset["cases"]
    docs = dataset["passages"]
    keys = {(t, key) for t, key, _ in docs}
    if not cases or len(keys) != len(docs) or len({c["id"] for c in cases}) != len(cases):
        raise ValueError("Empty suite or duplicate IDs")
    queries = []
    for c in cases:
        sources, terms = c["sources"], c["terms"]
        if (not c["question"].strip() or bool(sources) != bool(terms)
                or any((c["tenant"], s) not in keys for s in sources)
                or any(not term.strip() for term in terms)):
            raise ValueError(f"Invalid labels for {c['id']}")
        queries.append((c["tenant"], c["question"], sources))
    rows = evaluate(cases=queries, passages=docs, top_n=k, details=True)["cases"]
    for c, row in zip(cases, rows):
        score(c, row)
    positives = [r for r in rows if r["expected_sources"]]
    negatives = [r for r in rows if not r["expected_sources"]]
    avg = lambda items, key: round(mean(r[key] for r in items), 4) if items else None
    total = sum(r["citations"] for r in rows)
    metrics = {
        "cases": len(rows), "answerable": len(positives),
        f"hit@{k}": avg(positives, "hit"), f"recall@{k}": avg(positives, "recall"),
        f"mrr@{k}": avg(positives, "rr"), "term_coverage": avg(positives, "coverage"),
        "decision_accuracy": avg(rows, "decision_correct"),
        "correct_abstention_rate": avg(negatives, "decision_correct"),
        "citation_replay_rate": round(sum(r["verified_citations"] for r in rows)/total, 4) if total else None,
        "failed": sum(bool(r["errors"]) for r in rows),
    }
    return {"k": k, "metrics": metrics, "rows": rows}


def score(case, row):
    expected = set(case["sources"])
    ranked = row["ranked"]
    actual = set(row["actual_sources"])
    errors = []
    row.update(id=case["id"], errors=errors, missing_docs=sorted(expected-set(ranked)))
    if expected:
        rank = next((i for i, key in enumerate(ranked, 1) if key in expected), None)
        missing = [t for t in case["terms"] if not row["answered"] or t not in row["answer"]]
        row.update(hit=int(bool(rank)), rr=1/rank if rank else 0,
                   recall=len(expected.intersection(ranked))/len(expected),
                   missing_terms=missing, coverage=1-len(missing)/len(case["terms"]))
        if row["missing_docs"]:
            errors.append("partial_retrieval" if rank else "retrieval_miss")
        if missing:
            errors.append("missing_answer_terms")
    if not row["decision_correct"]:
        errors.append("false_answer" if row["answered"] else "false_abstention")
    if actual != expected:
        errors.append("source_mismatch")
    if row["verified_citations"] != row["citations"]:
        errors.append("invalid_citation")


def track(report, previous):
    old = set(previous.get("bad_cases", []))
    current = {r["id"] for r in report["rows"] if r["errors"]}
    report.update(bad_cases=sorted(current), newly_failed=sorted(current-old),
                  still_failing=sorted(current & old), recovered=sorted(old-current))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--k", type=int, choices=range(1, 11), default=4)
    parser.add_argument("--dataset", type=Path, default=DATA)
    parser.add_argument("--out", type=Path, default=Path.home()/".ticket-agent"/"quality")
    parser.add_argument("--strict", action="store_true")
    args = parser.parse_args()
    data = json.loads(args.dataset.read_text(encoding="utf-8-sig"))
    fingerprint = hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()
    folder = args.out / fingerprint
    folder.mkdir(parents=True, exist_ok=True)
    history = sorted(folder.glob("run-????????.json"))
    previous = json.loads(history[-1].read_text(encoding="utf-8")) if history else {}
    report = benchmark(data, args.k)
    report.update(dataset=fingerprint, previous_k=previous.get("k"))
    track(report, previous)
    number = int(history[-1].stem[4:])+1 if history else 1
    path = folder / f"run-{number:08d}.json"
    with path.open("x", encoding="utf-8") as file:
        json.dump(report, file, ensure_ascii=False, indent=2)
    print(json.dumps({key: value for key, value in report.items()
                      if key not in ("rows", "dataset")}, indent=2))
    print(path)
    return int(args.strict and bool(report["bad_cases"]))


if __name__ == "__main__":
    raise SystemExit(main())
