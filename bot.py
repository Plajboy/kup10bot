import os, re, html, json, time, random, subprocess, requests
from io import BytesIO
from PIL import Image, ImageDraw, ImageFont
import imageio_ffmpeg
from google import genai

HISTORY_FILE = "history.json"

def load_history():
    return json.load(open(HISTORY_FILE, "r", encoding="utf-8")) if os.path.exists(HISTORY_FILE) else []

def save_history(h):
    json.dump(h[-500:], open(HISTORY_FILE, "w", encoding="utf-8"), ensure_ascii=False, indent=2)

def get_product_image(store_url, title):
    headers = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"}
    # 1. Ürün sayfasının og:image görselini Jina üzerinden çek
    try:
        r = requests.get(f"https://jina.ai{store_url}", headers={"X-Return-Format": "html"}, timeout=20)
        raw = html.unescape(r.text)
        og = re.search(r'property=["\']og:image["\'][^>]*content=["\'](https://[^"\']+)["\']', raw) or \
             re.search(r'content=["\'](https://[^"\']+)["\'][^>]*property=["\']og:image["\']', raw)
        if og:
            img_r = requests.get(og.group(1), headers=headers, timeout=15)
            img = Image.open(BytesIO(img_r.content)).convert("RGB")
            if img.width >= 150 and img.height >= 150:
                return img
    except Exception:
        pass
    return None

def scrape_products():
    products, seen = [], set()
    headers = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"}
    dh_host = "www." + "donanimhaber.com"

    try:
        resp = requests.get(f"https://{dh_host}/rss/tum/sicak-firsatlar/", headers=headers, timeout=25)
        items = re.findall(r'<item>(.*?)</item>', resp.text, re.DOTALL)
        for item in items[:25]:
            tm = re.search(r'<title>(?:<!\[CDATA\[)?(.*?)(?:\]\]>)?</title>', item, re.DOTALL)
            lm = re.search(r'<link>(?:<!\[CDATA\[)?(.*?)(?:\]\]>)?</link>', item, re.DOTALL)
            dm = re.search(r'<description>(?:<!\[CDATA\[)?(.*?)(?:\]\]>)?</description>', item, re.DOTALL)
            if not (tm and lm): continue

            title = html.unescape(tm.group(1)).strip()
            dh_link = lm.group(1).strip()
            desc = html.unescape(dm.group(1)) if dm else ""

            # Mağaza adını ve varsa doğrudan mağaza ürün linkini tespit et
            store_name = "Fırsat"
            for s, dom in [("Trendyol", "trendyol.com"), ("Amazon TR", "amazon.com.tr"), ("Hepsiburada", "hepsiburada.com"), ("n11", "n11.com"), ("Pazarama", "pazarama.com")]:
                if s.lower() in title.lower() or dom in desc.lower():
                    store_name = s
                    break

            prices = re.findall(r'(\d[\d\.,]*\s*TL)', title + " " + desc)
            if not prices or dh_link in seen: continue
            seen.add(dh_link)

            # RSS içindeki görseli veya DH sayfasındaki gerçek ürün görselini al
            img_m = re.search(r'src=["\'](https://[^"\']+\.(?:jpg|jpeg|png|webp))["\']', desc)
            products.append({
                "store": store_name, "title": title, "link": dh_link,
                "price": prices[0], "rss_img": img_m.group(1) if img_m else ""
            })
    except Exception as e:
        print("Tarama hatası:", e)

    print(f"Bulunan gerçek fiyatlı ürün: {len(products)}")
    return products
