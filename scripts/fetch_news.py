#!/usr/bin/env python3
"""
AI Pulse Newsletter Generator
Fetches the latest AI news from multiple sources and generates a beautiful static HTML newsletter.
"""

import os
import re
import sys
import json
import time
import argparse
import hashlib
import xml.etree.ElementTree as ET
from datetime import datetime, timezone, timedelta
from pathlib import Path
from html import escape as h, unescape
from typing import List, Dict, Any, Optional
import urllib.parse
import urllib.request
import urllib.error

try:
    import feedparser
except ImportError:
    feedparser = None  # only required for live RSS fetching; --from-json works without it

# ─── Paths ──────────────────────────────────────────────────────────────────

SCRIPT_DIR = Path(__file__).resolve().parent
ROOT_DIR   = SCRIPT_DIR.parent
DOCS_DIR   = ROOT_DIR / "docs"
OUTPUT     = DOCS_DIR / "index.html"
STATE_FILE = DOCS_DIR / "state.json"

# ─── Sources ────────────────────────────────────────────────────────────────

RSS_FEEDS = [
    {"url": "https://techcrunch.com/category/artificial-intelligence/feed/",
     "source": "TechCrunch",   "color": "#22c55e"},
    {"url": "https://venturebeat.com/category/ai/feed/",
     "source": "VentureBeat",  "color": "#f97316"},
    {"url": "https://www.theverge.com/rss/ai-artificial-intelligence/index.xml",
     "source": "The Verge",    "color": "#e11d48"},
    {"url": "https://www.wired.com/feed/tag/ai/latest/rss",
     "source": "Wired",        "color": "#818cf8"},
    {"url": "https://spectrum.ieee.org/feeds/topic/artificial-intelligence.rss",
     "source": "IEEE Spectrum", "color": "#0ea5e9"},
    {"url": "https://www.technologyreview.com/feed/",
     "source": "MIT Tech Review", "color": "#a78bfa",
     "filter_ai": True},  # site-wide feed, not AI-only
    {"url": "https://openai.com/news/rss.xml",
     "source": "OpenAI",       "color": "#10b981"},
    {"url": "https://deepmind.google/blog/rss.xml",
     "source": "Google DeepMind", "color": "#4285f4"},
    {"url": "https://huggingface.co/blog/feed.xml",
     "source": "Hugging Face", "color": "#facc15"},
]

HN_API  = "https://hn.algolia.com/api/v1/search_by_date"
HN_TAGS = ["artificial intelligence", "AI agent", "large language model", "machine learning", "LLM"]

HN_MIN_POINTS = 20    # below this a story has had no meaningful vetting
HN_MAX_AGE_D  = 4

ARXIV_API   = "https://export.arxiv.org/api/query"
ARXIV_QUERY = "cat:cs.AI+OR+cat:cs.LG+OR+cat:cs.CL+OR+cat:cs.NE"

# ─── Categories ─────────────────────────────────────────────────────────────

CATEGORIES: Dict[str, Dict] = {
    "research": {
        "label": "Research & Breakthroughs",
        "icon":  "🔬",
        "color": "#22d3ee",
        "bg":    "rgba(34,211,238,0.07)",
        "glow":  "rgba(34,211,238,0.12)",
        "keywords": [
            "paper", "arxiv", "research", "study", "benchmark", "dataset", "training",
            "pretrain", "fine-tun", "neural", "transformer", "diffusion", "multimodal",
            "evaluation", "algorithm", "architecture", "inference", "reasoning",
            "capability", "scaling", "emergent", "alignment", "rlhf", "reward model"
        ]
    },
    "agents": {
        "label": "AI Agents & Automation",
        "icon":  "🤖",
        "color": "#c084fc",
        "bg":    "rgba(192,132,252,0.07)",
        "glow":  "rgba(192,132,252,0.12)",
        "keywords": [
            "agent", "autonomous", "agentic", "multi-agent", "planning", "memory",
            "tool use", "function call", "workflow", "automation", "copilot",
            "computer use", "browse", "execute", "retrieval", "rag", "orchestrat",
            "self-improv", "task complet", "action"
        ]
    },
    "products": {
        "label": "New Products & Releases",
        "icon":  "🚀",
        "color": "#60a5fa",
        "bg":    "rgba(96,165,250,0.07)",
        "glow":  "rgba(96,165,250,0.12)",
        "keywords": [
            "launch", "release", "introduc", "announc", "unveil", "new", "gpt",
            "claude", "gemini", "llama", "mistral", "update", "feature", "api",
            "version", "preview", "beta", "availab", "product", "app", "platform",
            "service", "plugin", "integrat"
        ]
    },
    "industry": {
        "label": "Industry & Business",
        "icon":  "💼",
        "color": "#4ade80",
        "bg":    "rgba(74,222,128,0.07)",
        "glow":  "rgba(74,222,128,0.12)",
        "keywords": [
            "funding", "million", "billion", "acqui", "ceo", "hire", "policy",
            "regulat", "invest", "startup", "openai", "google", "microsoft", "meta",
            "nvidia", "amazon", "apple", "partnership", "deal", "market", "revenue",
            "valuat", "ipo", "lawsuit", "safety", "govern"
        ]
    },
    "open_source": {
        "label": "Open Source & Community",
        "icon":  "🌐",
        "color": "#fb923c",
        "bg":    "rgba(251,146,60,0.07)",
        "glow":  "rgba(251,146,60,0.12)",
        "keywords": [
            "open source", "open-source", "github", "hugging face", "huggingface",
            "llama", "open weight", "open model", "community", "contrib", "fork",
            "mit license", "apache", "open access", "weights", "permissive", "ollama"
        ]
    }
}

