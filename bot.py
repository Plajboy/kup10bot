import os, re, json, time, random, subprocess, requests
from io import BytesIO
from PIL import Image, ImageDraw, ImageFont
from google import genai
from instagrapi import Client
from instagrapi.types import StoryLink

HISTORY_FILE = "history.json"
API_URL = "https://trendyol.com"
PROXY_API_URL = f"https://jina.ai{API_URL}"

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
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
        "Accept": "application/json, text/plain, */*"
    }

    # Yöntem 1: Trendyol Public Search API (Doğrudan veya Proxy üzerinden)
    for url in [API_URL, PROXY_API_URL]:
        try:
            resp = requests.get(url, headers=headers, timeout=45)
            text = resp.text
            # Jina proxy başlık eklediyse JSON başlangıcını bul
            json_start = text.find("{")
            if json_start == -1:
                continue
            data = json.loads(text[json_start:])
            items = data.get("result", {}).get("products", [])
            for item in items[:25]:
                name = item.get("name", "")
                brand = item.get("brand", {}).get("name", "")
                url_path = item.get("url", "")
                images = item.get("images", [])
                price_info = item.get("price", {})
                selling_price = price_info.get("sellingPrice") or price_info.get("discountedPrice")
                original_price = price_info.get("originalPrice")

                if not (name and url_path and images and selling_price):
                    continue

                full_link = f"https://trendyol.com{url_path.split('?')[0]}"
                img_url = f"https://dsmcdn.com{images[0]}" if images[0].startswith("/") else images[0]

                products.append({
                    "title": f"{brand} {name}".strip(),
                    "link": full_link,
                    "img_url": img_url,
                    "price": f"{selling_price} TL",
                    "old_price": f"{original_price} TL" if original_price and original_price > selling_price else ""
                })
            if products:
                print(f"API üzerinden {len(products)} ürün çekildi!")
                return products
        except Exception as e:
            print(f"Kaynak denemesi atlandı: {e}")

    # Yöntem 2: Yedek HTML içi JSON tarayıcı
    try:
        resp = requests.get("https://jina.ai", headers={"X-Return-Format": "html"}, timeout=60)
        raw = resp.text
        matches = re.findall(r'"name":"([^"]{5,80})".*?"url":"(/[^"]+-p-\d+[^"]*)".*?"images":\["([^"]+)"\].*?"sellingPrice":([\d\.]+)', raw)
        for name, url_path, img_path, price in matches[:20]:
            products.append({
                "title": name,
                "link": f"https://trendyol.com{url_path.split('?')[0]}",
                "img_url": f"https://dsmcdn.com{img_path}" if img_path.startswith("/") else img_path,
                "price": f"{price} TL",
                "old_price": ""
            })
    except Exception as e:
        print(f"Yedek tarama hatası: {e}")

    print(f"Bulunan toplam ürün sayısı: {len(products)}")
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
