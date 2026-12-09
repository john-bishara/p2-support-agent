"""FAQ entries built from the v1 knowledge base: one entry per passage, the answer is the passage text verbatim.

A verbatim passage is a verified quote by construction, which is the only kind of answer the cache may store.
"""

from dataclasses import dataclass
from pathlib import Path

from support_agent.knowledge import KnowledgeBase  # type: ignore[import-untyped, unused-ignore]


@dataclass(frozen=True)
class FaqEntry:
    id: str
    lang: str
    question: str  # the passage heading
    answer: str  # the passage text, verbatim
    source: str  # v1 passage id (same as id)


def load_faq(kb_dir: Path) -> list[FaqEntry]:
    kb = KnowledgeBase(kb_dir)
    return [FaqEntry(p.id, p.lang, p.section, p.text, p.id) for p in kb.passages.values()]
