import os, json, time, random, subprocess, requests
from io import BytesIO
from PIL import Image, ImageDraw, ImageFont
from playwright.sync_api import sync_playwright
from google import genai
from instagrapi import Client
from instagrapi.types import StoryLink

HISTORY_FILE = "history.json"
TRENDYOL_URL = "https://trendyol.com"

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
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True, args=["--disable-blink-features=AutomationControlled"])
        context = browser.new_context(
            user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
            viewport={"width": 1920, "height": 1080}, locale="tr-TR", timezone_id="Europe/Istanbul"
        )
        page = context.new_page()
        page.add_init_script("Object.defineProperty(navigator, 'webdriver', {get: () => undefined})")
        page.goto(TRENDYOL_URL, wait_until="domcontentloaded", timeout=60000)
        page.wait_for_timeout(7000)
        page.mouse.wheel(0, 1500)
        page.wait_for_timeout(3000)

        print("Sayfa başlığı:", page.title())

        # Sayfadaki ürün kartlarını ve -p- içeren ürün linklerini topla
        links = page.query_selector_all("a[href*='-p-']")
        seen_urls = set()

        for a in links:
            try:
                href = a.get_attribute("href")
                if not href: continue
                clean_link = f"https://trendyol.com{href.split('?')[0]}" if href.startswith("/") else href.split('?')[0]
                if clean_link in seen_urls: continue

                img = a.query_selector("img")
                img_url = img.get_attribute("src") if img else None
                if not img_url or "http" not in img_url: continue

                raw_text = a.inner_text().strip()
                lines = [line.strip() for line in raw_text.split("\n") if line.strip()]
                if len(lines) < 2: continue

                prices = [l for l in lines if "TL" in l]
                non_prices = [l for l in lines if "TL" not in l and len(l) > 3]

                if not prices or not non_prices: continue

                seen_urls.add(clean_link)
                products.append({
                    "title": " ".join(non_prices[:2]),
                    "link": clean_link,
                    "img_url": img_url,
                    "price": prices[-1],
                    "old_price": prices[0] if len(prices) > 1 and prices[0] != prices[-1] else ""
                })
                if len(products) >= 20:
                    break
            except Exception:
                continue
        browser.close()
    print(f"Çekilen ürün sayısı: {len(products)}")
    return products

def select_best_product(products, history):
    available = [p for p in products if p["link"] not in history]
    if not available: return None
    client = genai.Client(api_key=os.environ["GEMINI_API_KEY"])
    prompt = f'Aşağıdaki listeden en cazip 1 ürünü seç ve SADECE JSON dön: {{"index": 0, "badge": "GÜNÜN FIRSATI", "caption": "2 cümle açıklama ve 5 hashtag"}} Ürünler: {json.dumps(available[:15], ensure_ascii=False)}'
    try:
        res = client.models.generate_content(model="gemini-2.5-flash", contents=prompt)
        data = json.loads(res.text.strip().replace("```json", "").replace("```", "").strip())
        chosen = available[int(data["index"])]
        chosen["badge"] = data.get("badge", "GÜNÜN FIRSATI")
        chosen["caption"] = data.get("caption", f"{chosen['title']} indirimde! #indirim #fırsat")
        return chosen
    except Exception:
        chosen = random.choice(available[:10])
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
