"""BM25 (positive IDF) and sparse TF-IDF cosine over one authorized corpus."""
from collections import Counter
from math import fsum, log, log1p, sqrt

from app.rag.tokenizer import tokenize

K1 = 1.5
B = 0.75


class Corpus:
    """Build term statistics once per query; never reuse across visibility scopes."""

    def __init__(self, texts):
        self.counts = [Counter(tokenize(text)) for text in texts]
        self.lengths = [sum(counts.values()) for counts in self.counts]
        self.size = len(self.counts)
        self.avgdl = sum(self.lengths) / self.size if self.size else 0.0
        self.df = Counter()
        for counts in self.counts:
            self.df.update(counts.keys())

    def bm25_idf(self, term):
        df = self.df[term]
        return log1p((self.size - df + 0.5) / (df + 0.5))

    def tfidf_idf(self, term):
        return log((self.size + 1) / (self.df[term] + 1)) + 1

    def _tfidf_weights(self, counts):
        return {term: (1 + log(tf)) * self.tfidf_idf(term)
                for term, tf in counts.items() if tf and term in self.df}

    def score(self, query):
        """Yield (BM25, cosine, matched-term details) aligned with corpus rows."""
        q = Counter(tokenize(query))
        query_weights = self._tfidf_weights(q)
        qnorm = sqrt(fsum(w*w for w in query_weights.values()))
        for counts, dl in zip(self.counts, self.lengths):
            matches = sorted(q.keys() & counts.keys())
            if not matches:
                yield 0.0, 0.0, []
                continue

            norm = K1 * (1 - B + B * dl / self.avgdl)
            details = []
            for term in matches:
                tf = counts[term]
                idf = self.bm25_idf(term)
                contribution = idf * tf * (K1 + 1) / (tf + norm)
                details.append({"term": term, "tf": tf, "df": self.df[term],
                                "idf": idf, "bm25_contribution": contribution})
            bm25 = fsum(d["bm25_contribution"] for d in details)
            weights = self._tfidf_weights(counts)
            dnorm = sqrt(fsum(w*w for w in weights.values()))
            dot = fsum(query_weights[term]*weights[term] for term in matches)
            cosine = min(1.0, max(0.0, dot / (qnorm * dnorm))) if qnorm and dnorm else 0.0
            yield bm25, cosine, details
