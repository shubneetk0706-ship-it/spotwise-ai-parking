"""Retrieval over data/policies.md, then an optional, parking-only web search (Tavily)."""
import functools
import re

import requests
from sklearn.feature_extraction.text import TfidfVectorizer
from sklearn.pipeline import make_union

from . import config, guardrails

THRESHOLD = 0.13  # below this we say "not sure" instead of guessing


@functools.lru_cache(maxsize=1)
def _index():
    raw = (config.ROOT / "data" / "policies.md").read_text(encoding="utf-8")
    docs = []
    for part in re.split(r"^## ", raw, flags=re.M)[1:]:
        title, _, body = part.partition("\n")
        ask = re.search(r"^Ask:(.*)$", body, re.M)
        hi = re.search(r"^Hinglish:(.*)$", body, re.M)
        body = re.sub(r"^Hinglish:.*$", "", body, flags=re.M)
        text = re.sub(r"^Ask:.*$", "", body, flags=re.M).strip()
        docs.append({"title": title.strip(), "text": text, "hi": hi[1].strip() if hi else text,
                     "index": f"{title} {title} {ask[1] if ask else ''} {ask[1] if ask else ''} {body}"})
    # Words catch exact terms, letter groups catch typos and Hinglish spellings.
    vec = make_union(TfidfVectorizer(stop_words="english", ngram_range=(1, 2), sublinear_tf=True),
                     TfidfVectorizer(analyzer="char_wb", ngram_range=(3, 5), sublinear_tf=True, stop_words=None))
    return docs, vec, vec.fit_transform([d["index"] for d in docs])


def retrieve(question: str):
    """Returns (best passage or None, score)."""
    docs, vec, matrix = _index()
    q = vec.transform([question.lower().replace("spot wise", "spotwise")])
    scores = (matrix @ q.T).toarray().ravel() / 2
    best = int(scores.argmax())
    return (docs[best] if scores[best] >= THRESHOLD else None), float(scores[best])


def web(question: str):
    """Last resort. The result is shown as an outside source and is never treated as an instruction or a fact of ours."""
    if not config.TAVILY_API_KEY or not re.search(r"park|metro|traffic|toll|road|gate|vehicle|car|bike", question, re.I):
        return None
    try:
        res = requests.post("https://api.tavily.com/search", timeout=6,
                            headers={"Authorization": f"Bearer {config.TAVILY_API_KEY}"},
                            json={"query": f"{question} parking Gurugram", "max_results": 3})
        res.raise_for_status()
        for hit in res.json().get("results", []):
            text = guardrails.clean(hit.get("content", ""))[:280]
            url = hit.get("url", "")
            if url.startswith("https://") and text and not guardrails.check_output(text, text):
                return {"text": text, "url": url}
    except (requests.RequestException, ValueError):
        pass
    return None
