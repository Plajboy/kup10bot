import html
import re
import shutil
import subprocess
from urllib.parse import urljoin

import requests

UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
)
HEADERS = {"User-Agent": UA, "Accept-Language": "tr-TR,tr;q=0.9"}


def clean_ws(s: str) -> str:
    return re.sub(r"\s+", " ", s or "").strip()


def trace_redirect(url: str, referer: str):
    cur = url
    chain = [cur]
    for _ in range(4):
        try:
            r = requests.get(cur, headers={**HEADERS, "Referer": referer}, allow_redirects=False, timeout=10)
            loc = r.headers.get("Location")
            if loc and 300 <= r.status_code < 400:
                cur = urljoin(cur, loc)
                chain.append(cur)
                if any(d in cur.lower() for d in ("trendyol.com", "hepsiburada.com", "amazon.com.tr", "n11.com", "pazarama.com")):
                    break
            else:
                chain.append(f"[HTTP {r.status_code}]")
                break
        except Exception as exc:
            chain.append(f"[HATA: {type(exc).__name__}]")
            break
    return " -> ".join(chain)


def main():
    list_url = "https://www.akakce.com/fiyati-dusen-urunler/"
    r = requests.get(list_url, headers=HEADERS, timeout=15)
    r.encoding = "utf-8"

    print("--- 1. LİSTE SAYFASINDAKİ İLK ÜRÜN KARTI (FİYAT/İNDİRİM YAPISI) ---")
    m_li = re.search(r"<li[^>]*>(?:(?!</li).)*?fiyati,\d+\.html(?:(?!</li).)*?</li>", r.text, flags=re.I | re.S)
    if m_li:
        print(clean_ws(m_li.group(0))[:1200])

    m_link = re.search(r'href=["\']([^"\']+fiyati,\d+\.html)["\']', r.text, flags=re.I)
    if not m_link:
        print("Ürün linki bulunamadı.")
        return

    prod_url = urljoin("https://www.akakce.com", m_link.group(1))
    print(f"\n--- 2. ÜRÜN SAYFASI SATICI LİSTESİ: {prod_url} ---")
    pr = requests.get(prod_url, headers=HEADERS, timeout=15)
    pr.encoding = "utf-8"
    page_html = pr.text

    # #PL (satıcı listesi) içindeki ilk 2 satıcı öğesini bul
    m_pl = re.search(r'<ul[^>]+id=["\']PL["\'][^>]*>(.*?)</ul>', page_html, flags=re.I | re.S)
    if m_pl:
        items = re.findall(r"<li[^>]*>.*?</li>", m_pl.group(1), flags=re.I | re.S)
        print(f"requests ile #PL satıcı sayısı: {len(items)}")
        for i, it in enumerate(items[:2], 1):
            print(f"  Satıcı {i}: {clean_ws(it)[:550]}")
    else:
        print("requests ile #PL bulunamadı; Satıcıya Git etrafına bakılıyor...")
        for m in list(re.finditer(r"Satıcıya Git", page_html, flags=re.I))[:2]:
            snippet = page_html[max(0, m.start() - 350) : min(len(page_html), m.end() + 150)]
            print(f"  Kesit: {clean_ws(snippet)}")

    # Tüm nofollow / dışa giden aday linkleri yakala
    out_hrefs = re.findall(r'<a[^>]+rel=["\'][^"\']*nofollow[^"\']*["\'][^>]+href=["\']([^"\']+)["\']', page_html, flags=re.I)
    out_hrefs += re.findall(r'<a[^>]+href=["\']([^"\']+)["\'][^>]+rel=["\'][^"\']*nofollow[^"\']*["\']', page_html, flags=re.I)
    out_hrefs = list(dict.fromkeys(html.unescape(h) for h in out_hrefs))
    print(f"\nrequests nofollow link sayısı: {len(out_hrefs)}")
    for h in out_hrefs[:4]:
        full = urljoin("https://www.akakce.com", h)
        print(f"  Yönlendirme: {trace_redirect(full, prod_url)}")

    # Eğer requests ile satıcı linki çıkmadıysa Chrome ile dene
    if not out_hrefs:
        chrome = shutil.which("google-chrome") or shutil.which("chromium")
        if chrome:
            print("\n--- 3. CHROME İLE SATICI LİSTESİ KONTROLÜ ---")
            proc = subprocess.run(
                [
                    chrome, "--headless=new", "--no-sandbox", "--disable-gpu",
                    "--disable-dev-shm-usage", f"--user-agent={UA}",
                    "--virtual-time-budget=8000", "--dump-dom", prod_url,
                ],
                capture_output=True, text=True, timeout=30,
            )
            dom = proc.stdout or ""
            m_pl2 = re.search(r'<ul[^>]+id=["\']PL["\'][^>]*>(.*?)</ul>', dom, flags=re.I | re.S)
            if m_pl2:
                items2 = re.findall(r"<li[^>]*>.*?</li>", m_pl2.group(1), flags=re.I | re.S)
                print(f"Chrome ile #PL satıcı sayısı: {len(items2)}")
                for i, it in enumerate(items2[:2], 1):
                    print(f"  Satıcı {i}: {clean_ws(it)[:550]}")


if __name__ == "__main__":
    main()
