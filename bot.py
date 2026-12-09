import os, re, html, json, time, random, subprocess, requests
from io import BytesIO
from PIL import Image, ImageDraw, ImageFont
import imageio_ffmpeg
from google import genai

HISTORY_FILE = "history.json"

CATEGORIES = [
    {"cat": "Elektronik", "kw": "kulaklik", "en": "wireless headphones"},
    {"cat": "Erkek Giyim", "kw": "erkek-mont", "en": "mens winter jacket"},
    {"cat": "Kadın Giyim", "kw": "kadin-canta", "en": "womens handbag"},
    {"cat": "Ev & Temizlik", "kw": "robot-supurge", "en": "robot vacuum cleaner"},
    {"cat": "Mutfak", "kw": "kahve-makinesi", "en": "coffee machine"},
    {"cat": "Ayakkabı", "kw": "spor-ayakkabi", "en": "running sneakers"}
]

TARGET_STORES = ["Trendyol", "Hepsiburada", "Amazon TR", "n11", "Pazarama"]

def load_history():
    return json.load(open(HISTORY_FILE, "r", encoding="utf-8")) if os.path.exists(HISTORY_FILE) else []

def save_history(h):
    json.dump(h[-500:], open(HISTORY_FILE, "w", encoding="utf-8"), ensure_ascii=False, indent=2)

def make_store_search_link(store_name, product_title):
    q = requests.utils.quote(product_title[:45])
    links = {
        "Trendyol": f"https://trendyol.com{q}",
        "Hepsiburada": f"https://hepsiburada.com{q}",
        "Amazon TR": f"https://amazon.com.tr{q}",
        "n11": f"https://n11.com{q}",
        "Pazarama": f"https://pazarama.com{q}"
    }
    return links.get(store_name, f"https://trendyol.com{q}")

def get_fallback_image(en_kw):
    headers = {"User-Agent": "Kup10IndirimBot/1.0 (https://instagram.com)"}
    api_host = "commons." + "wikimedia.org"
    try:
        params = {
            "action": "query", "generator": "search",
            "gsrsearch": f"filetype:bitmap {en_kw}", "gsrnamespace": "6",
            "gsrlimit": "5", "prop": "imageinfo", "iiprop": "url", "iiurlwidth": "800", "format": "json"
        }
        res = requests.get(f"https://{api_host}/w/api.php", params=params, headers=headers, timeout=15).json()
        for p in res.get("query", {}).get("pages", {}).values():
            u = p.get("imageinfo", [{}])[0].get("thumburl", "")
            if u and u.lower().endswith((".jpg", ".jpeg", ".png")):
                ir = requests.get(u, headers=headers, timeout=12)
                return Image.open(BytesIO(ir.content)).convert("RGB")
    except Exception:
        pass
    return None

def scrape_catalog_products():
    products, seen = [], set()
    r_host = "r." + "jina.ai"
    cimri_host = "www." + "cimri.com"
    chosen_cat = random.choice(CATEGORIES)
    chosen_store = random.choice(TARGET_STORES)
    print(f"Kategori: {chosen_cat['cat']} | Mağaza: {chosen_store}")

    try:
        url = f"https://{r_host}/https://{cimri_host}/{chosen_cat['kw']}"
        resp = requests.get(url, headers={"X-Return-Format": "html"}, timeout=35)
        raw = html.unescape(resp.text)

        # Sayfadaki tüm fiyat bloklarını (TL) bul ve etrafındaki gerçek ürün adı + görselini çıkar
        for m in re.finditer(r'(\d{1,3}(?:\.\d{3})*(?:,\d{2})?\s*TL)', raw):
            price_str = m.group(1).strip()
            block = raw[max(0, m.start() - 1200):min(len(raw), m.end() + 400)]

            # Ürün adı (alt, title veya h3/h2 etiketi içinden)
            title_m = re.search(r'(?:alt|title)=["\']([^"\']{10,85})["\']', block) or \
                      re.search(r'<h[23][^>]*>([^<]{10,85})</h[23]>', block)
            if not title_m: continue
            title = re.sub(r'\s+', ' ', title_m.group(1)).strip()
            if title in seen or any(w in title.lower() for w in ["cimri", "logo", "ikon", "banner"]):
                continue

            # Ürün görseli (http ile başlayan jpg/png/webp)
            imgs = re.findall(r'https://[^\s"\'<>]+\.(?:jpg|jpeg|png|webp)', block)
            valid_imgs = [i for i in imgs if not any(x in i.lower() for x in ["logo", "icon", "sprite", "svg", "badge"])]

            seen.add(title)
            products.append({
                "store": chosen_store,
                "category": chosen_cat["cat"],
                "en_kw": chosen_cat["en"],
                "title": title,
                "link": make_store_search_link(chosen_store, title),
                "img_url": valid_imgs[0] if valid_imgs else "",
                "price": price_str
            })
            if len(products) >= 10:
                break
    except Exception as e:
        print("Katalog tarama uyarısı:", e)

    print(f"Bulunan gerçek ürün sayısı: {len(products)}")
    return products
