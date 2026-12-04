#!/usr/bin/env python3
"""Link checker for the museum guides (stdlib only, no browser).
Usage: python3 tools/check_links.py [--passes N] [--page FILE] | --selftest
Exit: 1 = a URL BAD in all passes, 2 = BAD in some passes only, 0 = clean."""
import argparse, glob, html, json, os, re, sys, threading, time, urllib.error, urllib.request
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import quote, unquote, urlparse

UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/124.0 Safari/537.36")
SKIP_HOSTS = ("fonts.googleapis.com", "fonts.gstatic.com", "wa.me", "itzikzi.github.io")
BLOCKED = ("smarthistory.org", "musee-orsay.fr", "ticket.louvre.fr", "britishmuseum.org")
PACE = {"youtube.com": 0.3, "spotify.com": 1.2, "wikipedia.org": 1.5}  # seconds between requests per host (suffix match)
ID = r"[\w-]{11}"


def host_in(host, names):
    return any(host == n or host.endswith("." + n) for n in names)


def collect(text):
    """Return (urls, pairs): set of URLs and set of (youtube_id, second|None)."""
    t = text.replace("\\/", "/").replace("\\u0026", "&").replace("&amp;", "&")
    urls = set()
    for m in re.finditer(r"""(["'`]?)(https?://[^\s"'`<>\\]+)""", t):
        q, start, end, u = m.group(1), m.start(2), m.end(), m.group(2)
        if q:  # inside quotes the URL runs to the closing quote: Hebrew titles hold ' and escaped "
            out, end = [], start
            esc = t[max(0, start - 2):start - 1] == "\\"  # opened by an escaped quote (HTML inside a JS string): closed by one too
            while end < len(t) and t[end] != q and t[end] not in " \n\t<>":
                if t[end] == "\\":
                    if t[end + 1:end + 2] not in ("'", '"') or (esc and t[end + 1] == q):
                        break
                    end += 1
                out.append(t[end])
                end += 1
            u = "".join(out)
        strip = ",." if q else "\"'\\,."
        u = u.rstrip(strip)
        while u.endswith(")") and u.count(")") > u.count("("):  # keep the ) of Wikipedia-style titles
            u = u[:-1].rstrip(strip)
        if (re.match(r"""["'`]\s*\+""", t[end:end + 4]) or re.search(r"""\b[A-Z_]+\s*=\s*["'`]$""", t[max(0, start - 20):start]) or "${" in u or u.endswith("=")
                or host_in(urlparse(u).hostname or "", SKIP_HOSTS)):
            continue  # JS string prefix / template fragment / own or font hosts
        urls.add(u)
    pairs = set()
    # ["label","https://www.youtube.com/watch?v=ID",sec]  (double or single quotes)
    for i, s in re.findall(r"""\[\s*["'][^"'\]]*["']\s*,\s*["']https?://www\.youtube\.com/watch\?v=(%s)["']\s*,\s*(\d+)\s*\]""" % ID, t):
        pairs.add((i, int(s)))
    # "vid":"ID","sec":n
    for i, s in re.findall(r""""vid"\s*:\s*"(%s)"\s*,\s*"sec"\s*:\s*(\d+)""" % ID, t):
        pairs.add((i, int(s)))
    # British Museum: const YT=[ ['key','chk',[['label','ID',sec],...],'text'], ... ];
    yt = {}
    m = re.search(r"const YT=\[(.*?)\n\s*\];", t, re.S)
    if m:
        for key, chk, body in re.findall(r"\[\s*'([^']*)'\s*,\s*'([^']*)'\s*,\s*\[(\[.*?\])\s*\]\s*,", m.group(1), re.S):
            for i, s in re.findall(r"\[\s*'[^']*'\s*,\s*'(%s)'\s*,\s*(\d+)\s*\]" % ID, body):
                pairs.add((i, int(s)))
                yt.setdefault((key, chk), i)
    # British Museum: const ELAB=[{key,chk,video?,points:[{tm:"m:ss"}]}]  (video falls back to the YT entry)
    m = re.search(r"const ELAB=(\[)", t)
    if m:
        try:
            elab, _ = json.JSONDecoder().raw_decode(t, m.start(1))
        except ValueError:
            elab = []
        for e in elab:
            vid = e.get("video") or yt.get((e.get("key"), e.get("chk")))
            if not vid:
                continue
            for p in e.get("points", []):
                tm = p.get("tm")
                pairs.add((vid, sum(int(x) * 60 ** k for k, x in enumerate(reversed(tm.split(":")))) if tm else None))
    return urls, pairs


