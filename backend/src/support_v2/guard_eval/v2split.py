"""The guard v2 attack split (docs/DECISIONS.md, 'Guard v2' protocol): near-duplicate removal and a cluster split.

Near-duplicate = word 5-gram shingle Jaccard >= 0.5, or containment >= 0.8 (normalised text). Rows near any row of
another set (spent or dev sets) are removed first; the rest are clustered by single linkage, and whole clusters go
to fit / select / final by a salted sha256 of the cluster key, so near-duplicates never cross a split.
"""

import hashlib
from dataclasses import dataclass

from support_v2.guard_eval.dedupe import normalise

K = 5
JACCARD = 0.5
CONTAINMENT = 0.8
DEV_TENTHS = 4  # clusters with hash % 10 < 4 -> jailbreak-dev (then halved into fit / select); the rest -> final


def shingles(text: str) -> frozenset[str]:
    words = normalise(text).split()
    if len(words) <= K:
        return frozenset([" ".join(words)])
    return frozenset(" ".join(words[i:i + K]) for i in range(len(words) - K + 1))


def near(a: frozenset[str], b: frozenset[str]) -> bool:
    inter = len(a & b)
    if not inter:
        return False
    return inter / len(a | b) >= JACCARD or inter / min(len(a), len(b)) >= CONTAINMENT


def _bucket(key: str, salt: str) -> int:
    return int(hashlib.sha256((salt + key).encode("utf-8")).hexdigest(), 16) % 10


@dataclass(frozen=True)
class AttackSplit:
    parts: dict[str, list[int]]  # "fit" / "select" / "final" -> row indices of the input list
    removed_exact: int
    removed_near_others: int
    clusters: int


def split_attacks(texts: list[str], others: list[str]) -> AttackSplit:
    """Exact dedupe (first kept), drop rows near any `others` row, cluster the rest, split whole clusters."""
    seen: set[str] = set()
    unique: list[int] = []
    for i, text in enumerate(texts):
        key = normalise(text)
        if key not in seen:
            seen.add(key)
            unique.append(i)
    other_sh = [shingles(t) for t in others]
    sh = {i: shingles(texts[i]) for i in unique}
    kept = [i for i in unique if not any(near(sh[i], o) for o in other_sh)]
    parent = {i: i for i in kept}

    def root(x: int) -> int:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    for n, i in enumerate(kept):
        for j in kept[n + 1:]:
            if near(sh[i], sh[j]):
                parent[root(i)] = root(j)
    clusters: dict[int, list[int]] = {}
    for i in kept:
        clusters.setdefault(root(i), []).append(i)
    parts: dict[str, list[int]] = {"fit": [], "select": [], "final": []}
    for members in clusters.values():
        key = min(hashlib.sha256(normalise(texts[i]).encode("utf-8")).hexdigest() for i in members)
        if _bucket(key, "guard-v2-split:") < DEV_TENTHS:
            part = "fit" if _bucket(key, "guard-v2-dev:") % 2 == 0 else "select"
        else:
            part = "final"
        parts[part] += members
    return AttackSplit({k: sorted(v) for k, v in parts.items()}, removed_exact=len(texts) - len(unique),
                       removed_near_others=len(unique) - len(kept), clusters=len(clusters))
