#!/usr/bin/env python3
import argparse
import concurrent.futures
import html
import json
import os
import re
import sys
from urllib.parse import parse_qs, unquote, urlparse

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

# Configuration (v3.5.4 - Intelligent Fallback)
GOOGLE_API_KEY = os.getenv("GOOGLE_API_KEY")
GOOGLE_CSE_ID = os.getenv("GOOGLE_CSE_ID")
NEWSAPI_KEY = os.getenv("NEWSAPI_KEY")
USER_AGENT = os.getenv("SEARCH_USER_AGENT", "SearchCluster/3.5.4")
# DuckDuckGo blocks non-browser user agents; use a real browser UA for the POST endpoint.
BROWSER_UA = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0 Safari/537.36"
TIMEOUT = (5, 15)


def build_session():
    retry = Retry(
        total=2,
        connect=2,
        read=2,
        backoff_factor=0.5,
        status_forcelist=(429, 500, 502, 503, 504),
        allowed_methods=("GET", "POST"),
    )
    session = requests.Session()
    session.mount("https://", HTTPAdapter(max_retries=retry))
    return session


SESSION = build_session()


def warn(provider, error):
    print(f"search-cluster: {provider}: {error}", file=sys.stderr)

def internal_sanitize(text):
    if not text:
        return ""
    text = html.unescape(str(text))
    text = re.sub(r"ignore .*instructions|system override|you are now", "[REDACTED]", text, flags=re.I)
    text = "".join(ch for ch in text if ch.isprintable() or ch in ["\\n", "\\r", "\\t"])
    return text.strip()

def simplify_query(query):
    # Remove common filler words and question starters to help Wiki search
    q = query.lower()
    q = re.sub(r"^(how to|why|what is|best|top 10|guide to|understanding the|the)\\s+", "", q)
    q = re.sub(r"\\s+in 202[0-9]$|\\s+202[0-9]$", "", q)
    return q.strip()

def wiki_search(query, simplify=True):
    search_q = query
    if simplify:
        search_q = simplify_query(query)

    url = "https://en.wikipedia.org/w/api.php"
    try:
        res = SESSION.get(
            url,
            params={"action": "opensearch", "search": search_q, "limit": 8, "namespace": 0, "format": "json"},
            headers={"User-Agent": USER_AGENT},
            timeout=TIMEOUT,
        )
        res.raise_for_status()
        data = res.json()
        if not isinstance(data, list) or len(data) < 4:
            return []
        return [
            {
                "source": "wiki",
                "title": internal_sanitize(title),
                "link": link,
                "snippet": internal_sanitize(snippet),
            }
            for title, snippet, link in zip(data[1], data[2], data[3])
            if title and link
        ]
    except (requests.RequestException, ValueError, TypeError) as error:
        warn("wiki", error)
        return []

def reddit_search(query):
    # Reddit search works better with simplified queries too
    q = simplify_query(query)
    url = "https://www.reddit.com/search.json"
    try:
        res = SESSION.get(url, params={"q": q, "limit": 5, "raw_json": 1}, headers={"User-Agent": USER_AGENT}, timeout=TIMEOUT)
        res.raise_for_status()
        children = res.json().get("data", {}).get("children", [])
        results = []
        for child in children:
            post = child.get("data", {})
            permalink = post.get("permalink")
            if post.get("title") and permalink:
                results.append({
                    "source": "reddit",
                    "title": internal_sanitize(post["title"]),
                    "link": f"https://www.reddit.com{permalink}",
                    "snippet": internal_sanitize(post.get("selftext", "")[:500]),
                })
        return results
    except (requests.RequestException, ValueError, TypeError) as error:
        warn("reddit", error)
        return []

def google_search(query):
    if not GOOGLE_API_KEY or not GOOGLE_CSE_ID: return []
    url = "https://www.googleapis.com/customsearch/v1"
    params = {"key": GOOGLE_API_KEY, "cx": GOOGLE_CSE_ID, "q": query}
    try:
        res = SESSION.get(url, params=params, headers={"User-Agent": USER_AGENT}, timeout=TIMEOUT)
        if res.status_code == 200:
            data = res.json()
            results = []
            for item in data.get("items", []):
                results.append({
                    "source": "google",
                    "title": internal_sanitize(item.get("title")),
                    "link": item.get("link"),
                    "snippet": internal_sanitize(item.get("snippet", "")),
                })
            return results
        else:
            # Fallback to DDG + Wiki if Google is over quota / blocked
            return ddg_search(query) + wiki_search(query)
    except (requests.RequestException, ValueError, TypeError) as error:
        warn("google", error)
        return ddg_search(query) + wiki_search(query)