def selftest():
    s = r'''<a href="https://example.com/a?x=1&amp;y=2).">a</a> "https:\/\/example.com\/b&c=1"
    https://wa.me/1 https://fonts.gstatic.com/x `https://example.com/${id}` 'https://www.youtube.com/watch?v='+id
    const SP='https://open.spotify.com/episode/', BBC_T='http://bbc.co.uk/x/episode';
    ["YouTube","https://www.youtube.com/watch?v=abcdefghijk",25] {"vid":"abcdefghijk","sec":36}
    const YT=[
     ['rosetta','100 Objects #33',[['YouTube 1','3PVyIV-b5K0',13],['YouTube 2','nSblOYPRbRo',0]],`t`]
    ];
    const ELAB=[{"key":"rosetta","chk":"100 Objects #33","points":[{"tm":"1:05","txt":"x"},{"tm":"","txt":"y"}]}];
    {"he":"https://he.wikipedia.org/wiki/גאר_ד'אורסה","x":"https://he.wikipedia.org/wiki/ד\"ר_גאשה"}
    const INFO_HTML="<a href=\"https://example.com/in-json\" target=\"_blank\">x</a>";'''
    urls, pairs = collect(s)
    assert urls == {"https://example.com/a?x=1&y=2", "https://example.com/b&c=1",
                    "https://www.youtube.com/watch?v=abcdefghijk", "https://example.com/in-json",
                    "https://he.wikipedia.org/wiki/גאר_ד'אורסה", 'https://he.wikipedia.org/wiki/ד"ר_גאשה'}, urls
    assert pairs == {("abcdefghijk", 25), ("abcdefghijk", 36), ("3PVyIV-b5K0", 13),
                     ("nSblOYPRbRo", 0), ("3PVyIV-b5K0", 65), ("3PVyIV-b5K0", None)}, pairs
    global get
    real, get = get, lambda u: (200, json.dumps({"query": {
        "normalized": [{"from": "mona Lisa", "to": "Mona Lisa"}], "redirects": [{"from": "Mona Lisa", "to": "Mona Lisa (painting)"}],
        "pages": {"1": {"title": "Mona Lisa (painting)"}, "-1": {"title": "Nope", "missing": ""}}}}))
    wiki_batch(["https://en.wikipedia.org/wiki/mona_Lisa", "https://en.wikipedia.org/wiki/Nope#x", "https://example.com/wiki/Z"])
    assert _wiki == {"https://en.wikipedia.org/wiki/mona_Lisa": ("OK", "200"),
                     "https://en.wikipedia.org/wiki/Nope#x": ("BAD", "no such page")}, _wiki
    get = real
    _wiki.clear()
    print("selftest OK")


# ---------- checking ----------
_locks = {}
_throttled = set()
_last = {}
_glock = threading.Lock()


def get(url, binary=False):
    """GET politely (paced per host). Returns (status, body text). Status 0 = network error."""
    host = urlparse(url).hostname or ""
    with _glock:
        lock = _locks.setdefault(host, threading.Lock())
    gap = next((g for h, g in PACE.items() if host_in(host, (h,))), 0)
    with lock:  # one request at a time per host (only paced hosts matter)
        wait = _last.get(host, 0) + gap - time.time()
        if wait > 0:
            time.sleep(wait)
        if host in _throttled:  # host already said 429 twice this pass: stop hammering it
            return 429, ""
        st, body, ra = _once(url)
        if st == 429:  # slow down: wait Retry-After once, retry once, then give the host up for this pass
            time.sleep(min(ra, 10))
            st, body, ra = _once(url)
            if st == 429:
                _throttled.add(host)
        _last[host] = time.time()
        return st, body


