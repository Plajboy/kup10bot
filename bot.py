import os
import re
import shutil
import subprocess

import requests
from google import genai
from google.genai import types


def extract_title(html_text: str) -> str:
    m = re.search(r"<title[^>]*>(.*?)</title>", html_text or "", flags=re.I | re.S)
    if not m:
        return "(başlık yok)"
    return re.sub(r"\s+", " ", m.group(1)).strip()[:90]


def main():
    api_key = os.environ.get("GEMINI_API_KEY", "").strip()
    client = genai.Client(api_key=api_key)

    print("--- 1. GEMINI URL_CONTEXT (SAYFA OKUMA) ÜCRETSİZ KOTA TESTİ ---")
    url_tool = types.Tool(url_context=types.UrlContext()) if hasattr(types, "UrlContext") else {"url_context": {}}
    for label, test_url in [
        ("Basit sayfa (example.com)", "https://example.com"),
        ("Amazon TR", "https://www.amazon.com.tr/gp/bestsellers"),
    ]:
        try:
            r = client.models.generate_content(
                model="gemini-3.5-flash-lite",
                contents=f"Bu sayfayı oku ve sadece sayfa başlığını yaz: {test_url}",
                config=types.GenerateContentConfig(tools=[url_tool], temperature=0.0),
            )
            cands = getattr(r, "candidates", None) or []
            ucm = getattr(cands[0], "url_context_metadata", None) if cands else None
            meta = getattr(ucm, "url_metadata", None) or []
            statuses = [str(getattr(x, "url_retrieval_status", "?")) for x in meta]
            print(f"  {label:<26}: OK | durum={statuses} | cevap={(r.text or '').strip()[:70]}")
        except Exception as exc:
            print(f"  {label:<26}: HATA -> {type(exc).__name__}: {str(exc).replace(chr(10), ' ')[:200]}")

    print("\n--- 2. GERÇEK CHROME TARAYICI İLE MAĞAZA TESTİ ---")
    chrome = (
        shutil.which("google-chrome")
        or shutil.which("google-chrome-stable")
        or shutil.which("chromium")
        or shutil.which("chromium-browser")
    )
    print(f"  Hazır Chrome bulundu mu: {chrome or 'HAYIR'}")
    if chrome:
        store_urls = {
            "Trendyol": "https://www.trendyol.com/sr?q=powerbank",
            "Hepsiburada": "https://www.hepsiburada.com/ara?q=powerbank",
            "Amazon TR": "https://www.amazon.com.tr/s?k=powerbank",
            "n11": "https://www.n11.com/arama?q=powerbank",
            "Pazarama": "https://www.pazarama.com/arama?q=powerbank",
        }
        ua = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
        for name, url in store_urls.items():
            try:
                proc = subprocess.run(
                    [
                        chrome,
                        "--headless=new",
                        "--no-sandbox",
                        "--disable-gpu",
                        "--disable-dev-shm-usage",
                        "--disable-blink-features=AutomationControlled",
                        f"--user-agent={ua}",
                        "--virtual-time-budget=8000",
                        "--dump-dom",
                        url,
                    ],
                    capture_output=True,
                    text=True,
                    timeout=25,
                )
                out = proc.stdout or ""
                has_tl = ("TL" in out) or ("₺" in out)
                print(f"  {name:<12}: boyut={len(out):<7} | TL_var_mi={has_tl:<5} | başlık='{extract_title(out)}'")
            except Exception as exc:
                print(f"  {name:<12}: HATA -> {type(exc).__name__}")

    print("\n--- 3. TÜRKİYE FIRSAT / FİYAT KAYNAKLARI ERİŞİM TESTİ ---")
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/126.0.0.0 Safari/537.36",
        "Accept-Language": "tr-TR,tr;q=0.9",
    }
    feeds = {
        "Akakçe Fırsat": "https://www.akakce.com/indirimli-urunler.html",
        "Cimri": "https://www.cimri.com/gunun-firsatlari",
        "DH Sıcak Fırsatlar": "https://forum.donanimhaber.com/sicak-firsatlar--f193",
        "Epey": "https://www.epey.com/",
        "Google News RSS": "https://news.google.com/rss/search?q=indirim+trendyol+hepsiburada&hl=tr&gl=TR&ceid=TR:tr",
    }
    for name, url in feeds.items():
        try:
            resp = requests.get(url, headers=headers, timeout=12)
            print(f"  {name:<20}: HTTP {resp.status_code} | boyut={len(resp.content):<7} | başlık='{extract_title(resp.text)}'")
        except Exception as exc:
            print(f"  {name:<20}: HATA -> {type(exc).__name__}")


if __name__ == "__main__":
    main()
