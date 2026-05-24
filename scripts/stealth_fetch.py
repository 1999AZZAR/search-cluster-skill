import json
import sys
import urllib.parse

from scrapling import StealthyFetcher


def extract_actual_url(ddg_url):
    """DuckDuckGo uses redirect links. This extracts the true target URL."""
    if not ddg_url:
        return ""
    if "uddg=" in ddg_url:
        parsed = urllib.parse.urlparse(ddg_url)
        params = urllib.parse.parse_qs(parsed.query)
        if "uddg" in params:
            return params["uddg"][0]
    return ddg_url


def main():
    if len(sys.argv) < 2:
        print(json.dumps({"error": "No query provided"}))
        sys.exit(1)

    query = sys.argv[1]
    # quote_plus safely handles special characters, +, and spaces
    safe_query = urllib.parse.quote_plus(query)
    url = f"https://duckduckgo.com/html/?q={safe_query}"

    fetcher = StealthyFetcher()

    try:
        # Adding a timeout prevents the stealth fetcher from hanging indefinitely
        page = fetcher.fetch(url, timeout=15)
        results = []

        for block in page.css("div.result"):
            # normalize-space(.) safely grabs all text inside the node, including <b> tags
            title = block.css("a.result__a").xpath("normalize-space(.)").get()
            raw_link = block.css("a.result__a::attr(href)").get()
            snippet = block.css("a.result__snippet").xpath("normalize-space(.)").get()

            true_link = extract_actual_url(raw_link)

            if title and true_link:
                results.append(
                    {
                        "source": "scrapling",
                        "title": title.strip(),
                        "link": true_link,
                        "snippet": snippet.strip() if snippet else "",
                    }
                )

        print(json.dumps(results))

    except Exception as e:
        # Output clean JSON even on failure so the parent subprocess doesn't crash
        print(json.dumps({"error": str(e)}))
        sys.exit(1)


if __name__ == "__main__":
    main()