def select_best_product(products, history):
    avail = [p for p in products if p["link"] not in history] or products
    if not avail: return None
    client = genai.Client(api_key=os.environ["GEMINI_API_KEY"])
    prompt = f'En popüler indirim/kupon ürününü seç ve SADECE JSON dön: {{"index": 0, "headline": "ÇOK SATANLARDA\\nDEV İNDİRİM", "short_title": "Ürün adı max 45 karakter", "badge": "kupon & sepet indirimi", "caption": "2 cümle açıklama ve 5 hashtag (link yok)"}} Liste: {json.dumps(avail[:12], ensure_ascii=False)}'
    try:
        res = client.models.generate_content(model="gemini-2.5-flash", contents=prompt)
        data = json.loads(res.text.strip().replace("```json", "").replace("```", "").strip())
        c = avail[int(data["index"])]
        c.update({"headline": data.get("headline", "ÇOK SATANLARDA\nDEV İNDİRİM"), "short_title": data.get("short_title", c["title"][:45]), "badge": data.get("badge", "kupon & sepet indirimi"), "caption": data.get("caption", f"🔥 {c['title']}\n\n#indirim #kupon #fırsat #kup10indirim")})
        return c
    except Exception:
        c = random.choice(avail)
        c.update({"headline": "ÇOK SATANLARDA\nDEV İNDİRİM", "short_title": c["title"][:45], "badge": "kupon & sepet indirimi", "caption": f"🔥 {c['title']}\n\n#indirim #kupon #fırsat #kup10indirim"})
        return c

