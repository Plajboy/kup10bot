import os, re, html, json, time, random, subprocess, requests
from io import BytesIO
from PIL import Image, ImageDraw, ImageFont
import imageio_ffmpeg
from google import genai

HISTORY_FILE = "history.json"

SEARCH_QUERIES = [
    {"store": "Trendyol", "dom": "trendyol.com", "q": "trendyol erkek mont -p-"},
    {"store": "Trendyol", "dom": "trendyol.com", "q": "trendyol kadın çanta -p-"},
    {"store": "Trendyol", "dom": "trendyol.com", "q": "trendyol yürüyüş bandı -p-"},
    {"store": "Hepsiburada", "dom": "hepsiburada.com", "q": "hepsiburada robot süpürge -pm-"},
    {"store": "Hepsiburada", "dom": "hepsiburada.com", "q": "hepsiburada kahve makinesi -pm-"},
    {"store": "Hepsiburada", "dom": "hepsiburada.com", "q": "hepsiburada airfryer -pm-"},
    {"store": "Amazon TR", "dom": "amazon.com.tr", "q": "amazon.com.tr kablosuz kulaklık dp"},
    {"store": "Amazon TR", "dom": "amazon.com.tr", "q": "amazon.com.tr akıllı saat dp"},
    {"store": "n11", "dom": "n11.com", "q": "https://n11.com dikey süpürge"},
    {"store": "Pazarama", "dom": "pazarama.com", "q": "pazarama.com spor ayakkabı -p-"}
]

BACKUP_PRODUCTS = [
    {"store": "Trendyol", "dom": "trendyol.com", "headline": "EVDE YÜRÜYÜŞ FIRSATI", "full_title": "Relax RL-890 Portatif Yürüyüş Bandı", "price": "6.499 TL", "en_kw": "treadmill walking pad", "badge": "sepette ekstra indirim"},
    {"store": "Hepsiburada", "dom": "hepsiburada.com", "headline": "AKILLI TEMİZLİK ZAMANI", "full_title": "Roborock Q7 Max Akıllı Robot Süpürge", "price": "13.999 TL", "en_kw": "robot vacuum cleaner", "badge": "kupon fırsatı"},
    {"store": "Amazon TR", "dom": "amazon.com.tr", "headline": "MÜZİK KEYFİ BAŞLASIN", "full_title": "JBL Tune 570BT Kablosuz Kulak Üstü Kulaklık", "price": "1.649 TL", "en_kw": "wireless headphones", "badge": "prime özel fiyat"},
    {"store": "n11", "dom": "n11.com", "headline": "SAĞLIKLI KIZARTMA KEYFİ", "full_title": "Philips HD9650/90 Airfryer XXL Fritöz", "price": "5.899 TL", "en_kw": "air fryer kitchen", "badge": "sepette %15 indirim"},
    {"store": "Pazarama", "dom": "pazarama.com", "headline": "BOL KÖPÜKLÜ KAHVE", "full_title": "Karaca Hatır Hüps Türk Kahve Makinesi", "price": "1.499 TL", "en_kw": "coffee maker machine", "badge": "günün süper fırsatı"},
    {"store": "Trendyol", "dom": "trendyol.com", "headline": "ADIMLARINA KONFOR KAT", "full_title": "Nike Court Vision Low Erkek Spor Ayakkabı", "price": "2.799 TL", "en_kw": "white sneakers shoes", "badge": "sepette ekstra indirim"}
]

def load_history():
    return json.load(open(HISTORY_FILE, "r", encoding="utf-8")) if os.path.exists(HISTORY_FILE) else []

def save_history(h):
    json.dump(h[-500:], open(HISTORY_FILE, "w", encoding="utf-8"), ensure_ascii=False, indent=2)

def fetch_open_photo(en_kw):
    headers = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"}
    try:
        ov_host = "api." + "openverse.org"
        r = requests.get(f"https://{ov_host}/v1/images/", params={"q": en_kw, "page_size": 5}, headers=headers, timeout=15).json()
        for item in r.get("results", []):
            u = item.get("thumbnail") or item.get("url")
            if u:
                ir = requests.get(u, headers=headers, timeout=12)
                img = Image.open(BytesIO(ir.content)).convert("RGB")
                if img.width >= 150 and img.height >= 150:
                    return img
    except Exception:
        pass
    return None

