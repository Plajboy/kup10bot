import importlib.metadata
import os
import time

import requests
from google import genai
from google.genai import types


def short_err(exc: Exception) -> str:
    msg = str(exc).replace("\n", " ")
    return f"{type(exc).__name__}: {msg[:260]}"


def main():
    try:
        sdk_ver = importlib.metadata.version("google-genai")
    except Exception:
        sdk_ver = "bilinmiyor"

    print(f"[SİSTEM] google-genai: {sdk_ver}")
    api_key = os.environ.get("GEMINI_API_KEY", "").strip()
    print(f"[SİSTEM] GEMINI_API_KEY: {'TANIMLI' if api_key else 'EKSİK'}")

    client = genai.Client(api_key=api_key)
    print(f"[SİSTEM] Interactions API desteği var mı: {hasattr(client, 'interactions')}")

    print("\n--- 1. ANAHTARDA AÇIK GEMINI FLASH MODELLERİ ---")
    flash_models = []
    skip_words = ("embedding", "tts", "image", "audio", "live", "robotics", "computer", "veo", "imagen", "gemma")
    try:
        for m in client.models.list():
            name = getattr(m, "name", "") or ""
            short = name.replace("models/", "")
            low = short.lower()
            if "gemini" in low and "flash" in low and not any(w in low for w in skip_words):
                flash_models.append(short)
        print(f"Bulunan uygun Flash modelleri ({len(flash_models)}): {flash_models[:12]}")
    except Exception as exc:
        print(f"Model listesi alınamadı: {short_err(exc)}")
        flash_models = ["gemini-3.5-flash-lite", "gemini-2.5-flash-lite", "gemini-2.0-flash"]

    print("\n--- 2. MODEL KOTA VE GOOGLE SEARCH TESTİ ---")
    search_tool = types.Tool(google_search=types.GoogleSearch()) if hasattr(types, "GoogleSearch") else {"google_search": {}}
    for model_name in flash_models[:6]:
        print(f"\nModel deneniyor: {model_name}")
        try:
            r1 = client.models.generate_content(model=model_name, contents="Sadece OK yaz.")
            print(f"  Normal metin cevabı : OK ({(r1.text or '').strip()[:30]})")
        except Exception as exc:
            print(f"  Normal metin cevabı : HATA -> {short_err(exc)}")
            time.sleep(2)
            continue

        time.sleep(2)
        try:
            r2 = client.models.generate_content(
                model=model_name,
                contents="site:trendyol.com powerbank indirim tek bir ürün linki bul",
                config=types.GenerateContentConfig(tools=[search_tool], temperature=0.1),
            )
            cands = getattr(r2, "candidates", None) or []
            gm = getattr(cands[0], "grounding_metadata", None) if cands else None
            chunks = getattr(gm, "grounding_chunks", None) or []
            print(f"  Google Search testi : OK (atıf sayısı: {len(chunks)})")
            break
        except Exception as exc:
            print(f"  Google Search testi : HATA -> {short_err(exc)}")
            time.sleep(2)

    print("\n--- 3. MAĞAZA DOĞRUDAN ERİŞİM DURUMU (GITHUB SUNUCUSUNDAN) ---")
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/126.0.0.0 Safari/537.36",
        "Accept-Language": "tr-TR,tr;q=0.9,en;q=0.8",
    }
    endpoints = {
        "Trendyol Public API": "https://apigw.trendyol.com/discovery-web-searchgw-service/v2/api/infinite-scroll/sr?q=powerbank&pi=1",
        "Trendyol Web": "https://www.trendyol.com/sr?q=powerbank",
        "Hepsiburada Web": "https://www.hepsiburada.com/ara?q=powerbank",
        "Amazon TR Web": "https://www.amazon.com.tr/s?k=powerbank",
        "n11 Web": "https://www.n11.com/arama?q=powerbank",
        "Pazarama Web": "https://www.pazarama.com/arama?q=powerbank",
    }
    for label, url in endpoints.items():
        try:
            resp = requests.get(url, headers=headers, timeout=12)
            ctype = resp.headers.get("content-type", "").split(";")[0]
            print(f"  {label:<20}: HTTP {resp.status_code} | {ctype} | boyut={len(resp.content)}")
        except Exception as exc:
            print(f"  {label:<20}: HATA -> {type(exc).__name__}")


if __name__ == "__main__":
    main()