def create_media(product):
    W, H = 1080, 1920
    bg = Image.new("RGB", (W, H), (255, 138, 30))
    draw = ImageDraw.Draw(bg)
    top_c, mid_c, bot_c = (255, 148, 26), (252, 82, 48), (229, 36, 53)
    for y in range(H):
        ratio = (y / (H / 2)) if y < H // 2 else ((y - H / 2) / (H / 2))
        c1, c2 = (top_c, mid_c) if y < H // 2 else (mid_c, bot_c)
        draw.line([(0, y), (W, y)], fill=tuple(int(c1[i] + (c2[i] - c1[i]) * ratio) for i in range(3)))

    try:
        fpill = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", 34)
        fhead = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", 62)
        ftitle = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", 44)
        fprice = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", 72)
        fbtn = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", 40)
        ftag = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", 44)
    except Exception:
        fpill = fhead = ftitle = fprice = fbtn = ftag = ImageFont.load_default()

    draw.rounded_rectangle([65, 65, 395, 145], radius=40, fill=(214, 72, 24))
    draw.text((230, 105), "kup10 indirim", fill=(255, 255, 255), font=fpill, anchor="mm")
    draw.rounded_rectangle([740, 65, 1015, 145], radius=40, fill=(255, 255, 255))
    draw.text((877, 105), product["store"], fill=(242, 101, 34), font=fpill, anchor="mm")

    hy = 235
    for line in product["headline"].split("\n")[:2]:
        draw.text((W // 2, hy), line.upper(), fill=(255, 255, 255), font=fhead, anchor="mm")
        hy += 75

    draw.rounded_rectangle([65, 390, W - 65, 1340], radius=55, fill=(255, 255, 255))
    draw.rounded_rectangle([180, 445, W - 180, 960], radius=30, fill=(244, 244, 246))

    prod_img = None
    if product.get("rss_img"):
        try:
            r = requests.get(product["rss_img"], headers={"User-Agent": "Mozilla/5.0"}, timeout=15)
            prod_img = Image.open(BytesIO(r.content)).convert("RGB")
        except Exception:
            pass
    if not prod_img:
        prod_img = get_product_image(product["link"], product["short_title"])

    if prod_img:
        prod_img.thumbnail((680, 490), Image.Resampling.LANCZOS)
        bg.paste(prod_img, ((W - prod_img.width) // 2, 445 + (515 - prod_img.height) // 2))
    else:
        draw.text((W // 2, 700), product["store"].upper(), fill=(230, 75, 45), font=fprice, anchor="mm")

    words = product["short_title"].split()
    draw.text((W // 2, 1020), " ".join(words[:4]), fill=(30, 30, 35), font=ftitle, anchor="mm")
    if len(words) > 4:
        draw.text((W // 2, 1075), " ".join(words[4:8]), fill=(30, 30, 35), font=ftitle, anchor="mm")

    draw.text((W // 2, 1170), product["price"], fill=(232, 68, 42), font=fprice, anchor="mm")
    draw.rounded_rectangle([250, 1235, W - 250, 1300], radius=32, fill=(253, 237, 232))
    draw.text((W // 2, 1267), product["badge"], fill=(216, 67, 21), font=fpill, anchor="mm")

    draw.rounded_rectangle([300, 1400, W - 300, 1505], radius=52, fill=(32, 24, 24))
    draw.text((W // 2, 1452), "ÜRÜNÜ İNCELE", fill=(255, 255, 255), font=fbtn, anchor="mm")
    draw.text((W // 2, 1820), "#tanıtım", fill=(255, 255, 255), font=ftag, anchor="mm")

    bg.save("story.jpg", quality=95)
    subprocess.run([imageio_ffmpeg.get_ffmpeg_exe(), "-y", "-loop", "1", "-i", "story.jpg", "-c:v", "libx264", "-t", "7", "-pix_fmt", "yuv420p", "reel.mp4"], check=True)
    return "story.jpg", "reel.mp4"

def upload_both(story_path, reel_path, ts):
    repo, gh_token = os.environ["GITHUB_REPOSITORY"], os.environ["GITHUB_TOKEN"]
    api = "https://api." + "github.com"
    h = {"Authorization": f"Bearer {gh_token}", "Accept": "application/vnd.github+json"}
    r_old = requests.get(f"{api}/repos/{repo}/releases/tags/media-host", headers=h, timeout=20)
    if r_old.status_code == 200:
        requests.delete(f"{api}/repos/{repo}/releases/{r_old.json()['id']}", headers=h, timeout=20)
    r_rel = requests.post(f"{api}/repos/{repo}/releases", headers=h, json={"tag_name": "media-host", "name": "Media Host"}, timeout=20).json()
    up_url = r_rel["upload_url"].split("{")[0]
    with open(story_path, "rb") as f1:
        s_up = requests.post(f"{up_url}?name=story_{ts}.jpg", headers={"Authorization": f"Bearer {gh_token}", "Content-Type": "image/jpeg"}, data=f1.read(), timeout=60).json()
    with open(reel_path, "rb") as f2:
        r_up = requests.post(f"{up_url}?name=reel_{ts}.mp4", headers={"Authorization": f"Bearer {gh_token}", "Content-Type": "video/mp4"}, data=f2.read(), timeout=60).json()
    return s_up["browser_download_url"], r_up["browser_download_url"]

def main():
    history = load_history()
    products = scrape_products()
    chosen = select_best_product(products, history)
    if not chosen: return
    print("Seçilen:", chosen["store"], "-", chosen["title"])
    s_path, r_path = create_media(chosen)
    s_url, r_url = upload_both(s_path, r_path, int(time.time()))

    ig_id, token = os.environ["IG_USER_ID"].strip(), os.environ["IG_ACCESS_TOKEN"].strip()
    fb_host = "graph." + "facebook.com"
    base = f"https://{fb_host}/v21.0/{ig_id}"

    r_st = requests.post(f"{base}/media", data={"image_url": s_url, "media_type": "STORIES", "access_token": token}, timeout=30).json()
    if "id" in r_st:
        for _ in range(8):
            time.sleep(4)
            st = requests.get(f"https://{fb_host}/v21.0/{r_st['id']}", params={"fields": "status_code", "access_token": token}, timeout=20).json()
            if st.get("status_code") == "FINISHED": break
        requests.post(f"{base}/media_publish", data={"creation_id": r_st["id"], "access_token": token}, timeout=30)

    cap = f"{chosen['caption']}\n\n🔗 Ürün linki hikayede!\n#tanıtım"
    r_reel = requests.post(f"{base}/media", data={"media_type": "REELS", "video_url": r_url, "caption": cap, "share_to_feed": "true", "access_token": token}, timeout=30).json()
    if "id" in r_reel:
        for _ in range(12):
            time.sleep(5)
            st = requests.get(f"https://{fb_host}/v21.0/{r_reel['id']}", params={"fields": "status_code", "access_token": token}, timeout=20).json()
            if st.get("status_code") == "FINISHED": break
        pub_rl = requests.post(f"{base}/media_publish", data={"creation_id": r_reel["id"], "access_token": token}, timeout=30).json()
        if "id" in pub_rl:
            history.append(chosen["link"])
            save_history(history)

if __name__ == "__main__":
    main()