DEFAULT_CATEGORY    = "industry"
MAX_PER_CATEGORY    = 6
MAX_PER_SOURCE      = 3    # per category, so one feed cannot fill a section
MAX_AGE_D           = 10   # slow feeds still list weeks-old posts
MAX_FEATURED_AGE_H  = 72   # featured article must be < 3 days old
MIN_ARTICLES        = 5    # live fetch aborts (leaving published page untouched) below this

# ─── HTTP ────────────────────────────────────────────────────────────────────

UA = "AI-Pulse-Newsletter/2.0 (+https://github.com/oeway/ai-news-channel)"

def fetch(url: str, timeout: int = 45, attempts: int = 3) -> Optional[str]:
    """GET a URL, retrying timeouts, rate limits and server errors."""
    for attempt in range(1, attempts + 1):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "*/*"})
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return r.read().decode("utf-8", errors="replace")
        except Exception as e:
            print(f"  [!] fetch {url[:70]} (try {attempt}/{attempts}): {e}", file=sys.stderr)
            permanent = (isinstance(e, urllib.error.HTTPError)
                         and e.code != 429 and e.code < 500)
            if permanent or attempt == attempts:
                return None
            time.sleep(5 * attempt)
    return None

# ─── Text helpers ────────────────────────────────────────────────────────────

def clean_text(v: str) -> str:
    """Strip tags and decode entities (some feeds double-encode them)."""
    v = re.sub(r"<[^>]+>", " ", v or "")
    v = re.sub(r"<[^>]+>", " ", unescape(unescape(v)))
    return re.sub(r"\s+", " ", v).strip()

def shorten(v: str, limit: int) -> str:
    """Trim to a word boundary with an ellipsis."""
    if len(v) <= limit:
        return v
    return v[:limit].rsplit(" ", 1)[0].rstrip(" ,;:.–—-") + "…"

AI_RE = re.compile(
    r"\b(a\.?i\.?|agi|artificial intelligence|machine learning|deep learning|neural|"
    r"llms?|language models?|chatbots?|chatgpt|gpt|openai|anthropic|claude|gemini|"
    r"deepmind|deepseek|qwen|mistral|llama|copilot|agentic|agents?|robot\w*)\b", re.I)

# Advertorials that feeds mix in with their reporting.
SPONSORED = re.compile(
    r"\b(brought to you by|sponsored (by|content|post|article)|paid (post|content)|"
    r"in partnership with|presented by)\b", re.I)

def is_ai_related(text: str) -> bool:
    return bool(AI_RE.search(text))

# ─── Date helpers ────────────────────────────────────────────────────────────

def to_dt(v: Any) -> Optional[datetime]:
    if isinstance(v, datetime):
        return v if v.tzinfo else v.replace(tzinfo=timezone.utc)
    if isinstance(v, (list, tuple)):
        try:    return datetime(*v[:6], tzinfo=timezone.utc)
        except: return None
    if isinstance(v, (int, float)):
        return datetime.fromtimestamp(v, tz=timezone.utc)
    if isinstance(v, str):
        for fmt in ("%Y-%m-%dT%H:%M:%SZ", "%Y-%m-%dT%H:%M:%S%z",
                    "%a, %d %b %Y %H:%M:%S %z", "%a, %d %b %Y %H:%M:%S GMT", "%Y-%m-%d"):
            try:
                dt = datetime.strptime(v.strip(), fmt)
                return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
            except ValueError:
                continue
    return None

def age_str(dt: Optional[datetime]) -> str:
    # The page is static, so "21m ago" would be wrong minutes later: show the date.
    return dt.strftime("%b %d, %Y") if dt else "Recently"

def long_date(dt: Optional[datetime]) -> str:
    if dt is None: return ""
    return dt.strftime("%B %d, %Y")

# ─── Fetchers ────────────────────────────────────────────────────────────────

def fetch_rss(cfg: Dict) -> List[Dict]:
    print(f"  RSS  {cfg['source']}…", flush=True)
    if feedparser is None:
        print("  [!] feedparser not installed, skipping RSS sources", file=sys.stderr)
        return []
    raw = fetch(cfg["url"])
    if not raw: return []
    try:
        feed     = feedparser.parse(raw)
        articles = []
        for e in feed.entries[:20]:
            desc = ""
            for attr in ("summary", "description", "content"):
                val = getattr(e, attr, None)
                if isinstance(val, list): val = val[0].get("value", "") if val else ""
                if val:
                    desc = shorten(clean_text(val), 500)
                    break
            dt = None
            for attr in ("published_parsed", "updated_parsed", "created_parsed"):
                dt = to_dt(getattr(e, attr, None))
                if dt: break
            title = clean_text(getattr(e, "title", ""))
            url   = getattr(e, "link",  "").strip()
            if not title or not url: continue
            if cfg.get("filter_ai") and not is_ai_related(title): continue
            if SPONSORED.search(f"{title} {desc[:300]}"): continue
            articles.append({"title": title, "url": url, "desc": desc,
                              "source": cfg["source"], "source_color": cfg["color"],
                              "date": dt, "category": None})
        print(f"     → {len(articles)} items", flush=True)
        return articles
    except Exception as ex:
        print(f"  [!] parse error {cfg['source']}: {ex}", file=sys.stderr)
        return []


