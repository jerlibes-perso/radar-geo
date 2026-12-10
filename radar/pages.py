"""Pages indexables de chaque site, relevées chaque jour.

Une page est indexable quand elle répond en 200, sans balise ni en-tête noindex,
avec une balise canonical absente ou pointant sur elle-même.
Sources des adresses : sitemap déclaré (robots.txt, sitemap_index.xml, sitemap.xml,
wp-sitemap.xml), sinon pages et articles publiés de l'API WordPress.
Option : si le secret GSC_KEY (compte de service Google) est présent, le nombre de
pages réellement indexées par Google est relevé avec l'API d'inspection d'URL.
Sortie : data/pages.json, {date: {u: {...}}}.
"""
import json, os, re, sys, urllib.request, urllib.parse, concurrent.futures as cf
from .common import GROUPES, REF, DATA, maintenant

UA = {"User-Agent": "RadarGEOInflua/1.0 (+https://radar.influa.com/)"}
FICHIER = os.path.join(DATA, "pages.json")


def get(url, limit=600000, essais=3):
    """Lecture d'une adresse, avec nouvel essai sur erreur réseau, 429 ou 5xx."""
    import time
    res = (None, url, {}, "")
    for i in range(essais):
        try:
            req = urllib.request.Request(url, headers=UA)
            with urllib.request.urlopen(req, timeout=30) as r:
                return r.status, r.geturl(), dict(r.headers), r.read(limit).decode("utf-8", "replace")
        except urllib.error.HTTPError as ex:
            res = (ex.code, url, {}, "")
            if ex.code != 429 and ex.code < 500:
                return res
        except Exception:
            res = (None, url, {}, "")
        time.sleep(5 * (i + 1))
    return res


def norm(u):
    p = urllib.parse.urlsplit(u.strip())
    path = p.path or "/"
    return f"{p.scheme}://{p.netloc.lower().removeprefix('www.')}{path.rstrip('/') or '/'}"


def noindex(html, headers):
    if "noindex" in (headers.get("X-Robots-Tag") or headers.get("x-robots-tag") or "").lower():
        return True
    for m in re.finditer(r"<meta[^>]+>", html, re.I):
        t = m.group(0)
        if re.search(r"name=[\"'](robots|googlebot)[\"']", t, re.I) and "noindex" in t.lower():
            return True
    return False


def canonical(html):
    for m in re.finditer(r"<link[^>]+>", html, re.I):
        t = m.group(0)
        if re.search(r"rel=[\"']canonical[\"']", t, re.I):
            h = re.search(r"href=[\"']([^\"']+)", t)
            return h.group(1) if h else None
    return None


def urls_sitemap(base):
    cands = []
    st, _, _, rob = get(base + "robots.txt", 50000)
    if st == 200:
        cands += re.findall(r"(?im)^\s*sitemap:\s*(\S+)", rob)
    cands += [base + "sitemap_index.xml", base + "sitemap.xml", base + "wp-sitemap.xml"]
    vus, urls = set(), []
    for c in cands:
        file = [c]
        while file:
            u = file.pop()
            if u in vus or len(vus) > 60:
                continue
            vus.add(u)
            st, fin, _, x = get(u, 3000000)
            if st != 200 or "<loc>" not in x:
                continue
            locs = [l.strip() for l in re.findall(r"<loc>\s*([^<]+?)\s*</loc>", x)]
            if "<sitemapindex" in x:
                file += locs
            else:
                urls += [l for l in locs if not re.search(r"\.(jpe?g|png|webp|gif|svg|pdf)$", l, re.I)]
        if urls:
            return "sitemap", sorted(set(urls))
    return None, []


def urls_wordpress(base):
    urls = []
    for typ in ("pages", "posts"):
        st, _, _, js = get(f"{base}wp-json/wp/v2/{typ}?per_page=100&_fields=link,status")
        try:
            urls += [x["link"] for x in json.loads(js) if isinstance(x, dict) and x.get("link")] if st == 200 else []
        except Exception:
            pass
    if urls:
        urls.append(base)
    return ("wordpress" if urls else None), sorted(set(urls))


def controle(u):
    st, fin, h, html = get(u)
    if st != 200:
        return False
    if noindex(html, h):
        return False
    c = canonical(html)
    if c and norm(urllib.parse.urljoin(fin, c)) != norm(fin):
        return False
    return True


def releve(domaine):
    base = f"https://{domaine}/"
    st, fin, h, home = get(base)
    r = {"joignable": st == 200, "site_ferme": False, "source": None, "adresses": 0, "indexables": 0, "indexees": None}
    if st != 200:
        return r
    r["site_ferme"] = noindex(home, h)
    src, urls = urls_sitemap(base)
    if not urls:
        src, urls = urls_wordpress(base)
    if not urls:
        src, urls = "accueil", [base]
    r["source"], r["adresses"] = src, len(urls)
    if r["site_ferme"] or not urls:
        return r
    with cf.ThreadPoolExecutor(8) as ex:
        ok = list(ex.map(controle, urls[:500]))
    r["indexables"] = sum(ok)
    r["_urls"] = [u for u, k in zip(urls, ok) if k]
    return r


