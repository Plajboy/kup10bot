import os, re, gzip, html, json, time, random, subprocess, requests
from io import BytesIO
from PIL import Image, ImageDraw, ImageFont
import imageio_ffmpeg
from google import genai

HISTORY_FILE = "history.json"

# Mağazaların Google botlarına açık tuttuğu resmi XML Site Haritaları (Ücretsiz ve sınırsız)
SITEMAP_SOURCES = [
    {"name": "n11", "index": "https://n11.com", "prod_filter": "/urun/"},
    {"name": "Pazarama", "index": "https://pazarama.com", "prod_filter": "-p-"},
    {"name": "Hepsiburada", "index": "https://hepsiburada.com", "prod_filter": "-pm-"},
    {"name": "Trendyol", "index": "https://trendyol.com", "prod_filter": "-p-"},
    {"name": "Amazon TR", "index": "https://amazon.com.tr", "prod_filter": "/dp/"}
]

def load_history():
    return json.load(open(HISTORY_FILE, "r", encoding="utf-8")) if os.path.exists(HISTORY_FILE) else []

def save_history(h):
    json.dump(h[-500:], open(HISTORY_FILE, "w", encoding="utf-8"), ensure_ascii=False, indent=2)

def fetch_xml_text(url):
    headers = {"User-Agent": "Mozilla/5.0 (compatible; Googlebot/2.1; +http://google.com)"}
    r = requests.get(url, headers=headers, timeout=20)
    if url.endswith(".gz") or r.content[:2] == b'\x1f\x8b':
        return gzip.decompress(r.content).decode("utf-8", errors="ignore")
    return r.text

def parse_single_product(store_name, product_url):
    r_host = "r." + "jina.ai"
    headers = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"}
    try:
        res = requests.get(f"https://{r_host}/{product_url}", headers={"X-Return-Format": "html"}, timeout=25)
        raw = html.unescape(res.text)

        img_m = re.search(r'property=["\']og:image["\'][^>]*content=["\'](https://[^"\']+)["\']', raw) or \
                re.search(r'content=["\'](https://[^"\']+)["\'][^>]*property=["\']og:image["\']', raw)
        title_m = re.search(r'property=["\']og:title["\'][^>]*content=["\']([^"\']+)["\']', raw)
        if not (img_m and title_m):
            return None

        title = re.sub(r'\s*[-|]\s*(Trendyol|Hepsiburada|Amazon\.com\.tr|n11|Pazarama).*$', '', title_m.group(1), flags=re.I).strip()
        if len(title) < 6 or "bulunamadı" in title.lower():
            return None

        price_str = ""
        jp = re.search(r'"price"\s*:\s*"?(\d+(?:[\.,]\d+)?)"?', raw)
        if jp:
            val = float(jp.group(1).replace(",", "."))
            if val > 10:
                price_str = f"{val:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".").replace(",00", "") + " TL"
        if not price_str:
            tls = re.findall(r'(\d{1,3}(?:\.\d{3})*(?:,\d{2})?\s*TL)', re.sub(r'<[^>]+>', ' ', raw))
            if tls:
                price_str = tls[0].strip()
        if not price_str:
            return None

        ir = requests.get(img_m.group(1), headers=headers, timeout=15)
        pil_img = Image.open(BytesIO(ir.content)).convert("RGB")
        if pil_img.width < 150 or pil_img.height < 150:
            return None

        return {"store": store_name, "title": title, "price": price_str, "url": product_url, "pil_img": pil_img}
    except Exception:
        return None

def scrape_5_stores_via_sitemap(history):
    for store in random.sample(SITEMAP_SOURCES, len(SITEMAP_SOURCES)):
        print(f"5 mağaza XML haritası taranıyor -> {store['name']}...")
        try:
            root_xml = fetch_xml_text(store["index"])
            locs = re.findall(r'<loc>(https?://[^<]+)</loc>', root_xml)

            # Eğer alt XML haritaları varsa ürün içeren bir alt haritaya gir
            sub_sitemaps = [u for u in locs if ".xml" in u and any(k in u.lower() for k in ["prod", "urun", "item", "detail", "p_"])] or [u for u in locs if ".xml" in u]
            product_urls = [u for u in locs if store["prod_filter"] in u]

            if not product_urls and sub_sitemaps:
                sub_url = random.choice(sub_sitemaps[:25])
                sub_xml = fetch_xml_text(sub_url)
                sub_locs = re.findall(r'<loc>(https?://[^<]+)</loc>', sub_xml)
                product_urls = [u for u in sub_locs if store["prod_filter"] in u]

            random.shuffle(product_urls)
            for prod_u in product_urls[:8]:
                clean_u = prod_u.split("?")[0].strip()
                if clean_u in history:
                    continue
                prod = parse_single_product(store["name"], clean_u)
                if prod:
                    return prod
        except Exception as e:
            print(f"{store['name']} XML haritası atlandı:", e)
    return None
