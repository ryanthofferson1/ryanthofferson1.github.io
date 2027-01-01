#!/usr/bin/env python3
"""One-time export of the "Việt Nam" channel list to channels.txt + channels_info.json.

Runs vntv.html in headless Chromium against the cached playlists in m3u/, so the
names, numbers and link order are exactly the ones the app shows.
Afterwards channels.txt is yours to edit; use --force only to rebuild from scratch.
"""
import json
import sys
from pathlib import Path
from urllib.parse import unquote, urlsplit

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parent.parent
RAW = "https://raw.githubusercontent.com/ryanthofferson1/ryanthofferson1.github.io/main/"
PAGE = "http://vntv.local/vntv.html"

COLLECT = """async () => {
  await loadIptv();
  const meta = {};
  tv.raw.forEach(c => Object.assign(meta, c.linkMeta || {}));
  return tv.all.slice().sort((a, b) => a.num - b.num).map(c => ({
    name: c.name, num: c.num, logo: c.logo || '', group: c.group || '', ua: c.ua || '',
    links: (c.links || [c.url]).map(u => ({url: u, ...(meta[u] || {})}))
  }));
}"""


def serve(route):
    url = route.request.url
    if url == PAGE:
        return route.fulfill(path=ROOT / "vntv.html", content_type="text/html; charset=utf-8")
    if url.startswith(RAW + "m3u/"):
        file = ROOT / "m3u" / Path(unquote(urlsplit(url).path)).name
        if file.is_file():
            return route.fulfill(body=file.read_bytes(), content_type="text/plain; charset=utf-8",
                                 headers={"Access-Control-Allow-Origin": "*"})
    return route.abort()  # nothing else is needed (and no old channels.txt is read)


def main():
    out = ROOT / "info" / "channels.txt"
    if out.exists() and "--force" not in sys.argv:
        print("info/channels.txt already exists; not overwriting your edits (use --force).")
        return 0

    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page()
        page.route("**/*", serve)
        page.goto(PAGE)
        channels = page.evaluate(COLLECT)
        browser.close()

    if not channels:
        print("No channels found; nothing written.", file=sys.stderr)
        return 1

    blocks, info = [], {}
    for c in channels:
        urls = [l["url"].replace('"', "%22") for l in c["links"]]
        blocks.append(f'{c["name"]}: {c["num"]}\n' + ", ".join(f'"{u}"' for u in urls))
        for url, link in zip(urls, c["links"]):
            info[url] = {k: v for k, v in (
                ("kind", link.get("kind")), ("lic", link.get("lic")),
                ("logo", c["logo"]), ("group", c["group"]), ("ua", c["ua"])) if v}

    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text("\n\n".join(blocks) + "\n", encoding="utf-8")
    (ROOT / "info" / "channels_info.json").write_text(
        json.dumps(info, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    print(f"Wrote {len(channels)} channels, {len(info)} links.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
