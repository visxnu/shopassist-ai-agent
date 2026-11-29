"""Search the store's policy documents (a small RAG retriever).

Each "## heading" section of each policies/*.md file is one searchable unit,
so results stay focused and come with a citation (document + section).
Ranking is BM25 (the same algorithm used in DocuMind). Policies are short
and use exact words ("refund", "COD", "warranty"), so keyword search works
well here. Phase 2 can add embeddings if evaluation shows it is needed.
"""
import math
import re
from collections import Counter
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

POLICY_DIR = Path(__file__).resolve().parent.parent / "policies"
_STOP = set("a an the of to in on for and or is are was be by with as at from this that it its i my me "
            "can do does how what when will you your we our".split())


def tokenize(text: str) -> list[str]:
    tokens = [t for t in re.findall(r"\w+", text.lower()) if t not in _STOP]
    # crude stemming so "refunds"/"refunded" match "refund"
    return [re.sub(r"(ing|ed|es|s)$", "", t) if len(t) > 4 else t for t in tokens]


@dataclass(frozen=True)
class Section:
    document: str
    heading: str
    text: str


def load_sections(policy_dir: Path = POLICY_DIR) -> list[Section]:
    sections = []
    for path in sorted(policy_dir.glob("*.md")):
        doc_title = path.stem
        for block in re.split(r"^## ", path.read_text(encoding="utf-8"), flags=re.M)[1:]:
            heading, _, body = block.partition("\n")
            sections.append(Section(doc_title, heading.strip(), body.strip()))
    return sections


class PolicyIndex:
    def __init__(self, sections: list[Section], k1: float = 1.5, b: float = 0.75):
        self.sections = sections
        # heading words count twice: they summarise the section
        self.docs = [tokenize(f"{s.heading} {s.heading} {s.text}") for s in sections]
        self.tf = [Counter(d) for d in self.docs]
        self.avgdl = sum(map(len, self.docs)) / max(len(self.docs), 1)
        df = Counter(t for d in self.docs for t in set(d))
        n = len(self.docs)
        self.idf = {t: math.log(1 + (n - f + 0.5) / (f + 0.5)) for t, f in df.items()}
        self.k1, self.b = k1, b

    def search(self, query: str, k: int = 3) -> list[tuple[Section, float]]:
        q = tokenize(query)
        scored = []
        for i, tf in enumerate(self.tf):
            norm = self.k1 * (1 - self.b + self.b * len(self.docs[i]) / self.avgdl)
            s = sum(self.idf[t] * tf[t] * (self.k1 + 1) / (tf[t] + norm) for t in q if t in tf)
            if s > 0:
                scored.append((self.sections[i], s))
        scored.sort(key=lambda x: -x[1])
        return scored[:k]


@lru_cache(maxsize=1)
def default_index() -> PolicyIndex:
    return PolicyIndex(load_sections())