def enrich_product_text(product):
    try:
        client = genai.Client(api_key=os.environ["GEMINI_API_KEY"])
        prompt = f"""
        Tekil Ürün: {product['title']} | Mağaza: {product['store']} | Fiyat: {product['price']}
        SADECE JSON dön:
        {{
          "headline": "Ürünü anlatan 2 veya 3 kelimelik vurucu Türkçe başlık (Ör: EVDE YÜRÜYÜŞ FIRSATI)",
          "badge": "sepette ekstra indirim",
          "caption": "Bu tekil ürünü tanıtan akıcı, ilgi çekici 2 Türkçe cümle (link yazma)",
          "hashtags": "#indirim #fırsat #kampanya #keşfet #alisveris + ürüne özel 8 yüksek erişimli Türkçe hashtag"
        }}
        """
        res = client.models.generate_content(model="gemini-2.5-flash", contents=prompt)
        data = json.loads(res.text.strip().replace("```json", "").replace("```", "").strip())
        product["headline"] = data.get("headline", "GÜNÜN FIRSAT ÜRÜNÜ")
        product["badge"] = data.get("badge", "günün fırsatı")
        cap = data.get("caption", f"🔥 {product['title']} şimdi {product['store']} mağazasında {product['price']} fiyatıyla!")
        tags = data.get("hashtags", "#indirim #fırsat #kampanya #keşfet #alisveris #ürünönerisi")
        product["full_caption"] = f"{cap}\n\n🔗 Ürün linki hikayede!\n\n{tags} #tanıtım"
    except Exception:
        product["headline"] = "GÜNÜN FIRSAT ÜRÜNÜ"
        product["badge"] = "günün fırsatı"
        product["full_caption"] = f"🔥 {product['title']} şimdi {product['store']} mağazasında {product['price']} fiyatıyla!\n\n🔗 Ürün linki hikayede!\n\n#indirim #fırsat #kampanya #keşfet #tanıtım"
    return product