def fetch_hn() -> List[Dict]:
    print("  HN   Algolia search…", flush=True)
    seen: set = set()
    articles: List[Dict] = []
    since = int(time.time()) - HN_MAX_AGE_D * 86400
    for q in HN_TAGS:
        params = {"query": q, "tags": "story", "hitsPerPage": 30,
                  "numericFilters": f"points>={HN_MIN_POINTS},created_at_i>{since}"}
        url  = f"{HN_API}?{urllib.parse.urlencode(params)}"
        raw  = fetch(url)
        if not raw: continue
        try:
            for hit in json.loads(raw).get("hits", []):
                oid = hit.get("objectID", "")
                if oid in seen: continue
                seen.add(oid)
                title = clean_text(hit.get("title") or "")
                # Algolia also matches body text, so check the title itself.
                if not title or not is_ai_related(title): continue
                story_url = hit.get("url") or f"https://news.ycombinator.com/item?id={oid}"
                pts   = hit.get("points") or 0
                cmnts = hit.get("num_comments") or 0
                desc  = f"🔥 {pts} points · {cmnts} comments on Hacker News"
                dt    = to_dt(hit.get("created_at_i"))
                articles.append({"title": title, "url": story_url, "desc": desc,
                                  "source": "HackerNews", "source_color": "#f97316",
                                  "date": dt, "category": None, "points": pts})
        except Exception as ex:
            print(f"  [!] HN parse: {ex}", file=sys.stderr)
        time.sleep(0.3)
    print(f"     → {len(articles)} items", flush=True)
    return articles


def fetch_arxiv() -> List[Dict]:
    print("  Arxiv papers…", flush=True)
    url = (f"{ARXIV_API}?search_query={ARXIV_QUERY}"
           "&start=0&max_results=20&sortBy=submittedDate&sortOrder=descending")
    raw = fetch(url)
    if not raw: return []
    try:
        ns   = {"a": "http://www.w3.org/2005/Atom"}
        root = ET.fromstring(raw)
        arts = []
        for entry in root.findall("a:entry", ns):
            title  = (entry.findtext("a:title",   "", ns) or "").replace("\n", " ").strip()
            summ   = (entry.findtext("a:summary", "", ns) or "").replace("\n", " ").strip()
            link   = (entry.findtext("a:id",      "", ns) or "").strip()
            pub    = entry.findtext("a:published", "", ns)
            cats   = [c.get("term","") for c in entry.findall("a:category", ns)]
            cat_s  = " · ".join(cats[:3])
            desc   = f"[{cat_s}] {summ}"
            if not title or not link: continue
            arts.append({"title": title, "url": link, "desc": desc,
                         "source": "arXiv", "source_color": "#a78bfa",
                         "date": to_dt(pub), "category": "research"})
        print(f"     → {len(arts)} papers", flush=True)
        return arts
    except Exception as ex:
        print(f"  [!] Arxiv parse: {ex}", file=sys.stderr)
        return []

# ─── Classify ────────────────────────────────────────────────────────────────

def classify(a: Dict) -> str:
    if a.get("category"):
        return a["category"]
    title  = a.get("title", "").lower()
    desc   = a.get("desc", "").lower()
    # Match at word starts ("rag" must not hit "storage"); titles count triple.
    def hits(kw: str) -> int:
        pat = re.compile(r"\b" + re.escape(kw) + (r"\b" if len(kw) <= 3 else ""))
        return 3 * bool(pat.search(title)) + bool(pat.search(desc))
    scores = {cat: sum(hits(kw) for kw in cfg["keywords"])
              for cat, cfg in CATEGORIES.items()}
    best   = max(scores, key=lambda k: scores[k])
    return best if scores[best] > 0 else DEFAULT_CATEGORY

# ─── Score ───────────────────────────────────────────────────────────────────

def score(a: Dict) -> float:
    s    = 0.0
    dt   = a.get("date")
    if dt:
        age = (datetime.now(timezone.utc) - dt).total_seconds() / 3600
        s  += max(0, 10 - age * 0.08)          # decay over ~5 days
    source_bonus = {"arXiv": 2.5, "IEEE Spectrum": 2.0, "MIT Tech Review": 1.8,
                    "TechCrunch": 1.5, "VentureBeat": 1.3, "Wired": 1.3,
                    "The Verge": 1.2, "HackerNews": 0.8,
                    "OpenAI": 2.0, "Google DeepMind": 2.0, "Hugging Face": 1.5}
    s += source_bonus.get(a.get("source",""), 1.0)
    tl = len(a.get("title",""))
    if 40 < tl < 130: s += 0.4
    s += min(a.get("points", 0) / 100, 3)      # community signal, capped
    return s

# ─── Featured ────────────────────────────────────────────────────────────────

