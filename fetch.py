"""消えた行政文書：各府省の報道発表・審議会などのページから公開資料（PDF・Excelなど）へのリンクを定期的に記録し、
前回あったのに消えた資料（URLも見つからない）と、同じURLのまま中身が差し替えられた資料（大きさ・更新日時の変化）を見つける。"""
import datetime as dt
import gzip
import json
import re
from collections import Counter, defaultdict, deque
from urllib.parse import urlparse

from lib import oc

SEEDS = [("内閣府", "https://www.cao.go.jp/press/houdou.html"), ("内閣官房", "https://www.cas.go.jp/jp/houdou/index.html"),
         ("首相官邸", "https://www.kantei.go.jp/jp/singi/index.html"), ("総務省", "https://www.soumu.go.jp/menu_news/s-news/index.html"),
         ("法務省", "https://www.moj.go.jp/hisho/kouhou/press_index.html"), ("外務省", "https://www.mofa.go.jp/mofaj/press/release/index.html"),
         ("財務省", "https://www.mof.go.jp/public_relations/index.html"), ("文部科学省", "https://www.mext.go.jp/b_menu/houdou/index.htm"),
         ("文部科学省", "https://www.mext.go.jp/b_menu/shingi/index.htm"), ("厚生労働省", "https://www.mhlw.go.jp/stf/houdou/index.html"),
         ("厚生労働省", "https://www.mhlw.go.jp/stf/shingi/indexshingi.html"), ("農林水産省", "https://www.maff.go.jp/j/press/index.html"),
         ("経済産業省", "https://www.meti.go.jp/press/index.html"), ("経済産業省", "https://www.meti.go.jp/shingikai/index.html"),
         ("国土交通省", "https://www.mlit.go.jp/report/press/index.html"), ("環境省", "https://www.env.go.jp/press/index.html"),
         ("防衛省", "https://www.mod.go.jp/j/press/news/index.html"), ("金融庁", "https://www.fsa.go.jp/news/index.html"),
         ("消費者庁", "https://www.caa.go.jp/notice/"), ("デジタル庁", "https://www.digital.go.jp/news"),
         ("こども家庭庁", "https://www.cfa.go.jp/news/"), ("復興庁", "https://www.reconstruction.go.jp/topics/main-cat1/sub-cat1-1/index.html")]
DOC = re.compile(r"\.(pdf|xlsx?|docx?|pptx?|csv|zip)(\?.*)?$", re.I)
PAGES_PER_SEED = 40
CHECK_GONE = 400        # 1回に確かめる「リンクが消えた資料」の数
CHECK_SAME = 300        # 1回に大きさ・更新日時を確かめる資料の数
STATE = oc.OUT / "state" / "inventory.json.gz"


def head(url):
    oc._polite(url)
    try:
        r = oc._session.head(url, allow_redirects=True, timeout=60)
        if r.status_code in (405, 403):
            r = oc._session.get(url, stream=True, timeout=60)
            r.close()
        return r.status_code, r.headers.get("Content-Length"), r.headers.get("Last-Modified") or r.headers.get("ETag"), r.url
    except Exception as e:  # noqa
        return None, None, None, str(e)


def crawl(ministry, seed):
    host = urlparse(seed).netloc
    base = seed.rsplit("/", 1)[0] + "/"
    q, seen, docs = deque([seed]), {seed}, {}
    n = 0
    while q and n < PAGES_PER_SEED:
        u = q.popleft()
        try:
            html = oc.decode(oc.get(u, retries=2))
        except oc.DataError:
            continue
        n += 1
        for link, text, before in oc.anchors(u, r".", html=html):
            p = urlparse(link)
            if p.netloc != host:
                continue
            link = link.split("#")[0]
            if DOC.search(link):
                docs.setdefault(link, (text or before[-40:]).strip()[:120])
            elif link.startswith(base) and link not in seen and re.search(r"(\.html?|/)$", link) and len(seen) < 400:
                seen.add(link); q.append(link)
    oc.log(ministry, seed, "pages", n, "docs", len(docs))
    return docs