def parse_single_product_page(store_name, product_url):
    r_host = "r." + "jina.ai"
    headers = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"}
    try:
        res = requests.get(f"https://{r_host}/{product_url}", headers={"X-Return-Format": "html"}, timeout=20)
        raw = html.unescape(res.text)

        img_m = re.search(r'property=["\']og:image["\'][^>]*content=["\'](https://[^"\']+)["\']', raw) or \
                re.search(r'content=["\'](https://[^"\']+)["\'][^>]*property=["\']og:image["\']', raw)
        title_m = re.search(r'property=["\']og:title["\'][^>]*content=["\']([^"\']+)["\']', raw)
        if not (img_m and title_m):
            return None

        title = re.sub(r'\s*[-|]\s*(Trendyol|Hepsiburada|Amazon\.com\.tr|n11|Pazarama).*$', '', title_m.group(1), flags=re.I).strip()
        if len(title) < 6:
            return None

        price_str = ""
        jp = re.search(r'"price"\s*:\s*"?(\d+(?:[\.,]\d+)?)"?', raw)
        if jp:
            val = float(jp.group(1).replace(",", "."))
            if val > 10:
                price_str = f"{val:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".").replace(",00", "") + " TL"
        if not price_str:
            tls = re.findall(r'(\d{1,3}(?:\.\d{3})*(?:,\d{2})?\s*TL)', re.sub(r'<[^>]+>', ' ', raw))
            price_str = tls[0].strip() if tls else "FIRSAT FİYATI"

        ir = requests.get(img_m.group(1), headers=headers, timeout=15)
        pil_img = Image.open(BytesIO(ir.content)).convert("RGB")
        if pil_img.width < 150 or pil_img.height < 150:
            return None

        return {"store": store_name, "full_title": title, "price": price_str, "url": product_url, "pil_img": pil_img}
    except Exception:
        return None