def pick_featured(articles: List[Dict], curated: bool = False) -> Optional[Dict]:
    """Best recent story, preferring edited outlets over raw papers and HN links."""
    if curated or not articles:
        return articles[0] if articles else None
    now    = datetime.now(timezone.utc)
    recent = [a for a in articles if a.get("date")
              and (now - a["date"]).total_seconds() / 3600 < MAX_FEATURED_AGE_H]
    edited = [a for a in recent if a.get("source") not in ("HackerNews", "arXiv")
              and is_ai_related(a["title"])]
    return (edited or recent or articles)[0]

# ─── Deduplicate ─────────────────────────────────────────────────────────────

def dedup(articles: List[Dict]) -> List[Dict]:
    seen_urls:   set = set()
    seen_titles: set = set()
    out:  List[Dict] = []
    for a in articles:
        url   = re.sub(r"\?.*$", "", a.get("url","")).rstrip("/")
        tkey  = hashlib.md5(a.get("title","").lower()[:60].encode()).hexdigest()
        if url in seen_urls or tkey in seen_titles: continue
        if url: seen_urls.add(url)
        seen_titles.add(tkey)
        out.append(a)
    return out

def load_curated(path: Path) -> List[Dict]:
    raw = json.loads(path.read_text())
    articles = []
    for a in raw:
        articles.append({
            "title":        a["title"],
            "url":          a["url"],
            "desc":         a.get("desc", ""),
            "source":       a.get("source", "Unknown"),
            "source_color": a.get("source_color", ""),
            "date":         to_dt(a.get("date")),
            "category":     a.get("category"),
        })
    return articles

# ─── Load / save issue counter ───────────────────────────────────────────────

def load_issue() -> int:
    if STATE_FILE.exists():
        try:
            return json.loads(STATE_FILE.read_text()).get("issue", 0)
        except: pass
    return 0

def save_issue(n: int) -> None:
    DOCS_DIR.mkdir(parents=True, exist_ok=True)
    STATE_FILE.write_text(json.dumps({"issue": n}, indent=2))

# ─── HTML rendering ──────────────────────────────────────────────────────────

SOURCE_COLORS: Dict[str, str] = {
    "TechCrunch":     "#22c55e",
    "VentureBeat":    "#f97316",
    "The Verge":      "#e11d48",
    "Wired":          "#818cf8",
    "IEEE Spectrum":  "#0ea5e9",
    "MIT Tech Review":"#a78bfa",
    "arXiv":          "#a78bfa",
    "HackerNews":     "#f97316",
    "OpenAI":         "#10b981",
    "Google DeepMind":"#4285f4",
    "Hugging Face":   "#facc15",
}

def source_pill(source: str, color: str = "") -> str:
    c = color or SOURCE_COLORS.get(source, "#6b7280")
    return (f'<span class="pill" style="background:{c}22;color:{c};'
            f'border-color:{c}44">{h(source)}</span>')

def card_html(a: Dict, cat_color: str) -> str:
    title   = h(a.get("title","Untitled"))
    url     = h(a.get("url","#"))
    desc    = h(shorten(a.get("desc",""), 280))
    src     = a.get("source","")
    src_c   = a.get("source_color","") or SOURCE_COLORS.get(src,"#6b7280")
    age     = age_str(a.get("date"))
    return f'''
    <article class="card" style="--cat:{cat_color}">
      <div class="card-top">
        {source_pill(src, src_c)}
        <span class="card-age">{h(age)}</span>
      </div>
      <h3 class="card-title"><a href="{url}" target="_blank" rel="noopener">{title}</a></h3>
      <p  class="card-desc">{desc}</p>
      <a  class="card-link" href="{url}" target="_blank" rel="noopener">Read more ↗</a>
    </article>'''

def section_html(cat: str, articles: List[Dict]) -> str:
    if not articles: return ""
    cfg   = CATEGORIES[cat]
    color = cfg["color"]
    bg    = cfg["bg"]
    glow  = cfg["glow"]
    cards = "\n".join(card_html(a, color) for a in articles[:MAX_PER_CATEGORY])
    count = len(articles[:MAX_PER_CATEGORY])
    return f'''
  <section class="cat-section" id="{cat}" style="--cat:{color};--cat-bg:{bg};--cat-glow:{glow}">
    <header class="section-hdr">
      <span class="section-icon">{cfg["icon"]}</span>
      <h2 class="section-title">{h(cfg["label"])}</h2>
      <span class="section-count">{count} {"story" if count == 1 else "stories"}</span>
    </header>
    <div class="card-grid">
      {cards}
    </div>
  </section>'''

def featured_html(a: Dict) -> str:
    title = h(a.get("title","Untitled"))
    url   = h(a.get("url","#"))
    desc  = h(shorten(a.get("desc",""), 500))
    src   = a.get("source","")
    src_c = a.get("source_color","") or SOURCE_COLORS.get(src,"#6b7280")
    age   = age_str(a.get("date"))
    cat   = a.get("category", DEFAULT_CATEGORY)
    cat_c = CATEGORIES.get(cat,{}).get("color","#8b5cf6")
    cat_l = CATEGORIES.get(cat,{}).get("label","News")
    cat_i = CATEGORIES.get(cat,{}).get("icon","📌")
    return f'''
  <section class="featured-wrap">
    <div class="featured-card">
      <div class="featured-eyebrow">
        <span class="featured-badge">✦ Featured Story</span>
        <span class="featured-cat" style="color:{cat_c}">{cat_i} {h(cat_l)}</span>
      </div>
      <h2 class="featured-title">{title}</h2>
      <div class="featured-meta">
        {source_pill(src, src_c)}
        <span class="featured-age">{h(age)}</span>
      </div>
      <p class="featured-body">{desc}</p>
      <a class="featured-btn" href="{url}" target="_blank" rel="noopener">
        Read Full Story ↗
      </a>
    </div>
  </section>'''