def select_best_product(products, history):
    avail = [p for p in products if p["title"] not in history] or products
    if not avail: return None
    client = genai.Client(api_key=os.environ["GEMINI_API_KEY"])
    prompt = f"""
    Aşağıdaki gerçek ürünlerden kullanıcıların en çok tercih edeceği 1 ürünü seç ve SADECE şu JSON formatında yanıt ver:
    {{
      "index": 0,
      "headline": "ÇOK SATANLARDA\\nDEV İNDİRİM",
      "short_title": "Ürünün kendi net ve anlaşılır adı (en fazla 42 karakter)",
      "badge": "sepette ekstra indirim",
      "caption": "Bu ürünü tanıtan akıcı, anlamlı 2 Türkçe cümle ve 5 popüler hashtag (link yazma)"
    }}
    Ürünler: {json.dumps(avail, ensure_ascii=False)}
    """
    try:
        res = client.models.generate_content(model="gemini-2.5-flash", contents=prompt)
        data = json.loads(res.text.strip().replace("```json", "").replace("```", "").strip())
        c = avail[int(data["index"])]
        c.update({
            "headline": data.get("headline", "ÇOK SATANLARDA\nDEV İNDİRİM"),
            "short_title": data.get("short_title", c["title"][:42]),
            "badge": data.get("badge", "kupon & sepet indirimi"),
            "caption": data.get("caption", f"🔥 {c['title']} şimdi {c['store']} mağazasında harika fiyatıyla! Fırsatı kaçırmamak için hikayemizdeki linke tıkla.\n\n#indirim #fırsat #kampanya #kup10indirim")
        })
        return c
    except Exception:
        c = random.choice(avail)
        c.update({
            "headline": "ÇOK SATANLARDA\nDEV İNDİRİM",
            "short_title": c["title"][:42],
            "badge": "kupon & sepet indirimi",
            "caption": f"🔥 {c['title']} şimdi {c['store']} mağazasında harika fiyatıyla! Fırsatı kaçırmamak için hikayemizdeki linke tıkla.\n\n#indirim #fırsat #kampanya #kup10indirim"
        })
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
    if product.get("img_url"):
        try:
            r = requests.get(product["img_url"], headers={"User-Agent": "Mozilla/5.0"}, timeout=15)
            im = Image.open(BytesIO(r.content)).convert("RGB")
            if im.width >= 120 and im.height >= 120:
                prod_img = im
        except Exception:
            pass
    if not prod_img:
        prod_img = get_fallback_image(product["en_kw"])

    if prod_img:
        prod_img.thumbnail((680, 490), Image.Resampling.LANCZOS)
        bg.paste(prod_img, ((W - prod_img.width) // 2, 445 + (515 - prod_img.height) // 2))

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

def upload_both_assets(story_path, reel_path, ts):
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
    products = scrape_catalog_products()
    chosen = select_best_product(products, history)
    if not chosen:
        print("Ürün bulunamadı.")
        return
    print("Seçilen ürün:", chosen["store"], "-", chosen["title"], "-", chosen["price"])
    s_path, r_path = create_media(chosen)
    s_url, r_url = upload_both_assets(s_path, r_path, int(time.time()))

    ig_id, token = os.environ["IG_USER_ID"].strip(), os.environ["IG_ACCESS_TOKEN"].strip()
    fb_host = "graph." + "facebook.com"
    base = f"https://{fb_host}/v21.0/{ig_id}"

    # 1. HİKAYE PAYLAŞIMI (Tıklanabilir ürün linki ile)
    story_published = False
    sid = os.environ.get("IG_SESSIONID", "").strip()
    if sid:
        try:
            from instagrapi import Client
            from instagrapi.types import StoryLink
            cl = Client()
            cl.login_by_sessionid(sid)
            cl.photo_upload_to_story(s_path, links=[StoryLink(webUri=chosen["link"], x=0.5, y=0.76, width=0.45, height=0.07)])
            print("Linkli hikaye başarıyla paylaşıldı!")
            story_published = True
        except Exception as e:
            print("SessionID uyarısı (Resmi API ile hikaye atılıyor):", e)

    if not story_published:
        r_st = requests.post(f"{base}/media", data={"image_url": s_url, "media_type": "STORIES", "access_token": token}, timeout=30).json()
        if "id" in r_st:
            for _ in range(8):
                time.sleep(4)
                st = requests.get(f"https://{fb_host}/v21.0/{r_st['id']}", params={"fields": "status_code", "access_token": token}, timeout=20).json()
                if st.get("status_code") == "FINISHED": break
            requests.post(f"{base}/media_publish", data={"creation_id": r_st["id"], "access_token": token}, timeout=30)

    # 2. REELS PAYLAŞIMI (Linksiz ve anlamlı açıklamayla)
    cap = f"{chosen['caption']}\n\n🔗 Ürün linki hikayede!\n#tanıtım"
    r_reel = requests.post(f"{base}/media", data={"media_type": "REELS", "video_url": r_url, "caption": cap, "share_to_feed": "true", "access_token": token}, timeout=30).json()
    if "id" in r_reel:
        for _ in range(12):
            time.sleep(5)
            st = requests.get(f"https://{fb_host}/v21.0/{r_reel['id']}", params={"fields": "status_code", "access_token": token}, timeout=20).json()
            if st.get("status_code") == "FINISHED": break
        pub = requests.post(f"{base}/media_publish", data={"creation_id": r_reel["id"], "access_token": token}, timeout=30).json()
        if "id" in pub:
            history.append(chosen["title"])
            save_history(history)
            print("Reels başarıyla yayınlandı!")

if __name__ == "__main__":
    main()