def lire_cle(cle):
    """Clé JSON du compte de service, tolérante aux collages (BOM, guillemets, base64)."""
    import base64
    c = cle.strip().lstrip("\ufeff").strip()
    for essai in (c, c.strip('"').strip("'")):
        try:
            v = json.loads(essai)
            if isinstance(v, str):
                v = json.loads(v)
            if isinstance(v, dict) and v.get("type") == "service_account":
                return v
        except Exception:
            pass
    try:
        v = json.loads(base64.b64decode(c))
        if isinstance(v, dict):
            return v
    except Exception:
        pass
    try:
        v = json.loads("{" + c.rstrip(",") + "}")
        if isinstance(v, dict) and v.get("type") == "service_account":
            return v
    except Exception:
        pass
    if "\t" in c:
        v = {}
        for ligne in c.splitlines():
            if "\t" not in ligne:
                continue
            k, _, val = ligne.partition("\t")
            val = val.strip()
            try:
                v[k.strip().strip('"')] = json.loads(val)
            except Exception:
                v[k.strip().strip('"')] = val.strip('"')
        if v.get("type") == "service_account" and v.get("private_key"):
            v["private_key"] = v["private_key"].replace("\\n", "\n")
            return v
    import re as _re
    print("GSC_KEY début :", _re.sub(r"[^a-z_\":\s,]", "?", c[:14]), "fin :", _re.sub(r"[^a-z_\":\s,}.]", "?", c[-12:]), "lignes", c.count("\n") + 1)
    i, j = c.find("{"), c.rfind("}")
    if i >= 0 and j > i:
        try:
            return json.loads(c[i:j + 1])
        except Exception as ex:
            print("GSC_KEY illisible :", type(ex).__name__, "longueur", len(c), "premier caractère", hex(ord(c[0])) if c else "vide")
    else:
        print("GSC_KEY illisible : aucun objet JSON, longueur", len(c), "premier caractère", hex(ord(c[0])) if c else "vide")
    return None


def indexees_gsc(domaine, urls):
    """Pages indexées par Google, si le compte de service GSC_KEY est configuré."""
    cle = os.environ.get("GSC_KEY")
    if not cle or not urls:
        return None
    try:
        from google.oauth2 import service_account
        from google.auth.transport.requests import AuthorizedSession
    except Exception:
        return None
    info = lire_cle(cle)
    if not info:
        return None
    cred = service_account.Credentials.from_service_account_info(
        info, scopes=["https://www.googleapis.com/auth/webmasters.readonly"])
    s = AuthorizedSession(cred)
    n = 0
    for u in urls[:300]:
        try:
            r = s.post("https://searchconsole.googleapis.com/v1/urlInspection/index:inspect",
                       json={"inspectionUrl": u, "siteUrl": f"sc-domain:{domaine}", "languageCode": "fr"}, timeout=30)
            if r.status_code != 200:
                if r.status_code in (403, 404):
                    return None
                continue
            v = r.json().get("inspectionResult", {}).get("indexStatusResult", {}).get("verdict")
            n += v == "PASS"
        except Exception:
            continue
    return n


def main():
    jour = maintenant().date().isoformat()
    tout = json.load(open(FICHIER, encoding="utf-8")) if os.path.exists(FICHIER) else {}
    gsc_manquant = bool(os.environ.get("GSC_KEY")) and jour in tout and all(r.get("indexees") is None for r in tout[jour].values())
    if jour in tout and "--force" not in sys.argv and not gsc_manquant:
        print("Pages déjà relevées aujourd'hui")
        return
    sites = [(g["u"], g["domaine"]) for g in GROUPES]
    if REF:
        sites.append((REF["u"], REF["domaine"]))
    veille = tout[max(tout)] if tout else {}
    res = {}
    for u, d in sites:
        r = releve(d)
        r["indexees"] = indexees_gsc(d, r.pop("_urls", []))
        p = veille.get(u) or {}
        # Plan du site illisible ce matin alors qu'il était lu la veille : relevé incomplet,
        # les chiffres de la veille sont repris pour ne pas afficher une chute fictive.
        if r["joignable"] and not r["site_ferme"] and r["source"] == "accueil" and p.get("source") in ("sitemap", "wordpress") and p.get("indexables", 0) > 1:
            r = dict(p, incomplet=True)
        res[u] = r
        print(d, r)
    tout[jour] = res
    json.dump(tout, open(FICHIER, "w", encoding="utf-8"), ensure_ascii=False, indent=1, sort_keys=True)


if __name__ == "__main__":
    main()