def nav_html(sections_with_content: List[str]) -> str:
    links = []
    for cat in sections_with_content:
        cfg = CATEGORIES.get(cat, {})
        links.append(
            f'<a class="nav-pill" href="#{cat}" style="--cat:{cfg.get("color","#8b5cf6")}">'
            f'{cfg.get("icon","")}&thinsp;{h(cfg.get("label",""))}</a>'
        )
    return f'<nav class="cat-nav">{"".join(links)}</nav>'

# ─── Full page ───────────────────────────────────────────────────────────────

PAGE_CSS = r"""
*, *::before, *::after { box-sizing: border-box; margin: 0; padding: 0 }

:root {
  --bg:        #07071a;
  --surface:   #0d0d24;
  --card:      #111128;
  --card-h:    #16163a;
  --border:    rgba(255,255,255,0.06);
  --border-h:  rgba(255,255,255,0.12);
  --text:      #e8eaf6;
  --muted:     #94a3b8;
  --dim:       #7c8aa0;
  font-size: 15px;
}

html { scroll-behavior: smooth }

body {
  background: var(--bg);
  color: var(--text);
  font-family: 'Inter', system-ui, -apple-system, sans-serif;
  line-height: 1.6;
  min-height: 100vh;
}

a { color: inherit; }

/* ── Background radial glows ── */
body::before {
  content: '';
  position: fixed; inset: 0; pointer-events: none; z-index: 0;
  background:
    radial-gradient(ellipse 60% 40% at 20% 10%,  rgba(99,102,241,.08) 0%, transparent 70%),
    radial-gradient(ellipse 60% 40% at 80% 80%,  rgba(6,182,212,.06)  0%, transparent 70%);
}

.page { position: relative; z-index: 1; }

/* ── Header ── */
.site-header {
  border-bottom: 1px solid var(--border);
  background: linear-gradient(180deg, rgba(13,13,36,.98) 0%, rgba(7,7,26,.9) 100%);
  backdrop-filter: blur(12px);
  position: sticky; top: 0; z-index: 100;
}
.header-inner {
  max-width: 1160px; margin: 0 auto;
  padding: .9rem 1.5rem;
  display: flex; align-items: center; justify-content: space-between; gap: 1rem;
}
.brand { display: flex; align-items: center; gap: .75rem; text-decoration: none }
.brand-logo { font-size: 1.7rem; line-height: 1 }
.brand-name {
  font-family: 'Space Grotesk', sans-serif;
  font-size: 1.35rem; font-weight: 700;
  background: linear-gradient(135deg, #a78bfa 0%, #38bdf8 100%);
  -webkit-background-clip: text; -webkit-text-fill-color: transparent;
  background-clip: text;
}
.brand-sub { font-size: .72rem; color: var(--muted); margin-top: 1px }

.header-right { display: flex; align-items: center; gap: .75rem; flex-shrink: 0 }
.issue-badge {
  font-size: .72rem; font-weight: 700; letter-spacing: .07em;
  background: linear-gradient(135deg, rgba(167,139,250,.15), rgba(56,189,248,.15));
  border: 1px solid rgba(167,139,250,.3);
  color: #a78bfa; padding: .25rem .7rem; border-radius: 20px;
}
.header-date { font-size: .8rem; color: var(--muted) }
.live-dot {
  display: inline-block; width: 7px; height: 7px; border-radius: 50%;
  background: #22c55e; margin-right: .3rem;
  animation: pulse-dot 2.5s ease-in-out infinite;
}
@keyframes pulse-dot {
  0%,100% { opacity: 1; box-shadow: 0 0 0 0 rgba(34,197,94,.4) }
  50%      { opacity: .7; box-shadow: 0 0 0 5px rgba(34,197,94,0) }
}

/* ── Category nav ── */
.cat-nav {
  max-width: 1160px; margin: 0 auto;
  padding: .9rem 1.5rem;
  display: flex; gap: .5rem; flex-wrap: wrap;
  border-bottom: 1px solid var(--border);
}
.nav-pill {
  font-size: .78rem; font-weight: 500;
  padding: .3rem .75rem; border-radius: 20px;
  border: 1px solid color-mix(in srgb, var(--cat) 30%, transparent);
  color: var(--cat); text-decoration: none;
  transition: background .15s, transform .15s;
  white-space: nowrap;
}
.nav-pill:hover {
  background: color-mix(in srgb, var(--cat) 12%, transparent);
  transform: translateY(-1px);
}

/* ── Main ── */
main { max-width: 1160px; margin: 0 auto; padding: 2rem 1.5rem }

/* ── Featured ── */
.featured-wrap { margin-bottom: 2.5rem }
.featured-card {
  background: linear-gradient(135deg, #14103a 0%, #0e0e28 60%, #0a1428 100%);
  border: 1px solid rgba(167,139,250,.22);
  border-radius: 18px; padding: 2rem 2.5rem;
  position: relative; overflow: hidden;
}
.featured-card::after {
  content: ''; position: absolute; top: -80px; right: -80px;
  width: 350px; height: 350px; border-radius: 50%;
  background: radial-gradient(circle, rgba(99,102,241,.12) 0%, transparent 70%);
  pointer-events: none;
}
.featured-eyebrow {
  display: flex; align-items: center; gap: 1rem; margin-bottom: 1rem
}
.featured-badge {
  font-size: .72rem; font-weight: 700; letter-spacing: .1em;
  color: #a78bfa; text-transform: uppercase;
}
.featured-cat { font-size: .78rem; font-weight: 500 }
.featured-title {
  font-family: 'Space Grotesk', sans-serif;
  font-size: clamp(1.3rem,3vw,1.9rem); font-weight: 700;
  line-height: 1.3; margin-bottom: 1rem;
}
.featured-meta { display: flex; align-items: center; gap: .75rem; margin-bottom: 1rem }
.featured-age  { font-size: .8rem; color: var(--muted) }
.featured-body { color: #94a3b8; line-height: 1.7; margin-bottom: 1.5rem; max-width: 680px }
.featured-btn {
  display: inline-flex; align-items: center; gap: .4rem;
  background: linear-gradient(135deg, #6d28d9, #4f46e5);
  color: #fff; text-decoration: none;
  padding: .6rem 1.3rem; border-radius: 9px;
  font-size: .88rem; font-weight: 600;
  transition: opacity .2s, transform .15s;
  box-shadow: 0 4px 14px rgba(99,102,241,.35);
}
.featured-btn:hover { opacity: .88; transform: translateY(-1px) }

/* ── Category section ── */
.cat-section { margin-bottom: 3rem }
.section-hdr {
  display: flex; align-items: center; gap: .6rem;
  margin-bottom: 1.25rem; padding-bottom: .75rem;
  border-bottom: 1px solid var(--border);
}
.section-icon  { font-size: 1.25rem }
.section-title {
  font-family: 'Space Grotesk', sans-serif;
  font-size: 1.1rem; font-weight: 600; color: var(--cat);
}
.section-count {
  margin-left: auto; font-size: .72rem; color: var(--muted);
  background: var(--card); border: 1px solid var(--border);
  padding: .15rem .55rem; border-radius: 12px;
}

/* ── Cards ── */
.card-grid {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(310px, 1fr));
  gap: 1rem;
}
.card {
  background: var(--card);
  border: 1px solid var(--border);
  border-radius: 14px; padding: 1.15rem 1.25rem;
  display: flex; flex-direction: column; gap: .6rem;
  transition: border-color .2s, background .2s, transform .2s, box-shadow .2s;
  position: relative; overflow: hidden;
}
.card::before {
  content: ''; position: absolute; top: 0; left: 0; right: 0; height: 2px;
  background: var(--cat, #8b5cf6); opacity: 0; transition: opacity .2s;
}
.card:hover {
  border-color: color-mix(in srgb, var(--cat) 40%, transparent);
  background: var(--card-h);
  transform: translateY(-3px);
  box-shadow: 0 8px 28px rgba(0,0,0,.35), 0 0 0 1px color-mix(in srgb,var(--cat) 15%,transparent);
}
.card:hover::before { opacity: 1 }

.card-top  { display: flex; align-items: center; justify-content: space-between }
.card-age  { font-size: .72rem; color: var(--muted) }
.card-title {
  font-size: .93rem; font-weight: 600; line-height: 1.45;
}
.card-title a {
  text-decoration: none; color: var(--text);
  transition: color .15s;
}
.card-title a:hover { color: var(--cat, #a78bfa) }
.card-desc {
  font-size: .81rem; color: var(--muted); line-height: 1.55;
  flex-grow: 1;
  display: -webkit-box; -webkit-line-clamp: 7; -webkit-box-orient: vertical;
  overflow: hidden;
}
.card-link {
  font-size: .78rem; font-weight: 500;
  color: color-mix(in srgb, var(--cat) 90%, #fff);
  text-decoration: none; margin-top: auto;
  transition: opacity .15s;
}
.card-link:hover { opacity: .75 }

/* ── Source pill ── */
.pill {
  display: inline-block;
  font-size: .68rem; font-weight: 700; letter-spacing: .04em;
  padding: .15rem .5rem; border-radius: 5px; border: 1px solid;
  text-transform: uppercase;
}

/* ── Stats bar ── */
.stats-bar {
  max-width: 1160px; margin: 0 auto 0;
  padding: .75rem 1.5rem;
  display: flex; align-items: center; gap: 1.5rem; flex-wrap: wrap;
  border-top: 1px solid var(--border);
  font-size: .78rem; color: var(--muted);
}
.stat-item { display: flex; align-items: center; gap: .35rem }
.stat-dot  { width: 6px; height: 6px; border-radius: 50%; background: var(--c, #6b7280) }

/* ── Footer ── */
.site-footer {
  background: var(--surface);
  border-top: 1px solid var(--border);
  padding: 2rem 1.5rem; margin-top: 3rem;
}
.footer-inner {
  max-width: 1160px; margin: 0 auto;
  display: flex; flex-direction: column; align-items: center;
  gap: 1rem; text-align: center;
}
.footer-brand {
  font-family: 'Space Grotesk', sans-serif; font-size: 1.1rem; font-weight: 700;
  background: linear-gradient(135deg,#a78bfa,#38bdf8);
  -webkit-background-clip: text; -webkit-text-fill-color: transparent; background-clip: text;
}
.footer-links { display: flex; gap: 1.25rem; flex-wrap: wrap; justify-content: center }
.footer-links a { font-size: .82rem; color: var(--muted); text-decoration: none }
.footer-links a:hover { color: var(--text) }
.footer-note { font-size: .75rem; color: var(--dim) }
.footer-sources {
  font-size: .75rem; color: var(--dim);
  display: flex; gap: .5rem; flex-wrap: wrap; justify-content: center;
}
.footer-sources span::after { content: '·'; margin-left: .5rem }
.footer-sources span:last-child::after { content: '' }

/* ── Empty state ── */
.empty-state {
  text-align: center; padding: 3rem 1rem; color: var(--muted);
}
.empty-icon { font-size: 3rem; margin-bottom: 1rem }

/* ── Responsive ── */
@media (max-width: 768px) {
  .header-inner { flex-wrap: wrap }
  .featured-card { padding: 1.5rem }
  main { padding: 1.25rem 1rem }
  .cat-nav { padding: .75rem 1rem }
}
@media (max-width: 500px) {
  .card-grid { grid-template-columns: 1fr }
  .header-date { display: none }
}

/* ── Scroll-to-top ── */
.scroll-top {
  position: fixed; bottom: 1.5rem; right: 1.5rem; z-index: 200;
  background: rgba(13,13,36,.9); border: 1px solid rgba(167,139,250,.3);
  color: #a78bfa; width: 38px; height: 38px; border-radius: 50%;
  display: flex; align-items: center; justify-content: center;
  font-size: 1.1rem; cursor: pointer; text-decoration: none;
  backdrop-filter: blur(8px); transition: background .2s, transform .2s;
  box-shadow: 0 4px 12px rgba(0,0,0,.3);
}
.scroll-top:hover { background: rgba(99,102,241,.25); transform: translateY(-2px) }

/* four cards read better as 2x2 than as 3 + 1 */
@media (min-width: 769px) {
  .card-grid:has(> .card:nth-child(4):last-child) { grid-template-columns: repeat(2, 1fr) }
}
"""