def _once(url):
    if True:
        try:
            url = quote(url, safe=":/?#[]@!$&'()*+,;=%~")  # non-ASCII (Hebrew) titles
            ua = "museum-guide-linkcheck/1.0" if "/w/api.php?" in url else UA  # the API is meant for scripts
            req = urllib.request.Request(url, headers={"User-Agent": ua, "Accept": "*/*"})
            with urllib.request.urlopen(req, timeout=25) as r:
                return r.status, r.read(4_000_000).decode("utf-8", "replace"), 0
        except urllib.error.HTTPError as e:
            return e.code, "", int(e.headers.get("Retry-After") or 5) if (e.headers.get("Retry-After") or "5").isdigit() else 5
        except Exception as e:
            return 0, str(e)[:60], 0


_wb = {}


def wayback(url):
    if url not in _wb:
        s, body = get("https://archive.org/wayback/available?url=" + quote(url, safe=""))
        try:
            snap = json.loads(body)["archived_snapshots"].get("closest", {})
            _wb[url] = ("SOFT-OK", "snapshot") if snap.get("status") == "200" else ("UNKNOWN", "no snapshot")
        except Exception:
            _wb[url] = ("UNKNOWN", "wayback %s" % s)
    return _wb[url]


_wiki = {}


def wiki_batch(urls):
    """Wikipedia: one API call per 20 titles. Fetching every article page gets the whole host 429."""
    by = {}
    for u in urls:
        p = urlparse(u)
        if host_in(p.hostname or "", ("wikipedia.org",)) and p.path.startswith("/wiki/") and "#:~:text=" not in u:
            by.setdefault(p.hostname, {}).setdefault(unquote(p.path[6:]).replace("_", " "), []).append(u)
    for host, titles in by.items():
        names = sorted(titles)
        for i in range(0, len(names), 20):
            chunk = names[i:i + 20]
            s, body = get("https://%s/w/api.php?action=query&format=json&redirects=1&titles=%s" % (host, quote("|".join(chunk), safe="")))
            try:
                q = json.loads(body)["query"]
            except Exception:
                q = None
            hop = {x["from"]: x["to"] for x in (q or {}).get("normalized", [])}
            red = {x["from"]: x["to"] for x in (q or {}).get("redirects", [])}
            pages = list((q or {}).get("pages", {}).values())
            gone = {x["title"] for x in pages if "missing" in x or "invalid" in x}
            have = {x["title"] for x in pages} - gone
            for t in chunk:
                e = hop.get(t, t)
                for _ in range(5):  # follow redirect hops
                    e = red.get(e, e)
                r = ("OK", "200") if e in have else ("BAD", "no such page") if e in gone else ("UNKNOWN", "api %s" % s)
                for u in titles[t]:
                    _wiki[u] = r


def norm(s):
    s = re.sub(r"<(script|style).*?</\1>|<[^>]+>", " ", s, flags=re.S)
    s = html.unescape(s).translate({0x2018: "'", 0x2019: "'", 0x201c: '"', 0x201d: '"', 0xa0: " "})
    return re.sub(r"\s+", " ", s).lower()


def check_fragment(url):
    base, frag = url.split("#:~:text=", 1)
    s, body = get(base)
    if s != 200:
        return "BAD", str(s)
    page = norm(body)
    for part in frag.split("&")[0].split(","):
        part = unquote(part)  # prefix- / -suffix context markers are dropped
        part = part[:-1] if part.endswith("-") else part[1:] if part.startswith("-") else part
        if part and norm(part).strip() not in page:
            return "BAD", "fragment text not found"
    return "OK", "200"


def status(s, ok=(200,)):
    return ("OK" if s in ok else "UNKNOWN" if s in (429, 503) else "BAD"), str(s)


