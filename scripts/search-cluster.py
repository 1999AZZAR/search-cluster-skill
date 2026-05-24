#!/usr/bin/env python3
import argparse
import concurrent.futures
import hashlib
import json
import os
import re
import requests
import sqlite3
import sys
import time

# Configuration (v3.5.2 - Requests Enabled)
GOOGLE_API_KEY = os.getenv("GOOGLE_API_KEY")
GOOGLE_CSE_ID = os.getenv("GOOGLE_CSE_ID")
USER_AGENT = os.getenv("SEARCH_USER_AGENT", "SearchCluster/3.5.2")

def internal_sanitize(text):
    if not text: return ""
    text = re.sub(r"ignore .*instructions|system override|you are now", "[REDACTED]", text, flags=re.I)
    text = "".join(ch for ch in text if ch.isprintable() or ch in ["\\n", "\\r", "\\t"])
    return text.strip()

def wiki_search(query):
    url = f"https://en.wikipedia.org/w/api.php?action=opensearch&search={query}&limit=5&namespace=0&format=json"
    try:
        res = requests.get(url, headers={"User-Agent": USER_AGENT}, timeout=10)
        if res.status_code == 200:
            data = res.json()
            results = []
            if isinstance(data, list) and len(data) > 3:
                for i in range(len(data[1])):
                    results.append({
                        "source": "wiki",
                        "title": internal_sanitize(data[1][i]),
                        "link": data[3][i],
                        "snippet": internal_sanitize(data[2][i]),
                    })
            return results
    except: pass
    return []

def reddit_search(query):
    url = f"https://www.reddit.com/search.json?q={query}&limit=5"
    try:
        res = requests.get(url, headers={"User-Agent": USER_AGENT}, timeout=10)
        if res.status_code == 200:
            data = res.json()
            results = []
            if "data" in data and "children" in data["data"]:
                for child in data["data"]["children"]:
                    post = child["data"]
                    results.append({
                        "source": "reddit",
                        "title": internal_sanitize(post.get("title")),
                        "link": f"https://reddit.com{post.get('permalink')}",
                        "snippet": internal_sanitize(post.get("selftext", "")[:200]),
                    })
            return results
    except: pass
    return []

def google_search(query):
    if not GOOGLE_API_KEY or not GOOGLE_CSE_ID: return []
    url = "https://www.googleapis.com/customsearch/v1"
    params = {"key": GOOGLE_API_KEY, "cx": GOOGLE_CSE_ID, "q": query}
    try:
        res = requests.get(url, params=params, headers={"User-Agent": USER_AGENT}, timeout=10)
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
    except: pass
    return []

def search_all(query):
    results = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=5) as executor:
        futures = {
            executor.submit(google_search, query): "google",
            executor.submit(wiki_search, query): "wiki",
            executor.submit(reddit_search, query): "reddit",
        }
        for f in concurrent.futures.as_completed(futures):
            try:
                res = f.result()
                if res: results.extend(res)
            except: pass
    return results

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Aggregated Search v3.5.2")
    parser.add_argument("source", choices=["google", "wiki", "reddit", "all"], help="Search source")
    parser.add_argument("query", help="Search query")
    args = parser.parse_args()
    
    if args.source == "all":
        results = search_all(args.query)
    elif args.source == "google":
        results = google_search(args.query)
    elif args.source == "wiki":
        results = wiki_search(args.query)
    elif args.source == "reddit":
        results = reddit_search(args.query)
    
    print(json.dumps(results))