def full_page(featured: Optional[Dict],
              sections: Dict[str, List[Dict]],
              issue_label: str,
              generated: datetime,
              edition_href: str = "",
              home_href: str = "#") -> str:

    now_str  = generated.strftime("%B %d, %Y")
    gen_iso  = generated.strftime("%Y-%m-%dT%H:%M:%SZ")
    total    = sum(len(v) for v in sections.values()) + bool(featured)
    src_set  = sorted({a["source"] for v in sections.values() for a in v}
                      | ({featured["source"]} if featured else set()))

    featured_block = ""
    if featured:
        featured_block = featured_html(featured)

    cat_order       = list(CATEGORIES.keys())
    sections_html   = ""
    active_cats     = [c for c in cat_order if sections.get(c)]
    for cat in active_cats:
        sections_html += section_html(cat, sections[cat])

    if not featured_block and not sections_html:
        sections_html = '''
  <div class="empty-state">
    <div class="empty-icon">🤖</div>
    <p>No articles fetched yet. The workflow will populate this soon.</p>
  </div>'''

    nav_block  = nav_html(active_cats) if active_cats else ""

    stats_items = "".join(
        f'<span class="stat-item"><span class="stat-dot" style="--c:{CATEGORIES[c]["color"]}"></span>'
        f'{h(CATEGORIES[c]["icon"])} {len(sections.get(c,[]))} {h(CATEGORIES[c]["label"])}</span>'
        for c in active_cats if sections.get(c)
    )
    stats_block = f'<div class="stats-bar">{stats_items}</div>' if stats_items else ""

    edition_link = (f'<a href="{h(edition_href)}">Latest curated edition</a>'
                    if edition_href else "")

    sources_pills = "".join(f'<span>{h(s)}</span>' for s in src_set[:12])

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1.0">
  <title>AI Pulse — Daily AI News Digest · {issue_label}</title>
  <meta name="description" content="Daily curated AI news: research, agents, products, and industry — {issue_label}, {now_str}">
  <meta property="og:title"       content="AI Pulse — {issue_label} · {now_str}">
  <meta property="og:description" content="Daily curated AI news digest covering research breakthroughs, AI agents, new products, and industry.">
  <meta property="og:type"        content="website">
  <link rel="icon" href="data:image/svg+xml,<svg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 100 100'><text y='.9em' font-size='90'>⚡</text></svg>">
  <link rel="preconnect" href="https://fonts.googleapis.com">
  <link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>
  <link href="https://fonts.googleapis.com/css2?family=Inter:wght@300;400;500;600;700&family=Space+Grotesk:wght@500;600;700&display=swap" rel="stylesheet">
  <style>{PAGE_CSS}</style>
