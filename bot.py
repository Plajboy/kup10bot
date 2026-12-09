import os, re, html, json, time, random, subprocess, requests
from io import BytesIO
from PIL import Image, ImageDraw, ImageFont
from google import genai
from instagrapi import Client
from instagrapi.types import StoryLink

HISTORY_FILE = "history.json"

def load_history():
    if os.path.exists(HISTORY_FILE):
        with open(HISTORY_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    return []

def save_history(history):
    with open(HISTORY_FILE, "w", encoding="utf-8") as f:
        json.dump(history[-500:], f, ensure_ascii=False, indent=2)

def scrape_products():
    products = []
    seen = set()
    queries = [
        "site:trendyol.com indirim fırsat -p-",
        "site:trendyol.com çok satanlar -p-",
        "site:trendyol.com kampanya elektronik moda -p-"
    ]
    q = random.choice(queries)

    # Arama motoru üzerinden gerçek Trendyol ürün sayfalarını bul (ABD sunucularından engellenmez)
    search_url = f"https://duckduckgo.com{requests.utils.quote(q)}"
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    }
    resp = requests.get(search_url, headers=headers, timeout=30)
    raw_links = re.findall(r'uddg=([^&"\']+)', resp.text)

    candidate_urls = []
    for encoded in raw_links:
        decoded = requests.utils.unquote(encoded).split("?")[0]
        if "https://trendyol.com" in decoded and "-p-" in decoded and decoded not in seen:
            seen.add(decoded)
            candidate_urls.append(decoded)

    print(f"Bulunan aday ürün linki: {len(candidate_urls)}")

    # Her bir ürün sayfasının açık meta bilgilerini (og:image, og:title, fiyat) Jina üzerinden oku
    for url in candidate_urls[:12]:
        try:
            r = requests.get(f"https://jina.ai{url}", headers={"X-Return-Format": "html"}, timeout=30)
            page_html = html.unescape(r.text)

            img_m = re.search(r'property=["\']og:image["\'][^>]*content=["\']([^"\']+)["\']', page_html) or \
                    re.search(r'content=["\'](https://cdn\.dsmcdn\.com/[^"\']+)["\'][^>]*property=["\']og:image["\']', page_html)
            title_m = re.search(r'property=["\']og:title["\'][^>]*content=["\']([^"\']+)["\']', page_html)
            prices = re.findall(r'(\d[\d\.,]*\s*TL)', page_html)

            if img_m and title_m:
                title = title_m.group(1).replace("- Trendyol", "").replace("| Trendyol", "").strip()
                img_url = img_m.group(1)
                products.append({
                    "title": title,
                    "link": url,
                    "img_url": img_url,
                    "price": prices[0] if prices else "İndirimli Fiyat",
                    "old_price": prices[1] if len(prices) > 1 and prices[1] != prices[0] else ""
                })
                if len(products) >= 5:
                    break
        except Exception as e:
            print(f"Ürün detayı atlandı: {e}")

    print(f"Hazırlanan ürün sayısı: {len(products)}")
    return products

def select_best_product(products, history):
    available = [p for p in products if p["link"] not in history]
    if not available:
        available = products
    if not available:
        return None
    client = genai.Client(api_key=os.environ["GEMINI_API_KEY"])
    prompt = f'Aşağıdaki listeden en cazip 1 ürünü seç ve SADECE JSON dön: {{"index": 0, "badge": "GÜNÜN FIRSATI", "caption": "2 cümle açıklama ve 5 hashtag"}} Ürünler: {json.dumps(available, ensure_ascii=False)}'
    try:
        res = client.models.generate_content(model="gemini-2.5-flash", contents=prompt)
        data = json.loads(res.text.strip().replace("```json", "").replace("```", "").strip())
        chosen = available[int(data["index"])]
        chosen["badge"] = data.get("badge", "GÜNÜN FIRSATI")
        chosen["caption"] = data.get("caption", f"{chosen['title']} indirimde! #indirim #fırsat")
        return chosen
    except Exception:
        chosen = random.choice(available)
        chosen["badge"] = "GÜNÜN FIRSATI"
        chosen["caption"] = f"🔥 {chosen['title']} harika fiyatıyla!\n\n#indirim #fırsat #kup10indirim"
        return chosen

def create_media(product):
    W, H = 1080, 1920
    bg = Image.new("RGB", (W, H), (18, 18, 24))
    draw = ImageDraw.Draw(bg)
    draw.rectangle([0, 0, W, 160], fill=(255, 87, 34))
    draw.rectangle([60, 220, W - 60, 1680], fill=(255, 255, 255), outline=(255, 87, 34), width=8)
    resp = requests.get(product["img_url"], timeout=30)
    prod_img = Image.open(BytesIO(resp.content)).convert("RGB")
    prod_img.thumbnail((860, 960), Image.Resampling.LANCZOS)
    bg.paste(prod_img, ((W - prod_img.width) // 2, 280))
    try:
        fh = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", 52)
        ft = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", 38)
        fp = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", 72)
        fo = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", 44)
    except Exception:
        fh = ft = fp = fo = ImageFont.load_default()
    draw.text((W // 2, 80), f"KUP10 İNDİRİM | {product['badge']}", fill=(255, 255, 255), font=fh, anchor="mm")
    draw.text((W // 2, 1330), product["title"][:42] + ("..." if len(product["title"]) > 42 else ""), fill=(20, 20, 20), font=ft, anchor="mm")
    if product["old_price"]:
        draw.text((W // 2, 1430), f"Eski Fiyat: {product['old_price']}", fill=(130, 130, 130), font=fo, anchor="mm")
    draw.rectangle([180, 1490, W - 180, 1620], fill=(255, 87, 34))
    draw.text((W // 2, 1555), product["price"], fill=(255, 255, 255), font=fp, anchor="mm")
    draw.text((W // 2, 1790), "ÜRÜNE GİTMEK İÇİN LİNKE TIKLA", fill=(255, 255, 255), font=ft, anchor="mm")
    bg.save("story.jpg", quality=95)
    subprocess.run(["ffmpeg", "-y", "-loop", "1", "-i", "story.jpg", "-c:v", "libx264", "-t", "7", "-pix_fmt", "yuv420p", "reel.mp4"], check=True)
    return "story.jpg", "reel.mp4"

def main():
    history = load_history()
    products = scrape_products()
    if not products:
        print("Ürün çekilemedi.")
        return
    chosen = select_best_product(products, history)
    if not chosen: return
    print("Seçilen ürün:", chosen["title"], chosen["price"])
    story_path, reel_path = create_media(chosen)
    cl = Client()
    cl.delay_range = [2, 5]
    cl.login(os.environ["IG_USERNAME"], os.environ["IG_PASSWORD"])
    print("Instagram girişi başarılı!")
    cl.photo_upload_to_story(story_path, links=[StoryLink(webUri=chosen["link"], x=0.5, y=0.88, width=0.6, height=0.08)])
    print("Hikaye paylaşıldı!")
    time.sleep(5)
    cl.clip_upload(reel_path, caption=f"{chosen['caption']}\n\n🔗 Ürün Linki:\n{chosen['link']}")
    print("Reels paylaşıldı!")
    history.append(chosen["link"])
    save_history(history)

if __name__ == "__main__":
    main()
