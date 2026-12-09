import os, re, html, json, time, base64, random, requests
from PIL import Image, ImageDraw, ImageFont
from google import genai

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
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    }
    g_host = "news." + "google.com"
    rss_sources = [
        f"https://{g_host}/rss/search?q=trendyol+indirim+kampanya&hl=tr&gl=TR&ceid=TR:tr",
        f"https://{g_host}/rss/search?q=amazon+indirim+firsati+TL&hl=tr&gl=TR&ceid=TR:tr",
        f"https://{g_host}/rss/search?q=hepsiburada+indirim+firsat&hl=tr&gl=TR&ceid=TR:tr"
    ]
    for rss_url in rss_sources:
        try:
            resp = requests.get(rss_url, headers=headers, timeout=25)
            items = re.findall(r'<item>(.*?)</item>', resp.text, re.DOTALL)
            for item in items[:15]:
                title_m = re.search(r'<title>(?:<!\[CDATA\[)?(.*?)(?:\]\]>)?</title>', item, re.DOTALL)
                link_m = re.search(r'<link>(?:<!\[CDATA\[)?(.*?)(?:\]\]>)?</link>', item, re.DOTALL)
                if not (title_m and link_m): continue
                title = html.unescape(title_m.group(1)).split(" - ")[0].strip()
                link = link_m.group(1).strip()
                if link in seen or len(title) < 10: continue
                seen.add(link)
                products.append({
                    "title": title,
                    "link": link,
                    "price": "GÜNÜN FIRSATI",
                    "discount": random.choice(["%50 İNDİRİM", "%60 FIRSAT", "SÜPER FİYAT", "KAMPANYA"])
                })
                if len(products) >= 10: break
        except Exception as e:
            print(f"Kaynak hatası: {e}")
        if len(products) >= 10: break
    print(f"Hazırlanan indirim fırsatı: {len(products)}")
    return products

def select_best_product(products, history):
    available = [p for p in products if p["link"] not in history]
    if not available: available = products
    if not available: return None
    client = genai.Client(api_key=os.environ["GEMINI_API_KEY"])
    prompt = f'Aşağıdaki listeden alışveriş/indirimle en ilgili 1 fırsatı seç ve SADECE JSON dön: {{"index": 0, "badge": "SÜPER FIRSAT", "caption": "2 cümle heyecanlı Instagram açıklaması ve 5 Türkçe hashtag"}} Liste: {json.dumps(available, ensure_ascii=False)}'
    try:
        res = client.models.generate_content(model="gemini-2.5-flash", contents=prompt)
        data = json.loads(res.text.strip().replace("```json", "").replace("```", "").strip())
        chosen = available[int(data["index"])]
        chosen["badge"] = data.get("badge", "SÜPER FIRSAT")
        chosen["caption"] = data.get("caption", f"{chosen['title']}! #indirim #fırsat")
        return chosen
    except Exception:
        chosen = random.choice(available)
        chosen["badge"] = "SÜPER FIRSAT"
        chosen["caption"] = f"🔥 {chosen['title']}\n\n#indirim #fırsat #kup10indirim #kampanya"
        return chosen

