"""Block duplicates and near-duplicates against history (exact ref, same content hash, or similar wording)."""
import re

STOP = set('the a an of to in on for and or with by at from as is are was be its it this that after over into amid new says'.split())


def tokens(text):
    return {w for w in re.findall(r'[a-z0-9]+', (text or '').lower()) if w not in STOP and len(w) > 2}


def jaccard(a, b):
    if not a or not b:
        return 0.0
    return len(a & b) / len(a | b)


def is_duplicate(c, history, threshold=0.5):
    """Return a reason string if `c` repeats something in `history` (list of past drafts/posts), else None."""
    t = tokens(c.get('headline', '') + ' ' + c.get('summary', ''))
    for h in history:
        if h.get('ref') and h.get('ref') == c.get('ref'):
            return f"same source item as {h.get('id')}"
        if c.get('content_hash') and h.get('content_hash') == c.get('content_hash'):
            return f"same article content as {h.get('id')}"
        sim = jaccard(t, tokens(h.get('headline', '') + ' ' + h.get('summary', '')))
        if sim >= threshold:
            return f"similar to {h.get('id')} ({sim:.0%} word overlap)"
    return None