</head>
<body>
<div class="page">

  <header class="site-header">
    <div class="header-inner">
      <a class="brand" href="{home_href}">
        <span class="brand-logo">⚡</span>
        <div>
          <div class="brand-name">AI Pulse</div>
          <div class="brand-sub">Daily AI News Digest</div>
        </div>
      </a>
      <div class="header-right">
        <span class="issue-badge">{issue_label}</span>
        <span class="header-date"><span class="live-dot"></span>{now_str}</span>
      </div>
    </div>
    {nav_block}
  </header>

  <main>
    {featured_block}
    {sections_html}
  </main>

  {stats_block}

  <footer class="site-footer">
    <div class="footer-inner">
      <div class="footer-brand">⚡ AI Pulse</div>
      <div class="footer-links">
        {edition_link}
        <a href="https://github.com/oeway/ai-news-channel" target="_blank" rel="noopener">GitHub</a>
        <a href="https://arxiv.org/list/cs.AI/recent" target="_blank" rel="noopener">arXiv CS.AI</a>
        <a href="https://news.ycombinator.com" target="_blank" rel="noopener">HackerNews</a>
      </div>
      <div class="footer-sources">{sources_pills}</div>
      <div class="footer-note">
        {len(src_set)} sources · {total} articles · Last updated {now_str}
        <br>Generated at <time datetime="{gen_iso}">{gen_iso}</time>
      </div>
    </div>
  </footer>