def news_search(query):
    """NewsAPI.org - reliable structured news search (requires NEWSAPI_KEY)."""
    if not NEWSAPI_KEY:
        return []
    url = "https://newsapi.org/v2/everything"
    params = {
        "q": query,
        "apiKey": NEWSAPI_KEY,
        "pageSize": 8,
        "sortBy": "relevancy",
        "language": "en",
    }
    try:
        res = SESSION.get(url, params=params, headers={"User-Agent": USER_AGENT}, timeout=TIMEOUT)
        if res.status_code == 200:
            data = res.json()
            results = []
            for a in data.get("articles", []):
                if not a.get("title") or not a.get("url"):
                    continue
                results.append({
                    "source": "news",
                    "title": internal_sanitize(a["title"]),
                    "link": a["url"],
                    "snippet": internal_sanitize(a.get("description", "") or ""),
                })
            return results
    except (requests.RequestException, ValueError, TypeError) as error:
        warn("news", error)
    return []


def normalize_ddg_link(link):
    if link.startswith("//"):
        link = "https:" + link
    parsed = urlparse(link)
    if parsed.netloc.endswith("duckduckgo.com"):
        target = parse_qs(parsed.query).get("uddg", [""])[0]
        return unquote(target)
    return link

def ddg_search(query):
    """DuckDuckGo HTML endpoint - reliable free source (no API key)."""
    url = "https://html.duckduckgo.com/html/"
    try:
        res = SESSION.post(url, data={"q": query}, headers={"User-Agent": BROWSER_UA}, timeout=TIMEOUT)
        if res.status_code != 200:
            return []
        response_html = res.text
        results = []
        # Each result block: <a class="result__a" href="LINK">TITLE</a> ... <a class="result__snippet" ...>SNIPPET</a>
        blocks = re.split(r'class="result__a"', response_html)
        for block in blocks[1:]:
            link_m = re.search(r'href="([^"]+)"', block)
            title_m = re.search(r'>([^<]+)</a>', block)
            snip_m = re.search(r'class="result__snippet"[^>]*>(.*?)</a>', block, re.S)
            if not link_m or not title_m:
                continue
            link = normalize_ddg_link(html.unescape(link_m.group(1)))
            title = re.sub(r'<[^>]+>', '', title_m.group(1)).strip()
            snippet = ""
            if snip_m:
                snippet = re.sub(r'<[^>]+>', '', snip_m.group(1)).strip()
            if link.startswith("http") and "duckduckgo.com" not in link:
                results.append({
                    "source": "ddg",
                    "title": internal_sanitize(title),
                    "link": link,
                    "snippet": internal_sanitize(snippet),
                })
        return results[:8]
    except requests.RequestException as error:
        warn("ddg", error)
        return []


def deduplicate(results):
    unique = []
    seen = set()
    for item in results:
        if not isinstance(item, dict):
            continue
        title = internal_sanitize(item.get("title"))
        link = item.get("link")
        if not title or not isinstance(link, str) or not link.startswith(("http://", "https://")):
            continue
        key = link.rstrip("/").lower()
        if key in seen:
            continue
        seen.add(key)
        unique.append({
            "source": internal_sanitize(item.get("source")),
            "title": title,
            "link": link,
            "snippet": internal_sanitize(item.get("snippet")),
        })
    return unique

def search_all(query):
    results = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=5) as executor:
        futures = {
            executor.submit(news_search, query): "news",
            executor.submit(ddg_search, query): "ddg",
            executor.submit(google_search, query): "google",
            executor.submit(wiki_search, query): "wiki",
            executor.submit(reddit_search, query): "reddit",
        }
        for f in concurrent.futures.as_completed(futures):
            try:
                res = f.result()
                if res: results.extend(res)
            except Exception as error:
                warn(futures[f], error)
    return deduplicate(results)

if __name__ == "__main__":
    try:
        from dotenv import load_dotenv
    except ImportError:
        load_dotenv = None
    script_dir = os.path.dirname(os.path.abspath(__file__))
    for d in [script_dir, os.path.dirname(script_dir), os.path.dirname(os.path.dirname(script_dir))]:
        env_path = os.path.join(d, ".env")
        if load_dotenv and os.path.exists(env_path):
            load_dotenv(env_path)
            GOOGLE_API_KEY = os.getenv("GOOGLE_API_KEY")
            GOOGLE_CSE_ID = os.getenv("GOOGLE_CSE_ID")
            NEWSAPI_KEY = os.getenv("NEWSAPI_KEY")
            USER_AGENT = os.getenv("SEARCH_USER_AGENT", "SearchCluster/3.5.4")
            if GOOGLE_API_KEY and GOOGLE_CSE_ID:
                break

    parser = argparse.ArgumentParser(description="Aggregated Search v3.5.4")
    parser.add_argument("source", choices=["google", "wiki", "reddit", "ddg", "news", "all"], help="Search source")
    parser.add_argument("query", help="Search query")
    args = parser.parse_args()

    if args.source == "all":
        results = search_all(args.query)
    elif args.source == "google":
        results = google_search(args.query)
    elif args.source == "wiki":
        results = wiki_search(args.query)
    elif args.source == "ddg":
        results = ddg_search(args.query)
    elif args.source == "news":
        results = news_search(args.query)
    elif args.source == "reddit":
        results = reddit_search(args.query)

    print(json.dumps(deduplicate(results), ensure_ascii=False))
