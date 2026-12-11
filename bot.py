import html
import re
from urllib.parse import urljoin

import requests

UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
)
HEADERS = {"User-Agent": UA, "Accept-Language": "tr-TR,tr;q=0.9"}


def main():
    url = "https://www.akakce.com/fiyati-dusen-urunler/"
    r = requests.get(url, headers=HEADERS, timeout=15)
    print(f"1) Akakçe Fiyatı Düşenler: HTTP {r.status_code} | boyut={len(r.content)}")

    # Ürün detay linklerini bul (.html ile biten fiyati-xxxx.html tarzı linkler)
    raw_links = re.findall(r'href=["\']([^"\']+fiyati,\d+\.html)["\']', r.text, flags=re.I)
    prod_links = []
    for l in raw_links:
        full = urljoin("https://www.akakce.com", l)
        if full not in prod_links:
            prod_links.append(full)

    print(f"2) Bulunan ürün sayfası sayısı: {len(prod_links)}")
    for p in prod_links[:5]:
        print(f"   - {p}")

    if not prod_links:
        sample = sorted(set(re.findall(r'href=["\'](/[^"\']+\.html)["\']', r.text)))[:10]
        print(f"   Alternatif .html linkleri: {sample}")
        return

    # İlk 2 ürünün detay sayfasına girip mağaza linklerini ve fiyat/görsel yapısını incele
    for idx, prod_url in enumerate(prod_links[:2], 1):
        print(f"\n--- ÜRÜN DETAYI {idx}: {prod_url} ---")
        pr = requests.get(prod_url, headers=HEADERS, timeout=15)
        m_title = re.search(r"<h1[^>]*>(.*?)</h1>", pr.text, flags=re.I | re.S)
        title = re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", "", m_title.group(1)))).strip() if m_title else "(yok)"
        m_og = re.search(r'<meta[^>]+property=["\']og:image["\'][^>]+content=["\']([^"\']+)["\']', pr.text, flags=re.I)
        og_img = m_og.group(1) if m_og else "(yok)"
        print(f"  Başlık : {title[:80]}")
        print(f"  Görsel : {og_img}")

        # Mağaza isimleri geçiyor mu?
        found_stores = [s for s in ("Trendyol", "Hepsiburada", "Amazon", "n11", "Pazarama") if s.lower() in pr.text.lower()]
        print(f"  Sayfada geçen mağazalar: {found_stores}")

        # Akakçe dışa yönlendirme (/c/ veya direct) linklerini kontrol et
        out_links = re.findall(r'href=["\']([^"\']*(?:/c/\?|trendyol\.com|hepsiburada\.com|amazon\.com\.tr|n11\.com|pazarama\.com)[^"\']*)["\']', pr.text, flags=re.I)
        unique_out = []
        for ol in out_links:
            ol = html.unescape(ol)
            if ol not in unique_out:
                unique_out.append(ol)
        print(f"  Bulunan mağaza/çıkış linki sayısı: {len(unique_out)}")

        for ol in unique_out[:4]:
            full_ol = urljoin("https://www.akakce.com", ol)
            try:
                rr = requests.get(full_ol, headers={**HEADERS, "Referer": prod_url}, allow_redirects=False, timeout=10)
                loc = rr.headers.get("Location", "")
                print(f"    Link: {full_ol[:65]} -> HTTP {rr.status_code} | Hedef: {loc[:110]}")
            except Exception as exc:
                print(f"    Link hatası: {type(exc).__name__}")


if __name__ == "__main__":
    main()
