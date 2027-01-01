import json
import sys

import pytest

from app.eval.quality import DATA, benchmark, main, score, track


def test_replay(tmp_path, monkeypatch):
    for k, status in [(1, 1), (1, 1), (4, 0)]:
        monkeypatch.setattr(sys, "argv", ["quality", "--out", str(tmp_path), "--strict", "--k", str(k)])
        assert main() == status
    a, b, c = [json.loads(p.read_text(encoding="utf8")) for p in sorted(tmp_path.glob("*/*.json"))]
    assert a["metrics"]["hit@1"] == 1
    assert a["metrics"]["recall@1"] == .9375
    assert a["newly_failed"] == b["still_failing"] == c["recovered"] == ["Q01"]
    assert c["metrics"]["recall@4"] == 1


def test_negatives_only():
    data = json.loads(DATA.read_text(encoding="utf8"))
    data["cases"] = data["cases"][-1:]
    metrics = benchmark(data, 4)["metrics"]
    assert metrics["hit@4"] is metrics["citation_replay_rate"] is None
    assert metrics["correct_abstention_rate"] == 1


@pytest.mark.parametrize("key", ["cases", "passages"])
def test_duplicate(key):
    data = json.loads(DATA.read_text(encoding="utf8"))
    data[key].append(data[key][0])
    with pytest.raises(ValueError):
        benchmark(data, 4)


def test_partial():
    row = dict(ranked=["x","b","b"],actual_sources=["b"],answer="one",answered=True,
               decision_correct=True,citations=1,verified_citations=0)
    score(dict(id="a",sources=["a","b"],terms=["one","two"]),row)
    assert row["rr"] == row["recall"] == row["coverage"] == .5
    assert set(row["errors"]) == {"partial_retrieval","missing_answer_terms","source_mismatch","invalid_citation"}


def test_wrong_decision():
    row = dict(ranked=[],actual_sources=[],answer="",answered=False,
               decision_correct=False,citations=0,verified_citations=0)
    score(dict(id="b",sources=["a"],terms=["one"]),row)
    assert "false_abstention" in row["errors"]
    assert "retrieval_miss" in row["errors"]
    report = {"rows":[row]}
    track(report,{"bad_cases":["b"]})
    assert report["still_failing"] == ["b"]
