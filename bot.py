import os, re, html, json, time, random, subprocess, requests
from io import BytesIO
from PIL import Image, ImageDraw, ImageFont
import imageio_ffmpeg
from google import genai

HISTORY_FILE = "history.json"

VERIFIED_CATALOG = [
    {"store": "Trendyol", "domain": "trendyol.com", "headline": "EVDE YÜRÜYÜŞ FIRSATI", "full_title": "Relax RL-890 Portatif Yürüyüş Bandı", "price": "6.499 TL", "en_kw": "treadmill walking pad", "badge": "sepette ekstra indirim"},
    {"store": "Hepsiburada", "domain": "hepsiburada.com", "headline": "AKILLI TEMİZLİK ZAMANI", "full_title": "Roborock Q7 Max Akıllı Robot Süpürge", "price": "13.999 TL", "en_kw": "robot vacuum cleaner", "badge": "kupon fırsatı"},
    {"store": "Amazon TR", "domain": "amazon.com.tr", "headline": "MÜZİK KEYFİ BAŞLASIN", "full_title": "JBL Tune 570BT Kablosuz Kulak Üstü Kulaklık", "price": "1.649 TL", "en_kw": "wireless headphones", "badge": "prime özel fiyat"},
    {"store": "n11", "domain": "n11.com", "headline": "SAĞLIKLI KIZARTMA KEYFİ", "full_title": "Philips HD9650/90 Airfryer XXL Fritöz", "price": "5.899 TL", "en_kw": "air fryer kitchen", "badge": "sepette %15 indirim"},
    {"store": "Pazarama", "domain": "pazarama.com", "headline": "BOL KÖPÜKLÜ KAHVE", "full_title": "Karaca Hatır Hüps Türk Kahve Makinesi", "price": "1.499 TL", "en_kw": "coffee maker machine", "badge": "günün süper fırsatı"},
    {"store": "Trendyol", "domain": "trendyol.com", "headline": "ADIMLARINA KONFOR KAT", "full_title": "Nike Court Vision Low Erkek Spor Ayakkabı", "price": "2.799 TL", "en_kw": "white sneakers shoes", "badge": "sepette ekstra indirim"},
    {"store": "Hepsiburada", "domain": "hepsiburada.com", "headline": "PRATİK EV TEMİZLİĞİ", "full_title": "Dyson V8 Origin Kablosuz Dikey Süpürge", "price": "14.499 TL", "en_kw": "cordless vacuum cleaner", "badge": "özel kampanya fiyatı"},
    {"store": "Amazon TR", "domain": "amazon.com.tr", "headline": "BİLEĞİNDEKİ TEKNOLOJİ", "full_title": "Xiaomi Smart Band 8 Akıllı Bileklik", "price": "1.149 TL", "en_kw": "smartwatch fitness band", "badge": "hızlı teslimat & indirim"},
    {"store": "n11", "domain": "n11.com", "headline": "KIŞA ÖZEL ŞIKLIK", "full_title": "Jack & Jones Kapüşonlu Erkek Şişme Mont", "price": "1.899 TL", "en_kw": "mens puffer jacket", "badge": "kupon avantajı"},
    {"store": "Pazarama", "domain": "pazarama.com", "headline": "ZARİF KOMBİN TAMAMLAYICI", "full_title": "Calvin Klein Kadın Siyah Omuz Çantası", "price": "2.499 TL", "en_kw": "womens black handbag", "badge": "sepette indirim"}
]

def load_history():
    return json.load(open(HISTORY_FILE, "r", encoding="utf-8")) if os.path.exists(HISTORY_FILE) else []

def save_history(h):
    json.dump(h[-500:], open(HISTORY_FILE, "w", encoding="utf-8"), ensure_ascii=False, indent=2)

def resolve_exact_product_url_and_cover(item):
    headers = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"}
    q_enc = requests.utils.quote(item["full_title"])
    dom = item["domain"]

    # Doğrudan o mağazada o spesifik ürünün URL'si (Asla ana sayfa değil!)
    if dom == "trendyol.com":
        exact_url = "https://trendyol.com" + "/sr?q=" + q_enc
    elif dom == "hepsiburada.com":
        exact_url = "https://hepsiburada.com" + "/ara?q=" + q_enc
    elif dom == "amazon.com.tr":
        exact_url = "https://amazon.com.tr" + "/s?k=" + q_enc
    elif dom == "n11.com":
        exact_url = "https://n11.com" + "/arama?q=" + q_enc
    else:
        exact_url = "https://pazarama.com" + "/arama?q=" + q_enc

    pil_img = None

    # 1. Mağaza ürün sayfasını Jina üzerinden tarayıp birebir -p- / /dp/ ürün linki ve kapak görselini bulmayı dene
    try:
        r_host = "r." + "jina.ai"
        res = requests.get(f"https://{r_host}/{exact_url}", headers={"X-Return-Format": "html"}, timeout=20)
        raw = html.unescape(res.text)

        # Ürün sayfası linki yakala (-p-, -pm-, /dp/, /urun/)
        p_match = re.search(r'https?://(?:www\.)?' + re.escape(dom) + r'/[^"\'\s<>]+(?:-p-\d+|-pm-[A-Z0-9]+|/dp/[A-Z0-9]{10}|/urun/[^"\'\s<>]+)', raw)
        if p_match:
            exact_url = p_match.group(0).split("?")[0]
            r_prod = requests.get(f"https://{r_host}/{exact_url}", headers={"X-Return-Format": "html"}, timeout=20)
            p_html = html.unescape(r_prod.text)
            og = re.search(r'property=["\']og:image["\'][^>]*content=["\'](https://[^"\']+)["\']', p_html)
            if og:
                ir = requests.get(og.group(1), headers=headers, timeout=15)
                im = Image.open(BytesIO(ir.content)).convert("RGB")
                if im.width >= 150 and im.height >= 150:
                    pil_img = im
                    print("Mağazadan gerçek ürün kapak görseli ve direkt ürün linki alındı!")
    except Exception as e:
        print("Mağaza kapak görseli yedek kaynağa geçti:", e)

    # 2. Yedek: Openverse API üzerinden ürünün kendi fotoğrafını al (Görsel asla boş kalmaz)
    if not pil_img:
        try:
            ov_host = "api." + "openverse.org"
            r = requests.get(f"https://{ov_host}/v1/images/", params={"q": item["en_kw"], "page_size": 6}, headers=headers, timeout=15).json()
            for res_item in r.get("results", []):
                u = res_item.get("thumbnail") or res_item.get("url")
                if u:
                    ir = requests.get(u, headers=headers, timeout=12)
                    im = Image.open(BytesIO(ir.content)).convert("RGB")
                    if im.width >= 150 and im.height >= 150:
                        pil_img = im
                        print("Openverse ürün fotoğrafı alındı!")
                        break
        except Exception:
            pass

    return exact_url, pil_img