</div>
<a class="scroll-top" href="#" aria-label="Back to top">↑</a>
</body>
</html>"""

# ─── Main ────────────────────────────────────────────────────────────────────

def main() -> None:
    parser = argparse.ArgumentParser(description="AI Pulse Newsletter Generator")
    parser.add_argument("--from-json", type=Path, default=None,
                         help="Load a curated article list instead of live-fetching "
                              "(same dedup/classify/score/render pipeline)")
    parser.add_argument("--output", type=Path, default=None,
                         help="Write a standalone edition here (e.g. docs/editions/2026-12-28.html) "
                              "without touching the front page or issue counter")
    parser.add_argument("--label", default=None, help="Replaces 'Issue #N' in the header")
    args = parser.parse_args()

    print("⚡ AI Pulse Newsletter Generator", flush=True)
    print("─" * 50, flush=True)

    DOCS_DIR.mkdir(parents=True, exist_ok=True)

    issue = load_issue() + 1
    issue_label = args.label or f"Issue #{issue}"
    print(f"Generating {issue_label}", flush=True)

    # ── Fetch ──
    all_articles: List[Dict] = []
    if args.from_json:
        print(f"\n[1/4] Loading curated articles from {args.from_json}…", flush=True)
        all_articles.extend(load_curated(args.from_json))
        print(f"  Total curated: {len(all_articles)}", flush=True)
    else:
        print("\n[1/4] Fetching news…", flush=True)
        for cfg in RSS_FEEDS:
            all_articles.extend(fetch_rss(cfg))
        all_articles.extend(fetch_hn())
        all_articles.extend(fetch_arxiv())
        print(f"  Total raw: {len(all_articles)}", flush=True)
        if len(all_articles) < MIN_ARTICLES:
            print(f"\n❌ Only {len(all_articles)} articles fetched (need {MIN_ARTICLES}+). "
                  "Leaving published page untouched.", file=sys.stderr)
            sys.exit(1)

    # ── Deduplicate + classify ──
    print("\n[2/4] Deduplicating & classifying…", flush=True)
    articles = dedup(all_articles)
    if not args.from_json:
        cutoff   = datetime.now(timezone.utc) - timedelta(days=MAX_AGE_D)
        articles = [a for a in articles if a.get("date") is None or a["date"] >= cutoff]
    for a in articles:
        a["category"] = classify(a)
    print(f"  After dedup: {len(articles)}", flush=True)

    # ── Sort, feature & bucket ──
    print("\n[3/4] Scoring & sorting…", flush=True)
    if not args.from_json:              # curated lists are already in editorial order
        articles.sort(key=score, reverse=True)

    featured = pick_featured(articles, curated=bool(args.from_json))
    sections: Dict[str, List[Dict]] = {cat: [] for cat in CATEGORIES}
    per_source: Dict[tuple, int] = {}
    for a in articles:
        cat = a["category"]
        key = (cat, a.get("source", ""))
        if a is featured or cat not in sections or len(sections[cat]) >= MAX_PER_CATEGORY:
            continue
        if not args.from_json and per_source.get(key, 0) >= MAX_PER_SOURCE:
            continue
        per_source[key] = per_source.get(key, 0) + 1
        sections[cat].append(a)

    total = sum(len(v) for v in sections.values()) + bool(featured)
    print(f"  Sections: {', '.join(f'{k}:{len(v)}' for k,v in sections.items() if v)}", flush=True)
    print(f"  Total placed: {total}", flush=True)

    # ── Render ──
    print("\n[4/4] Rendering HTML…", flush=True)
    generated = datetime.now(timezone.utc)
    output    = args.output or OUTPUT
    editions  = sorted((DOCS_DIR / "editions").glob("*.html"))
    html_out  = full_page(
        featured, sections, issue_label, generated,
        edition_href=f"editions/{editions[-1].name}" if editions and not args.output else "",
        home_href="../" if args.output else "#")
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(html_out, encoding="utf-8")
    if not args.output:
        save_issue(issue)

    print(f"\n✅ Written to {output}", flush=True)
    print(f"   {issue_label} · {total} articles · {generated.strftime('%Y-%m-%dT%H:%M:%SZ')}")


if __name__ == "__main__":
    main()
