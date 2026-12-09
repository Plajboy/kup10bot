import os, re, html, json, time, random, subprocess, requests
from io import BytesIO
from PIL import Image, ImageDraw, ImageFont
import imageio_ffmpeg
from google import genai

HISTORY_FILE = "history.json"

CATEGORIES = [
    "erkek kışlık mont", "kadın omuz çantası", "kablosuz bluetooth kulaklık",
    "akıllı robot süpürge", "airfryer fritöz", "erkek spor ayakkabı",
    "kadın bot çizme", "espresso kahve makinesi", "dikey şarjlı süpürge",
    "erkek parfüm", "kadın parfüm", "akıllı saat"
]

TARGET_STORES = [
    {"name": "Trendyol", "domain": "trendyol.com", "pattern": r'https?://(?:www\.)?trendyol\.com/[^"\'\s<>]+-p-\d+'},
    {"name": "Hepsiburada", "domain": "hepsiburada.com", "pattern": r'https?://(?:www\.)?hepsiburada\.com/[^"\'\s<>]+-pm-[A-Z0-9]+'},
    {"name": "Amazon TR", "domain": "amazon.com.tr", "pattern": r'https?://(?:www\.)?amazon\.com\.tr/[^"\'\s<>]+/dp/[A-Z0-9]{10}'},
    {"name": "n11", "domain": "n11.com", "pattern": r'https?://(?:www\.)?n11\.com/urun/[^"\'\s<>]+'},
    {"name": "Pazarama", "domain": "pazarama.com", "pattern": r'https?://(?:www\.)?pazarama\.com/[^"\'\s<>]+-p-[A-Z0-9]+'}
]

def load_history():
    return json.load(open(HISTORY_FILE, "r", encoding="utf-8")) if os.path.exists(HISTORY_FILE) else []

def save_history(h):
    json.dump(h[-500:], open(HISTORY_FILE, "w", encoding="utf-8"), ensure_ascii=False, indent=2)

def extract_exact_product_from_url(store, product_url):
    r_host = "r." + "jina.ai"
    headers = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"}
    try:
        res = requests.get(f"https://{r_host}/{product_url}", headers={"X-Return-Format": "html"}, timeout=25)
        raw = html.unescape(res.text)

        # 1. Sayfanın kendi resmi kapak fotoğrafı (og:image)
        img_m = re.search(r'property=["\']og:image["\'][^>]*content=["\'](https://[^"\']+)["\']', raw) or \
                re.search(r'content=["\'](https://[^"\']+)["\'][^>]*property=["\']og:image["\']', raw)
        if not img_m:
            return None
        cover_img_url = img_m.group(1)

        # 2. Sayfanın kendi resmi ürün başlığı (og:title)
        title_m = re.search(r'property=["\']og:title["\'][^>]*content=["\']([^"\']+)["\']', raw) or \
                  re.search(r'content=["\']([^"\']+)["\'][^>]*property=["\']og:title["\']', raw)
        if not title_m:
            return None
        exact_title = re.sub(r'\s*[-|]\s*(Trendyol|Hepsiburada|Amazon\.com\.tr|n11|Pazarama).*$', '', title_m.group(1), flags=re.I).strip()
        if len(exact_title) < 6:
            return None

        # 3. Sayfadaki gerçek satış fiyatı (JSON-LD price veya TL etiketi)
        price_str = ""
        json_price = re.search(r'"price"\s*:\s*"?(\d+(?:[\.,]\d+)?)"?', raw)
        if json_price:
            val = float(json_price.group(1).replace(",", "."))
            if val > 10:
                price_str = f"{val:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".").replace(",00", "") + " TL"
        if not price_str:
            tl_matches = re.findall(r'(\d{1,3}(?:\.\d{3})*(?:,\d{2})?\s*TL)', re.sub(r'<[^>]+>', ' ', raw))
            if tl_matches:
                price_str = tl_matches[0].strip()

        if not price_str:
            return None

        # Kapak fotoğrafını indirip doğrula
        ir = requests.get(cover_img_url, headers=headers, timeout=15)
        pil_img = Image.open(BytesIO(ir.content)).convert("RGB")
        if pil_img.width < 150 or pil_img.height < 150:
            return None

        return {
            "store": store["name"],
            "full_title": exact_title,
            "price": price_str,
            "link": product_url,
            "pil_img": pil_img
        }
    except Exception as e:
        print(f"Ürün sayfası okunamadı ({product_url}):", e)
        return None