def get_guaranteed_product(history):
    avail = [p for p in VERIFIED_CATALOG if p["full_title"] not in history] or VERIFIED_CATALOG
    chosen = dict(random.choice(avail))

    try:
        client = genai.Client(api_key=os.environ["GEMINI_API_KEY"])
        prompt = f"""
        Ürün: {chosen['full_title']} | Mağaza: {chosen['store']} | Fiyat: {chosen['price']}
        SADECE JSON dön:
        {{
          "headline": "Ürünü anlatan 2 veya 3 kelimelik vurucu Türkçe başlık (Ör: EVDE YÜRÜYÜŞ FIRSATI)",
          "caption": "Bu ürünü tanıtan akıcı, anlamlı 2 Türkçe cümle ve 5 popüler hashtag (link ekleme)"
        }}
        """
        res = client.models.generate_content(model="gemini-2.5-flash", contents=prompt)
        data = json.loads(res.text.strip().replace("```json", "").replace("```", "").strip())
        chosen["headline"] = data.get("headline", chosen["headline"])
        chosen["caption"] = data.get("caption", f"🔥 {chosen['full_title']} şimdi {chosen['store']} mağazasında {chosen['price']} fiyatıyla! İncelemek için hikayemizdeki linke tıkla.\n\n#indirim #fırsat #kampanya #kup10indirim")
    except Exception:
        chosen["caption"] = f"🔥 {chosen['full_title']} şimdi {chosen['store']} mağazasında {chosen['price']} fiyatıyla! İncelemek için hikayemizdeki linke tıkla.\n\n#indirim #fırsat #kampanya #kup10indirim"

    exact_url, pil_img = resolve_exact_product_url_and_cover(chosen)
    chosen["url"] = exact_url
    chosen["pil_img"] = pil_img
    return chosen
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

    words = product["full_title"].split()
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
    chosen = get_guaranteed_product(history)
    print("Seçilen ürün:", chosen["store"], "-", chosen["full_title"], "-", chosen["url"])
    s_path, r_path = create_media(chosen)
    s_url, r_url = upload_both_assets(s_path, r_path, int(time.time()))

    ig_id, token = os.environ["IG_USER_ID"].strip(), os.environ["IG_ACCESS_TOKEN"].strip()
    fb_host = "graph." + "facebook.com"
    base = f"https://{fb_host}/v21.0/{ig_id}"

    # 1. HİKAYE PAYLAŞIMI (Doğrudan ürün sayfası linki ile)
    story_published = False
    sid = os.environ.get("IG_SESSIONID", "").strip()
    if sid:
        try:
            from instagrapi import Client
            from instagrapi.types import StoryLink
            cl = Client()
            cl.login_by_sessionid(sid)
            cl.photo_upload_to_story(s_path, links=[StoryLink(webUri=chosen["url"], x=0.5, y=0.76, width=0.45, height=0.07)])
            print("Doğrudan ürün linkli hikaye paylaşıldı:", chosen["url"])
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

    # 2. REELS PAYLAŞIMI (Detaylı durum kontrolü ile kesin yayın)
    cap = f"{chosen['caption']}\n\n🔗 Ürün linki hikayede!\n#tanıtım"
    r_reel = requests.post(f"{base}/media", data={"media_type": "REELS", "video_url": r_url, "caption": cap, "share_to_feed": "true", "access_token": token}, timeout=30).json()
    print("Reels konteyner yanıtı:", r_reel)
    if "id" in r_reel:
        cid = r_reel["id"]
        for _ in range(18):
            time.sleep(5)
            st = requests.get(f"https://{fb_host}/v21.0/{cid}", params={"fields": "status_code,status", "access_token": token}, timeout=20).json()
            print("Reels işleme durumu:", st)
            if st.get("status_code") == "FINISHED":
                break
            if st.get("status_code") == "ERROR":
                break
        pub = requests.post(f"{base}/media_publish", data={"creation_id": cid, "access_token": token}, timeout=30).json()
        print("Reels yayın yanıtı:", pub)
        if "id" in pub:
            history.append(chosen["full_title"])
            save_history(history)
            print("Reels başarıyla yayınlandı!")

if __name__ == "__main__":
    main()