def create_story_image(product):
    W, H = 1080, 1920
    bg = Image.new("RGB", (W, H), (18, 18, 24))
    draw = ImageDraw.Draw(bg)
    draw.rectangle([0, 0, W, 170], fill=(255, 87, 34))
    draw.rectangle([60, 230, W - 60, 1680], fill=(255, 255, 255), outline=(255, 87, 34), width=10)
    draw.ellipse([290, 320, 790, 820], fill=(255, 87, 34), outline=(255, 193, 7), width=12)
    try:
        fh = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", 52)
        f_big = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", 72)
        ft = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", 44)
        fp = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", 64)
    except Exception:
        fh = f_big = ft = fp = ImageFont.load_default()
    draw.text((W // 2, 85), f"KUP10 İNDİRİM | {product['badge']}", fill=(255, 255, 255), font=fh, anchor="mm")
    draw.text((W // 2, 570), product["discount"], fill=(255, 255, 255), font=f_big, anchor="mm")
    words = product["title"].split()
    lines = [" ".join(words[:4]), " ".join(words[4:8]), " ".join(words[8:12])]
    y_pos = 960
    for line in lines:
        if line:
            draw.text((W // 2, y_pos), line, fill=(20, 20, 20), font=ft, anchor="mm")
            y_pos += 70
    draw.rectangle([150, 1440, W - 150, 1590], fill=(255, 87, 34))
    draw.text((W // 2, 1515), product["price"], fill=(255, 255, 255), font=fp, anchor="mm")
    draw.text((W // 2, 1790), "DETAYLAR PROFİLDEKİ LİNKTE", fill=(255, 255, 255), font=ft, anchor="mm")
    bg.save("story.jpg", quality=95)
    return "story.jpg"

def upload_to_github_release(image_path):
    # Görseli doğrudan kendi GitHub depona Release varlığı olarak yükler (Sınırsız & Ücretsiz)
    repo = os.environ["GITHUB_REPOSITORY"]
    gh_token = os.environ["GITHUB_TOKEN"]
    api_host = "api." + "github.com"
    headers = {
        "Authorization": f"Bearer {gh_token}",
        "Accept": "application/vnd.github+json"
    }

    # Önce varsa eski media-host release'ini sil
    r_old = requests.get(f"https://{api_host}/repos/{repo}/releases/tags/media-host", headers=headers, timeout=20)
    if r_old.status_code == 200:
        rel_id = r_old.json()["id"]
        requests.delete(f"https://{api_host}/repos/{repo}/releases/{rel_id}", headers=headers, timeout=20)

    # Yeni release oluştur ve görseli yükle
    r_rel = requests.post(
        f"https://{api_host}/repos/{repo}/releases",
        headers=headers,
        json={"tag_name": "media-host", "name": "Media Host", "draft": False, "prerelease": False},
        timeout=20
    ).json()

    upload_url = r_rel["upload_url"].split("{")[0]
    with open(image_path, "rb") as f:
        r_up = requests.post(
            f"{upload_url}?name=story_{int(time.time())}.jpg",
            headers={"Authorization": f"Bearer {gh_token}", "Content-Type": "image/jpeg"},
            data=f.read(),
            timeout=30
        ).json()
    return r_up["browser_download_url"]

def publish_official_api(product, image_url):
    ig_user_id = os.environ["IG_USER_ID"].strip()
    token = os.environ["IG_ACCESS_TOKEN"].strip()
    fb_host = "graph." + "facebook.com"
    base = f"https://{fb_host}/v21.0/{ig_user_id}"

    # 1. Resmi API ile Hikaye (Story) Yayınla
    r_story = requests.post(f"{base}/media", data={
        "image_url": image_url,
        "media_type": "STORIES",
        "access_token": token
    }, timeout=30).json()
    print("Story konteyner:", r_story)
    if "id" in r_story:
        time.sleep(5)
        pub_story = requests.post(f"{base}/media_publish", data={
            "creation_id": r_story["id"],
            "access_token": token
        }, timeout=30).json()
        print("Hikaye yayın sonucu:", pub_story)

    # 2. Resmi API ile Ana Sayfa Gönderisi (Feed Post) Yayınla
    caption = f"{product['caption']}\n\n🔗 Fırsat Bağlantısı:\n{product['link']}"
    r_post = requests.post(f"{base}/media", data={
        "image_url": image_url,
        "caption": caption,
        "access_token": token
    }, timeout=30).json()
    print("Gönderi konteyner:", r_post)
    if "id" in r_post:
        time.sleep(5)
        pub_post = requests.post(f"{base}/media_publish", data={
            "creation_id": r_post["id"],
            "access_token": token
        }, timeout=30).json()
        print("Gönderi yayın sonucu:", pub_post)
        return "id" in pub_post
    return False

def main():
    history = load_history()
    products = scrape_products()
    if not products: return
    chosen = select_best_product(products, history)
    if not chosen: return
    print("Seçilen fırsat:", chosen["title"])
    img_path = create_story_image(chosen)
    public_url = upload_to_github_release(img_path)
    print("Görsel hazır:", public_url)

    if publish_official_api(chosen, public_url):
        history.append(chosen["link"])
        save_history(history)
        print("RESMİ API İLE PAYLAŞIM BAŞARILI!")

if __name__ == "__main__":
    main()