def get_verified_store_product(history):
    headers = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"}
    bing_host = "www." + "bing.com"
    ddg_host = "html." + "duckduckgo.com"

    # Rastgele 3 mağaza ve kategori kombinasyonuyla gerçek ürün sayfalarını tara
    for _ in range(4):
        store = random.choice(TARGET_STORES)
        cat = random.choice(CATEGORIES)
        query = f"site:{store['domain']} {cat}"
        print(f"Aranıyor: {store['name']} -> {cat}")

        candidate_urls = []
        try:
            r1 = requests.get(f"https://{bing_host}/search", params={"q": query, "cc": "TR", "setlang": "tr"}, headers=headers, timeout=15)
            candidate_urls += re.findall(store["pattern"], html.unescape(r1.text))
        except Exception:
            pass

        if not candidate_urls:
            try:
                r2 = requests.post(f"https://{ddg_host}/html/", data={"q": query}, headers=headers, timeout=15)
                decoded = requests.utils.unquote(r2.text)
                candidate_urls += re.findall(store["pattern"], decoded)
            except Exception:
                pass

        for u in list(dict.fromkeys(candidate_urls)):
            clean_u = u.split("?")[0].split("#")[0]
            if clean_u in history:
                continue
            prod = extract_exact_product_from_url(store, clean_u)
            if prod:
                # Gemini ile sadece bu gerçek ürüne özel 2-3 kelimelik üst başlık ve açıklama üret
                client = genai.Client(api_key=os.environ["GEMINI_API_KEY"])
                prompt = f"""
                Aşağıdaki gerçek mağaza ürünü için SADECE JSON yanıt ver:
                Ürün: {prod['full_title']} | Mağaza: {prod['store']} | Fiyat: {prod['price']}
                {{
                  "headline": "Ürünü anlatan 2 veya 3 kelimelik vurucu başlık (Ör: EVDE YÜRÜYÜŞ FIRSATI, AKILLI TEMİZLİK ZAMANI, KIŞA ÖZEL ŞIKLIK)",
                  "badge": "sepette ekstra indirim veya günün fırsatı",
                  "caption": "Bu ürünü tanıtan akıcı, anlamlı 2 Türkçe cümle ve 5 popüler hashtag (link ekleme)"
                }}
                """
                try:
                    res = client.models.generate_content(model="gemini-2.5-flash", contents=prompt)
                    data = json.loads(res.text.strip().replace("```json", "").replace("```", "").strip())
                    prod["headline"] = data.get("headline", "GÜNÜN ÖZEL FIRSATI")
                    prod["badge"] = data.get("badge", "günün fırsatı")
                    prod["caption"] = data.get("caption", f"🔥 {prod['full_title']} şimdi {prod['store']} mağazasında {prod['price']} fiyatıyla! İncelemek için hikayemizdeki linke tıkla.\n\n#indirim #fırsat #kampanya #kup10indirim")
                except Exception:
                    prod["headline"] = "GÜNÜN ÖZEL FIRSATI"
                    prod["badge"] = "günün fırsatı"
                    prod["caption"] = f"🔥 {prod['full_title']} şimdi {prod['store']} mağazasında {prod['price']} fiyatıyla! İncelemek için hikayemizdeki linke tıkla.\n\n#indirim #fırsat #kampanya #kup10indirim"
                return prod
    return None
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

    # Üst rozetler
    draw.rounded_rectangle([65, 65, 395, 145], radius=40, fill=(214, 72, 24))
    draw.text((230, 105), "kup10 indirim", fill=(255, 255, 255), font=fpill, anchor="mm")
    draw.rounded_rectangle([740, 65, 1015, 145], radius=40, fill=(255, 255, 255))
    draw.text((877, 105), product["store"], fill=(242, 101, 34), font=fpill, anchor="mm")

    # Ürüne özel 2-3 kelimelik başlık
    h_words = product["headline"].upper().split()
    if len(h_words) <= 3:
        draw.text((W // 2, 265), " ".join(h_words), fill=(255, 255, 255), font=fhead, anchor="mm")
    else:
        mid = len(h_words) // 2
        draw.text((W // 2, 230), " ".join(h_words[:mid]), fill=(255, 255, 255), font=fhead, anchor="mm")
        draw.text((W // 2, 300), " ".join(h_words[mid:]), fill=(255, 255, 255), font=fhead, anchor="mm")

    # Beyaz ürün kartı
    draw.rounded_rectangle([65, 390, W - 65, 1365], radius=55, fill=(255, 255, 255))
    draw.rounded_rectangle([180, 435, W - 180, 945], radius=30, fill=(255, 255, 255), outline=(235, 235, 238), width=3)

    # Doğrudan ürün sayfasından çekilen gerçek kapak fotoğrafını ortala
    prod_img = product["pil_img"]
    prod_img.thumbnail((680, 480), Image.Resampling.LANCZOS)
    bg.paste(prod_img, ((W - prod_img.width) // 2, 435 + (510 - prod_img.height) // 2))

    # Kapak görselinin hemen altında sitedeki ürün açıklaması (2 satır)
    clean_title = product["full_title"][:68]
    words = clean_title.split()
    line1 = " ".join(words[:4])
    line2 = " ".join(words[4:9])
    draw.text((W // 2, 1005), line1, fill=(30, 30, 35), font=ftitle, anchor="mm")
    if line2:
        draw.text((W // 2, 1058), line2, fill=(30, 30, 35), font=ftitle, anchor="mm")

    # Onun da altında ürünün sitedeki gerçek fiyatı
    draw.text((W // 2, 1170), product["price"], fill=(232, 68, 42), font=fprice, anchor="mm")

    # Alt turuncu hap rozet
    draw.rounded_rectangle([250, 1250, W - 250, 1315], radius=32, fill=(253, 237, 232))
    draw.text((W // 2, 1282), product["badge"], fill=(216, 67, 21), font=fpill, anchor="mm")

    # "ÜRÜNÜ İNCELE" butonu
    draw.rounded_rectangle([300, 1425, W - 300, 1530], radius=52, fill=(32, 24, 24))
    draw.text((W // 2, 1477), "ÜRÜNÜ İNCELE", fill=(255, 255, 255), font=fbtn, anchor="mm")

    # En altta #tanıtım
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
    chosen = get_verified_store_product(history)
    if not chosen:
        print("Bu turda doğrulanmış ürün sayfası bulunamadı, sonraki saat tekrar denenecek.")
        return
    print("Doğrulanan gerçek ürün:", chosen["store"], "-", chosen["full_title"], "-", chosen["price"], "-", chosen["link"])
    s_path, r_path = create_media(chosen)
    s_url, r_url = upload_both_assets(s_path, r_path, int(time.time()))

    ig_id, token = os.environ["IG_USER_ID"].strip(), os.environ["IG_ACCESS_TOKEN"].strip()
    fb_host = "graph." + "facebook.com"
    base = f"https://{fb_host}/v21.0/{ig_id}"

    # 1. HİKAYE PAYLAŞIMI: Doğrudan ürünün kendi URL'si ile
    story_published = False
    sid = os.environ.get("IG_SESSIONID", "").strip()
    if sid:
        try:
            from instagrapi import Client
            from instagrapi.types import StoryLink
            cl = Client()
            cl.login_by_sessionid(sid)
            cl.photo_upload_to_story(s_path, links=[StoryLink(webUri=chosen["link"], x=0.5, y=0.76, width=0.45, height=0.07)])
            print("Doğrudan ürün kapak görseli ve linki ile hikaye paylaşıldı!")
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
        for _ in range(12):
            time.sleep(5)
            st = requests.get(f"https://{fb_host}/v21.0/{r_reel['id']}", params={"fields": "status_code", "access_token": token}, timeout=20).json()
            if st.get("status_code") == "FINISHED": break
        pub = requests.post(f"{base}/media_publish", data={"creation_id": r_reel["id"], "access_token": token}, timeout=30).json()
        if "id" in pub:
            history.append(chosen["link"])
            save_history(history)
            print("Reels başarıyla yayınlandı!")

if __name__ == "__main__":
    main()
