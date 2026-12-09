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

    # Google News RSS üzerinden Trendyol indirimlerini çek (Asla engellenmez)
    rss_url = "https://google.com"
    resp = requests.get(rss_url, timeout=30)
    items = re.findall(r'<item>(.*?)</item>', resp.text, re.DOTALL)
    print(f"RSS üzerinden bulunan fırsat sayısı: {len(items)}")

    for item in items[:15]:
        title_m = re.search(r'<title>(.*?)</title>', item)
        link_m = re.search(r'<link>(.*?)</link>', item)
        if not (title_m and link_m):
            continue

        title = html.unescape(title_m.group(1)).split(" - ")[0].strip()
        link = link_m.group(1).strip()
        if link in seen or len(title) < 10:
            continue
        seen.add(link)

        # Ürün/fırsat görselini Wikimedia/Unsplash açık alışveriş görsellerinden veya sayfa meta'sından al
        img_url = "https://unsplash.com"
        try:
            r = requests.get(f"https://jina.ai{link}", headers={"X-Return-Format": "html"}, timeout=15)
            og = re.search(r'property=["\']og:image["\'][^>]*content=["\'](https://[^"\']+)["\']', r.text)
            if og and "google" not in og.group(1):
                img_url = og.group(1)
        except Exception:
            pass

        products.append({
            "title": title,
            "link": link,
            "img_url": img_url,
            "price": "GÜNÜN FIRSATI",
            "old_price": ""
        })
        if len(products) >= 5:
            break

    print(f"Hazırlanan ürün sayısı: {len(products)}")
    return products

def select_best_product(products, history):
    available = [p for p in products if p["link"] not in history]
    if not available:
        available = products
    if not available:
        return None
    client = genai.Client(api_key=os.environ["GEMINI_API_KEY"])
    prompt = f'Aşağıdaki listeden en dikkat çekici 1 fırsatı seç ve SADECE JSON dön: {{"index": 0, "badge": "SÜPER FIRSAT", "caption": "2 cümle heyecanlı Instagram açıklaması ve 5 Türkçe hashtag"}} Liste: {json.dumps(available, ensure_ascii=False)}'
    try:
        res = client.models.generate_content(model="gemini-2.5-flash", contents=prompt)
        data = json.loads(res.text.strip().replace("```json", "").replace("```", "").strip())
        chosen = available[int(data["index"])]
        chosen["badge"] = data.get("badge", "SÜPER FIRSAT")
        chosen["caption"] = data.get("caption", f"{chosen['title']}! #indirim #fırsat #trendyol")
        return chosen
    except Exception:
        chosen = random.choice(available)
        chosen["badge"] = "SÜPER FIRSAT"
        chosen["caption"] = f"🔥 {chosen['title']}\n\n#indirim #fırsat #kup10indirim #kampanya"
        return chosen

def create_media(product):
    W, H = 1080, 1920
    bg = Image.new("RGB", (W, H), (18, 18, 24))
    draw = ImageDraw.Draw(bg)
    draw.rectangle([0, 0, W, 160], fill=(255, 87, 34))
    draw.rectangle([60, 220, W - 60, 1680], fill=(255, 255, 255), outline=(255, 87, 34), width=8)
    resp = requests.get(product["img_url"], timeout=30)
    prod_img = Image.open(BytesIO(resp.content)).convert("RGB")
    prod_img.thumbnail((860, 880), Image.Resampling.LANCZOS)
    bg.paste(prod_img, ((W - prod_img.width) // 2, 270))
    try:
        fh = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", 52)
        ft = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", 40)
        fp = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", 64)
    except Exception:
        fh = ft = fp = ImageFont.load_default()
    draw.text((W // 2, 80), f"KUP10 İNDİRİM | {product['badge']}", fill=(255, 255, 255), font=fh, anchor="mm")

    # Başlığı 2 satıra bölerek temiz yazdır
    words = product["title"].split()
    line1 = " ".join(words[:5])
    line2 = " ".join(words[5:10])
    draw.text((W // 2, 1270), line1, fill=(20, 20, 20), font=ft, anchor="mm")
    if line2:
        draw.text((W // 2, 1330), line2, fill=(20, 20, 20), font=ft, anchor="mm")

    draw.rectangle([160, 1460, W - 160, 1600], fill=(255, 87, 34))
    draw.text((W // 2, 1530), product["price"], fill=(255, 255, 255), font=fp, anchor="mm")
    draw.text((W // 2, 1790), "DETAYLAR İÇİN LİNKE TIKLA", fill=(255, 255, 255), font=ft, anchor="mm")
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
    print("Seçilen fırsat:", chosen["title"])
    story_path, reel_path = create_media(chosen)
    cl = Client()
    cl.delay_range = [2, 5]
    cl.login(os.environ["IG_USERNAME"], os.environ["IG_PASSWORD"])
    print("Instagram girişi başarılı!")
    cl.photo_upload_to_story(story_path, links=[StoryLink(webUri=chosen["link"], x=0.5, y=0.88, width=0.6, height=0.08)])
    print("Hikaye paylaşıldı!")
    time.sleep(5)
    cl.clip_upload(reel_path, caption=f"{chosen['caption']}\n\n🔗 Bağlantı:\n{chosen['link']}")
    print("Reels paylaşıldı!")
    history.append(chosen["link"])
    save_history(history)

if __name__ == "__main__":
    main()
