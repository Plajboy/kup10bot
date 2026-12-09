import os, re, html, json, time, random, subprocess, requests
from io import BytesIO
from PIL import Image, ImageDraw, ImageFont
from google import genai
from instagrapi import Client
from instagrapi.types import StoryLink

HISTORY_FILE = "history.json"
TARGET_URL = "https://jina.ai"

def load_history():
    if os.path.exists(HISTORY_FILE):
        with open(HISTORY_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    return []

def save_history(history):
    with open(HISTORY_FILE, "w", encoding="utf-8") as f:
        json.dump(history[-500:], f, ensure_ascii=False, indent=2)

def scrape_products():
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
        "X-Return-Format": "html"
    }
    resp = requests.get(TARGET_URL, headers=headers, timeout=60)
    raw_html = html.unescape(resp.text)
    print(f"Çekilen HTML uzunluğu: {len(raw_html)} karakter")

    products = []
    seen = set()

    # HTML içindeki göreceli (/urun-p-123) veya tam ürün linklerini yakala
    for match in re.finditer(r'href=["\']((?:https?://www\.trendyol\.com)?/[^"\'\s\?]+-p-\d+)[^"\']*["\']', raw_html):
        path = match.group(1)
        clean_link = path if path.startswith("http") else f"https://trendyol.com{path}"
        if clean_link in seen:
            continue

        # Linkin etrafındaki ürün kartı HTML bloğunu incele
        start = max(0, match.start() - 400)
        end = min(len(raw_html), match.end() + 2500)
        block = raw_html[start:end]

        # Ürün görselini bul (https://dsmcdn.com)
        imgs = re.findall(r'https://cdn\.dsmcdn\.com/[^\s"\'<>]+\.(?:jpg|jpeg|png|webp)', block)
        valid_imgs = [i for i in imgs if "icon" not in i and "logo" not in i and "badge" not in i]
        if not valid_imgs:
            continue

        # HTML etiketlerini temizleyip içindeki metin ve fiyatları çıkar
        clean_text = re.sub(r'<[^>]+>', ' ', block)
        clean_text = re.sub(r'\s+', ' ', clean_text)
        prices = re.findall(r'(\d[\d\.,]*\s*TL)', clean_text)
        if not prices:
            continue

        slug = clean_link.split("/")[-1].split("-p-")[0].replace("-", " ").title()
        seen.add(clean_link)
        products.append({
            "title": slug if len(slug) > 4 else "Trendyol Fırsat Ürünü",
            "link": clean_link,
            "img_url": valid_imgs[0],
            "price": prices[-1],
            "old_price": prices[0] if len(prices) > 1 and prices[0] != prices[-1] else ""
        })
        if len(products) >= 20:
            break

    print(f"Bulunan ürün sayısı: {len(products)}")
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