def check_url(url):
    p = urlparse(url)
    if host_in(p.hostname or "", BLOCKED):
        return wayback(url)
    if url in _wiki:
        return _wiki[url]
    if "#:~:text=" in url:
        return check_fragment(url)
    if p.hostname == "open.spotify.com":
        return status(get("https://open.spotify.com/oembed?url=" + quote(url, safe=""))[0])
    return status(get(url)[0])


def check_yt(vid, secs, first):
    if first:
        s, body = get("https://www.youtube.com/watch?v=%s&hl=en" % vid)
        if s == 429:
            return "UNKNOWN", "429"
        m = re.search(r'"lengthSeconds":"(\d+)"', body)
        if not m:
            return "BAD", "unavailable (%s)" % s
        n = int(m.group(1))
        over = sorted(x for x in secs if x is not None and x >= n)
        return ("BAD", "sec %s >= length %d" % (over, n)) if over else ("OK", "len %d" % n)
    u = quote("https://www.youtube.com/watch?v=" + vid, safe="")
    return status(get("https://www.youtube.com/oembed?format=json&url=" + u)[0])


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--passes", type=int, default=1)
    ap.add_argument("--page")
    ap.add_argument("--selftest", action="store_true")
    a = ap.parse_args()
    if a.selftest:
        return selftest()
    root = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
    page = a.page or next(f for f in sorted(glob.glob(os.path.join(root, "*.html")))
                          if os.path.basename(f) != "index.html")
    urls, pairs = collect(open(page, encoding="utf-8").read())
    yt = {}
    for i, s in pairs:
        yt.setdefault(i, set()).add(s)
    plain = set()
    for u in urls:  # YouTube watch links are checked by id, the rest as URLs
        m = re.match(r"https?://(?:www\.)?youtube\.com/watch\?v=(%s)" % ID, u)
        if m:
            yt.setdefault(m.group(1), set())
        else:
            plain.add(u)
    print("page %s: links=%d (non-YouTube %d), youtube ids=%d, (id,second) pairs=%d"
          % (os.path.basename(page), len(urls), len(plain), len(yt), len([p for p in pairs if p[1] is not None])))
    jobs = {("yt", i): None for i in yt} | {("url", u): None for u in plain}
    hist = {k: [] for k in jobs}
    for n in range(1, a.passes + 1):
        def run(k):
            return k, (check_yt(k[1], yt[k[1]], n == 1) if k[0] == "yt" else check_url(k[1]))
        _throttled.clear()
        _wiki.clear()
        wiki_batch(plain)
        with ThreadPoolExecutor(8) as ex:
            res = dict(ex.map(run, jobs))
        for k, r in res.items():
            hist[k].append(r)
        c = [sum(r[0] == x for r in res.values()) for x in ("OK", "BAD", "SOFT-OK", "UNKNOWN")]
        print("pass %d: OK=%d BAD=%d SOFT-OK=%d UNKNOWN=%d" % ((n,) + tuple(c)))
    rc = 0
    bad = [(k, h) for k, h in hist.items() if any(r[0] == "BAD" for r in h)]
    if bad:
        rc = 1 if any(all(r[0] == "BAD" for r in h) for _, h in bad) else 2
    for title, want in (("NOT OK", lambda h: any(r[0] == "BAD" for r in h) or (any(r[0] == "UNKNOWN" for r in h) and not all(r[0] in ("SOFT-OK", "UNKNOWN") for r in h))),
                        ("NEED HAND CHECK in a browser (blocked hosts, not counted as broken)", lambda h: all(r[0] in ("SOFT-OK", "UNKNOWN") for r in h) and any(r[0] != "OK" for r in h))):
        rows = sorted((k, h) for k, h in hist.items() if want(h))
        if rows:
            print("\n== %s: %d" % (title, len(rows)))
            for k, h in rows:
                name = "youtube:%s %s" % (k[1], sorted(x for x in yt[k[1]] if x is not None)[-3:]) if k[0] == "yt" else k[1]
                print("  %s | %s" % (name, " | ".join("%s %s" % r for r in h)))
    return rc


if __name__ == "__main__":
    sys.exit(main())