def create_media(product):
    W, H = 1080, 1920
    bg = Image.new("RGB", (W, H), (255, 138, 30))
    draw = ImageDraw.Draw(bg)
    top_c, mid_c, bot_c = (255, 148, 26), (252, 82, 48), (229, 36, 53)
    for y in range(H):
        ratio = (y / (H / 2)) if y < H // 2 else ((y - H / 2) / (H / 2))
        c1, c2 = (top_c, mid_c) if y < H // 2 else (mid_c, bot_c)
        draw.line([(0, y), (W, y)], fill=tuple(int(c1[i] + (c2[i] - c1[i]) * ratio) for i in range(3)))

    fpill = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", 34)
    fhead = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", 58)
    ftitle = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", 38)
    fprice = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", 72)
    fbtn = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", 40)
    ftag = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", 44)

    draw.rounded_rectangle([65, 65, 395, 145], radius=40, fill=(214, 72, 24))
    draw.text((230, 105), "kup10 indirim", fill=(255, 255, 255), font=fpill, anchor="mm")
    draw.rounded_rectangle([740, 65, 1015, 145], radius=40, fill=(255, 255, 255))
    draw.text((877, 105), product["store"], fill=(242, 101, 34), font=fpill, anchor="mm")

    h_words = product["headline"].upper().split()
    if len(h_words) <= 3:
        draw.text((W // 2, 265), " ".join(h_words), fill=(255, 255, 255), font=fhead, anchor="mm")
    else:
        mid = len(h_words) // 2
        draw.text((W // 2, 230), " ".join(h_words[:mid]), fill=(255, 255, 255), font=fhead, anchor="mm")
        draw.text((W // 2, 300), " ".join(h_words[mid:]), fill=(255, 255, 255), font=fhead, anchor="mm")

    draw.rounded_rectangle([65, 390, W - 65, 1365], radius=55, fill=(255, 255, 255))
    draw.rounded_rectangle([180, 435, W - 180, 945], radius=30, fill=(255, 255, 255), outline=(235, 235, 238), width=3)

    cover = product["pil_img"]
    cover.thumbnail((680, 480), Image.Resampling.LANCZOS)
    bg.paste(cover, ((W - cover.width) // 2, 435 + (510 - cover.height) // 2))

    words = product["title"][:68].split()
    draw.text((W // 2, 1005), " ".join(words[:4]), fill=(30, 30, 35), font=ftitle, anchor="mm")
    if len(words) > 4:
        draw.text((W // 2, 1058), " ".join(words[4:9]), fill=(30, 30, 35), font=ftitle, anchor="mm")

    draw.text((W // 2, 1170), product["price"], fill=(232, 68, 42), font=fprice, anchor="mm")
    draw.rounded_rectangle([250, 1250, W - 250, 1315], radius=32, fill=(253, 237, 232))
    draw.text((W // 2, 1282), product["badge"], fill=(216, 67, 21), font=fpill, anchor="mm")

    draw.rounded_rectangle([300, 1425, W - 300, 1530], radius=52, fill=(32, 24, 24))
    draw.text((W // 2, 1477), "ÜRÜNÜ İNCELE", fill=(255, 255, 255), font=fbtn, anchor="mm")
    draw.text((W // 2, 1820), "#tanıtım", fill=(255, 255, 255), font=ftag, anchor="mm")

    bg.save("story.jpg", quality=95)
    subprocess.run([imageio_ffmpeg.get_ffmpeg_exe(), "-y", "-loop", "1", "-i", "story.jpg", "-c:v", "libx264", "-t", "7", "-pix_fmt", "yuv420p", "reel.mp4"], check=True)
    return "story.jpg", "reel.mp4"

def upload_assets(s_path, r_path):
    repo, gh_token = os.environ["GITHUB_REPOSITORY"], os.environ["GITHUB_TOKEN"]
    api = "https://api." + "github.com"
    h = {"Authorization": f"Bearer {gh_token}", "Accept": "application/vnd.github+json"}
    r_old = requests.get(f"{api}/repos/{repo}/releases/tags/media-host", headers=h, timeout=20)
    if r_old.status_code == 200:
        requests.delete(f"{api}/repos/{repo}/releases/{r_old.json()['id']}", headers=h, timeout=20)
    r_rel = requests.post(f"{api}/repos/{repo}/releases", headers=h, json={"tag_name": "media-host", "name": "Media Host"}, timeout=20).json()
    up_url = r_rel["upload_url"].split("{")[0]
    ts = int(time.time())
    s_up = requests.post(f"{up_url}?name=story_{ts}.jpg", headers={"Authorization": f"Bearer {gh_token}", "Content-Type": "image/jpeg"}, data=open(s_path, "rb").read(), timeout=60).json()
    r_up = requests.post(f"{up_url}?name=reel_{ts}.mp4", headers={"Authorization": f"Bearer {gh_token}", "Content-Type": "video/mp4"}, data=open(r_path, "rb").read(), timeout=60).json()
    return s_up["browser_download_url"], r_up["browser_download_url"]

def main():
    history = load_history()
    chosen = scrape_5_stores_via_sitemap(history)
    if not chosen:
        print("5 mağazadan tekil ürün bulunamadı.")
        return

    chosen = enrich_product_text(chosen)
    print("Seçilen tekil ürün:", chosen["store"], "-", chosen["title"], "-", chosen["price"], "-", chosen["url"])
    s_path, r_path = create_media(chosen)
    s_url, r_url = upload_assets(s_path, r_path)

    ig_id, token = os.environ["IG_USER_ID"].strip(), os.environ["IG_ACCESS_TOKEN"].strip()
    fb_host = "graph." + "facebook.com"
    base = f"https://{fb_host}/v21.0/{ig_id}"

    # 1. HİKAYE PAYLAŞIMI (Doğrudan tekil ürün linki ile)
    sid = os.environ.get("IG_SESSIONID", "").strip()
    if sid:
        try:
            from instagrapi import Client
            from instagrapi.types import StoryLink
            cl = Client()
            cl.login_by_sessionid(sid)
            cl.photo_upload_to_story(s_path, links=[StoryLink(webUri=chosen["url"], x=0.5, y=0.76, width=0.45, height=0.07)])
            print("Tekil ürün linkli hikaye paylaşıldı:", chosen["url"])
        except Exception as e:
            print("SessionID uyarısı:", e)

    # 2. REELS PAYLAŞIMI (Keşfet hashtag'leriyle)
    r_reel = requests.post(f"{base}/media", data={"media_type": "REELS", "video_url": r_url, "caption": chosen["full_caption"], "share_to_feed": "true", "access_token": token}, timeout=30).json()
    if "id" in r_reel:
        cid = r_reel["id"]
        for _ in range(18):
            time.sleep(5)
            st = requests.get(f"https://{fb_host}/v21.0/{cid}", params={"fields": "status_code", "access_token": token}, timeout=20).json()
            if st.get("status_code") in ["FINISHED", "ERROR"]: break
        pub = requests.post(f"{base}/media_publish", data={"creation_id": cid, "access_token": token}, timeout=30).json()
        if "id" in pub:
            history.append(chosen["url"])
            save_history(history)
            print("Reels başarıyla yayınlandı!")

if __name__ == "__main__":
    main()