def wayback(url):
    try:
        j = oc.get("https://archive.org/wayback/available", params={"url": url}, as_json=True, retries=1)
        s = (j.get("archived_snapshots") or {}).get("closest") or {}
        return s.get("url", "")
    except oc.DataError:
        return ""


def run():
    today = dt.date.today().isoformat()
    inv = json.loads(gzip.decompress(STATE.read_bytes())) if STATE.exists() else {}
    first_run = not inv
    found = {}
    ok = 0
    for m, s in SEEDS:
        d = crawl(m, s)
        if d:
            ok += 1
        for u, t in d.items():
            found[u] = (m, t)
    oc.check(ok >= 10 and len(found) > 1000, "取得できた資料が少なすぎます(サイト%d, 資料%d)" % (ok, len(found)))
    for u, (m, t) in found.items():
        x = inv.setdefault(u, {"m": m, "t": t, "first": today, "status": "live"})
        x["seen"] = today
        if t and len(t) > len(x.get("t", "")):
            x["t"] = t
        if x.get("status") == "gone":
            x["status"], x["back"] = "live", today
    # リンクが消えた資料：URLがまだあるか確かめる
    missing = [u for u, x in inv.items() if x.get("status") == "live" and x.get("seen") != today]
    missing.sort(key=lambda u: inv[u].get("checked", ""))
    for u in missing[:CHECK_GONE]:
        st, ln, lm, final = head(u)
        x = inv[u]
        x["checked"] = today
        if st in (404, 410) or (st == 200 and final and final != u and not DOC.search(final)):
            x["status"], x["gone"] = "gone", today
            x["wb"] = wayback(u)
        elif st == 200:
            x["status"] = "unlinked"     # リンクは消えたがURLは残っている
    # 差し替え：同じURLで大きさ・更新日時が変わった
    live = [u for u, x in inv.items() if x.get("status") == "live"]
    live.sort(key=lambda u: inv[u].get("hchk", ""))
    for u in live[:CHECK_SAME]:
        st, ln, lm, final = head(u)
        x = inv[u]
        x["hchk"] = today
        if st != 200:
            continue
        sig = "%s|%s" % (ln, lm)
        if x.get("sig") and x["sig"] != sig and ln and x["sig"].split("|")[0] != ln:
            x.setdefault("repl", []).append({"date": today, "old": x["sig"], "new": sig})
            if not x.get("wb"):
                x["wb"] = wayback(u)
        x["sig"] = sig
    STATE.parent.mkdir(parents=True, exist_ok=True)
    STATE.write_bytes(gzip.compress(json.dumps(inv, ensure_ascii=False, separators=(",", ":")).encode()))

    gone = sorted([{"title": x["t"] or u.rsplit("/", 1)[-1], "ministry": x["m"], "gone": x["gone"], "first": x["first"], "url": u,
                    "title_url": x.get("wb") or u} for u, x in inv.items() if x.get("status") == "gone"], key=lambda r: r["gone"], reverse=True)
    repl = sorted([{"title": x["t"] or u.rsplit("/", 1)[-1], "ministry": x["m"], "date": x["repl"][-1]["date"], "times": len(x["repl"]),
                    "size": "%s → %s" % (x["repl"][-1]["old"].split("|")[0], x["repl"][-1]["new"].split("|")[0]), "title_url": u}
                   for u, x in inv.items() if x.get("repl")], key=lambda r: r["date"], reverse=True)
    bym = defaultdict(Counter)
    for u, x in inv.items():
        bym[x["m"]]["all"] += 1
        bym[x["m"]][x.get("status", "live")] += 1
        bym[x["m"]]["repl"] += bool(x.get("repl"))
    mins = sorted([{"ministry": m, "all": c["all"], "gone": c["gone"], "rate": c["gone"] / c["all"], "repl": c["repl"], "unlinked": c["unlinked"]}
                   for m, c in bym.items()], key=lambda r: -r["rate"])
    note = "記録を始めたばかりのため、まだ見つかっていません。" if first_run else "まだ見つかっていません。"
    meth = ("各府省の報道発表・審議会などのページを、同じサイトの中で%dページずつたどり、PDF・Excel・Word・CSVなどへのリンクを記録しています。"
            "前回まであったリンクが消えた資料は、URLにアクセスして見つからない（404など）ときに『消えた』とします。"
            "同じURLのまま、ファイルの大きさが変わったものを『差し替え』とします。消えた資料には、インターネットアーカイブに保存された版があればリンクします。" % PAGES_PER_SEED)
    meth_en = "Ministry press/council pages are crawled regularly; document links that vanish and return 404 are 'gone'; same URL with changed size is 'replaced'. Archived copies are linked."
    R = [{"id": "gone", "tab": "消えた資料", "tab_en": "Gone", "title": "省庁のサイトから消えた資料", "title_en": "Documents removed from ministry websites",
          "desc": "新しく消えた順。題名を押すと、保存されていればインターネットアーカイブの版が開きます。",
          "rows": gone or [{"title": note, "ministry": "", "gone": "", "first": ""}], "method": meth, "method_en": meth_en, "share_label": "title", "share_value": "gone",
          "columns": [{"key": "title", "label": "資料", "label_en": "Document", "type": "link"}, {"key": "ministry", "label": "府省", "label_en": "Ministry"},
                      {"key": "gone", "label": "消えたのを見つけた日", "label_en": "Found gone"}, {"key": "first", "label": "記録を始めた日", "label_en": "First seen"}]},
         {"id": "replaced", "tab": "差し替え", "tab_en": "Replaced", "title": "同じURLのまま中身が差し替えられた資料", "title_en": "Silently replaced documents",
          "rows": repl or [{"title": note, "ministry": "", "date": "", "times": None, "size": ""}], "method": meth, "method_en": meth_en, "share_label": "title", "share_value": "date",
          "columns": [{"key": "title", "label": "資料", "label_en": "Document", "type": "link"}, {"key": "ministry", "label": "府省", "label_en": "Ministry"},
                      {"key": "date", "label": "見つけた日", "label_en": "Detected"}, {"key": "times", "label": "回数", "label_en": "Times", "type": "num"},
                      {"key": "size", "label": "大きさ（バイト）", "label_en": "Size (bytes)"}]},
         {"id": "ministry", "tab": "府省別", "tab_en": "By ministry", "title": "府省別 記録した資料と消えた資料", "title_en": "By ministry",
          "rows": mins, "method": meth, "method_en": meth_en, "share_label": "ministry", "share_value": "gone",
          "columns": [{"key": "ministry", "label": "府省", "label_en": "Ministry"}, {"key": "rate", "label": "消えた割合", "label_en": "Gone rate", "type": "num", "fmt": "pct", "bar": True},
                      {"key": "gone", "label": "消えた", "label_en": "Gone", "type": "num"}, {"key": "repl", "label": "差し替え", "label_en": "Replaced", "type": "num"},
                      {"key": "unlinked", "label": "リンクだけ消えた", "label_en": "Unlinked", "type": "num"}, {"key": "all", "label": "記録した資料", "label_en": "Tracked", "type": "num"}]}]
    firsts = [x["first"] for x in inv.values()]
    meta = {"data_period": "%s〜%s" % (min(firsts), today),
            "stats": [{"label": "記録している資料", "label_en": "Documents tracked", "value": len(inv), "unit": "件"},
                      {"label": "消えた資料", "label_en": "Gone", "value": len(gone), "unit": "件"},
                      {"label": "差し替えられた資料", "label_en": "Replaced", "value": len(repl), "unit": "件"}],
            "sources": [{"name": "各府省のウェブサイト", "org": "各府省", "url": "https://www.e-gov.go.jp/", "license": "政府標準利用規約（第2.0版）"},
                        {"name": "Wayback Machine", "org": "Internet Archive", "url": "https://web.archive.org/", "license": "保存版へのリンク"}]}
    search = [{"n": r["title"], "s": r["ministry"], "k": [["消えた日", r["gone"]]], "u": r["title_url"]} for r in gone] + \
             [{"n": r["title"], "s": r["ministry"], "k": [["差し替え", r["date"]]], "u": r["title_url"]} for r in repl]
    oc.write(meta, R, search=search)


if __name__ == "__main__":
    oc.main(run)