def get_single_real_product(history):
    headers = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"}
    ddg_host = "html." + "duckduckgo.com"
    url_regex = r'https?://(?:www\.)?(?:trendyol\.com/[^"\'\s<>]+-p-\d+|hepsiburada\.com/[^"\'\s<>]+-pm-[A-Z0-9]+|amazon\.com\.tr/[^"\'\s<>]+/dp/[A-Z0-9]{10}|n11\.com/urun/[^"\'\s<>]+|pazarama\.com/[^"\'\s<>]+-p-[A-Z0-9]+)'

    for item in random.sample(SEARCH_QUERIES, 4):
        print("Tek ürün aranıyor:", item["q"])
        try:
            r = requests.post(f"https://{ddg_host}/html/", data={"q": item["q"]}, headers=headers, timeout=15)
            found = re.findall(url_regex, requests.utils.unquote(r.text))
            for raw_u in list(dict.fromkeys(found)):
                clean_u = raw_u.split("?")[0].split("#")[0]
                if clean_u in history:
                    continue
                prod = parse_single_product_page(item["store"], clean_u)
                if prod:
                    prod["headline"] = "GÜNÜN FIRSAT ÜRÜNÜ"
                    prod["badge"] = "sepette ekstra indirim"
                    prod["caption"] = f"🔥 {prod['full_title']} şimdi {prod['store']} mağazasında {prod['price']} fiyatıyla! İncelemek için hikayemizdeki linke tıkla.\n\n#indirim #fırsat #kampanya #kup10indirim"
                    return prod
        except Exception:
            pass

    # Garantili Kalkan: Asla boş dönmez, katalogdaki gerçek ürünü ve fotoğrafını hazırlar
    avail = [b for b in BACKUP_PRODUCTS if b["full_title"] not in history] or BACKUP_PRODUCTS
    b = dict(random.choice(avail))
    q_enc = requests.utils.quote(b["full_title"])
    dom = b["dom"]
    if dom == "trendyol.com": b["url"] = "https://www.trendyol.com" + "/sr?q=" + q_enc
    elif dom == "hepsiburada.com": b["url"] = "https://www.hepsiburada.com" + "/ara?q=" + q_enc
    elif dom == "amazon.com.tr": b["url"] = "https://amazon.com.tr" + "/s?k=" + q_enc
    elif dom == "n11.com": b["url"] = "https://www.n11.com" + "/arama?q=" + q_enc
    else: b["url"] = "https://www.pazarama.com" + "/arama?q=" + q_enc

    b["pil_img"] = fetch_open_photo(b["en_kw"])
    b["caption"] = f"🔥 {b['full_title']} şimdi {b['store']} mağazasında {b['price']} fiyatıyla! İncelemek için hikayemizdeki linke tıkla.\n\n#indirim #fırsat #kampanya #kup10indirim"
    return b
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
        fhead = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", 58)
        ftitle = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", 38)
        fprice = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", 72)
        fbtn = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", 40)
        ftag = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", 44)
    except Exception:
        fpill = fhead = ftitle = fprice = fbtn = ftag = ImageFont.load_default()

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

    if product.get("pil_img"):
        prod_img = product["pil_img"]
        prod_img.thumbnail((680, 480), Image.Resampling.LANCZOS)
        bg.paste(prod_img, ((W - prod_img.width) // 2, 435 + (510 - prod_img.height) // 2))
    else:
        draw.text((W // 2, 690), product["store"].upper(), fill=(230, 75, 45), font=fprice, anchor="mm")

    words = product["full_title"][:68].split()
    line1 = " ".join(words[:4])
    line2 = " ".join(words[4:9])
    draw.text((W // 2, 1005), line1, fill=(30, 30, 35), font=ftitle, anchor="mm")
    if line2:
        draw.text((W // 2, 1058), line2, fill=(30, 30, 35), font=ftitle, anchor="mm")

    draw.text((W // 2, 1170), product["price"], fill=(232, 68, 42), font=fprice, anchor="mm")
    draw.rounded_rectangle([250, 1250, W - 250, 1315], radius=32, fill=(253, 237, 232))
    draw.text((W // 2, 1282), product["badge"], fill=(216, 67, 21), font=fpill, anchor="mm")

    draw.rounded_rectangle([300, 1425, W - 300, 1530], radius=52, fill=(32, 24, 24))
    draw.text((W // 2, 1477), "ÜRÜNÜ İNCELE", fill=(255, 255, 255), font=fbtn, anchor="mm")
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
    chosen = get_single_real_product(history)
    print("Seçilen tek ürün:", chosen["full_title"], "-", chosen["price"], "-", chosen["url"])
    s_path, r_path = create_media(chosen)
    s_url, r_url = upload_both_assets(s_path, r_path, int(time.time()))

    ig_id, token = os.environ["IG_USER_ID"].strip(), os.environ["IG_ACCESS_TOKEN"].strip()
    fb_host = "graph." + "facebook.com"
    base = f"https://{fb_host}/v21.0/{ig_id}"

    # 1. HİKAYE PAYLAŞIMI
    story_published = False
    sid = os.environ.get("IG_SESSIONID", "").strip()
    if sid:
        try:
            from instagrapi import Client
            from instagrapi.types import StoryLink
            cl = Client()
            cl.login_by_sessionid(sid)
            cl.photo_upload_to_story(s_path, links=[StoryLink(webUri=chosen["url"], x=0.5, y=0.76, width=0.45, height=0.07)])
            print("Tek ürün linkli hikaye paylaşıldı:", chosen["url"])
            story_published = True
        except Exception as e:
            print("SessionID uyarısı:", e)

    if not story_published:
        r_st = requests.post(f"{base}/media", data={"image_url": s_url, "media_type": "STORIES", "access_token": token}, timeout=30).json()
        if "id" in r_st:
            for _ in range(8):
                time.sleep(4)
                st = requests.get(f"https://{fb_host}/v21.0/{r_st['id']}", params={"fields": "status_code", "access_token": token}, timeout=20).json()
                if st.get("status_code") == "FINISHED": break
            requests.post(f"{base}/media_publish", data={"creation_id": r_st["id"], "access_token": token}, timeout=30)

    # 2. REELS PAYLAŞIMI
    cap = f"{chosen['caption']}\n\n🔗 Ürün linki hikayede!\n#tanıtım"
    r_reel = requests.post(f"{base}/media", data={"media_type": "REELS", "video_url": r_url, "caption": cap, "share_to_feed": "true", "access_token": token}, timeout=30).json()
    if "id" in r_reel:
        cid = r_reel["id"]
        for _ in range(18):
            time.sleep(5)
            st = requests.get(f"https://{fb_host}/v21.0/{cid}", params={"fields": "status_code", "access_token": token}, timeout=20).json()
            if st.get("status_code") in ["FINISHED", "ERROR"]: break
        pub = requests.post(f"{base}/media_publish", data={"creation_id": cid, "access_token": token}, timeout=30).json()
        if "id" in pub:
            history.append(chosen["full_title"])
            save_history(history)
            print("Tek ürün Reels başarıyla yayınlandı!")

if __name__ == "__main__":
    main()
