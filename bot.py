import os, re, html, json, time, random, subprocess, requests
from io import BytesIO
from PIL import Image, ImageDraw, ImageFont
import imageio_ffmpeg
from google import genai

HISTORY_FILE = "history.json"

CATEGORIES = [
    {"cat": "Spor & Fitness", "en": "treadmill walking pad"},
    {"cat": "Elektronik", "en": "wireless headphones smartwatch"},
    {"cat": "Erkek Giyim", "en": "mens winter jacket sneakers"},
    {"cat": "Kadın Giyim", "en": "womens handbag boots"},
    {"cat": "Ev & Temizlik", "en": "robot vacuum cleaner"},
    {"cat": "Mutfak & Kahve", "en": "espresso coffee machine"},
    {"cat": "Kişisel Bakım", "en": "hair dryer perfume"}
]

TARGET_STORES = [
    {"name": "Trendyol", "domain": "trendyol.com"},
    {"name": "Hepsiburada", "domain": "hepsiburada.com"},
    {"name": "Amazon TR", "domain": "amazon.com.tr"},
    {"name": "n11", "domain": "n11.com"},
    {"name": "Pazarama", "domain": "pazarama.com"}
]

def load_history():
    return json.load(open(HISTORY_FILE, "r", encoding="utf-8")) if os.path.exists(HISTORY_FILE) else []

def save_history(h):
    json.dump(h[-500:], open(HISTORY_FILE, "w", encoding="utf-8"), ensure_ascii=False, indent=2)

def find_direct_product_url(store, product_title):
    headers = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"}
    q_enc = requests.utils.quote(product_title[:50])

    # 1. Doğrudan mağaza içi ürün URL'sini (p-, pm-, /dp/, /urun/) bulmayı dene
    try:
        bing_host = "www." + "bing.com"
        q_site = f"site:{store['domain']} {product_title}"
        r = requests.get(f"https://{bing_host}/search", params={"q": q_site, "cc": "TR"}, headers=headers, timeout=15)
        urls = re.findall(r'href="(https?://(?:www\.)?' + re.escape(store["domain"]) + r'/[^"]+)"', html.unescape(r.text))
        for u in urls:
            clean_u = u.split("?")[0].split("#")[0]
            if any(k in clean_u for k in ["-p-", "-pm-", "/dp/", "/urun/"]):
                print("Doğrudan ürün sayfası linki bulundu:", clean_u)
                return clean_u
    except Exception:
        pass

    # 2. Yedek: Doğrudan o mağazada o spesifik ürünün sonuç sayfası
    dom = store["domain"]
    if dom == "trendyol.com":
        return f"https://{dom}" + "/sr?q=" + q_enc
    if dom == "hepsiburada.com":
        return f"https://{dom}" + "/ara?q=" + q_enc
    if dom == "amazon.com.tr":
        return f"https://{dom}" + "/s?k=" + q_enc
    if dom == "n11.com":
        return f"https://{dom}" + "/arama?q=" + q_enc
    return f"https://{dom}" + "/arama?q=" + q_enc

def fetch_real_product_photo(en_kw):
    headers = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"}

    # 1. Openverse Açık Görsel API
    try:
        ov_host = "api." + "openverse.org"
        r = requests.get(f"https://{ov_host}/v1/images/", params={"q": en_kw, "page_size": 8}, headers=headers, timeout=15).json()
        results = r.get("results", [])
        random.shuffle(results)
        for item in results:
            u = item.get("thumbnail") or item.get("url")
            if u:
                ir = requests.get(u, headers=headers, timeout=12)
                img = Image.open(BytesIO(ir.content)).convert("RGB")
                if img.width >= 150 and img.height >= 150:
                    return img
    except Exception:
        pass

    # 2. Wikimedia Commons
    try:
        wm_host = "commons." + "wikimedia.org"
        params = {
            "action": "query", "generator": "search",
            "gsrsearch": f"filetype:bitmap {en_kw}", "gsrnamespace": "6",
            "gsrlimit": "8", "prop": "imageinfo", "iiprop": "url", "iiurlwidth": "800", "format": "json"
        }
        res = requests.get(f"https://{wm_host}/w/api.php", params=params, headers=headers, timeout=15).json()
        for p in res.get("query", {}).get("pages", {}).values():
            u = p.get("imageinfo", [{}])[0].get("thumburl", "")
            if u and u.lower().endswith((".jpg", ".jpeg", ".png")):
                ir = requests.get(u, headers=headers, timeout=12)
                img = Image.open(BytesIO(ir.content)).convert("RGB")
                if img.width >= 150 and img.height >= 150:
                    return img
    except Exception:
        pass

    return None

def get_best_product(history):
    chosen_cat = random.choice(CATEGORIES)
    chosen_store = random.choice(TARGET_STORES)
    print(f"Kategori: {chosen_cat['cat']} | Mağaza: {chosen_store['name']}")

    client = genai.Client(api_key=os.environ["GEMINI_API_KEY"])
    prompt = f"""
    Türkiye'de {chosen_store['name']} platformunda {chosen_cat['cat']} kategorisinde çok satan, herkesin bildiği gerçek ve popüler 1 ürün öner (Daha önce paylaşılanlar hariç: {json.dumps(history[-25:], ensure_ascii=False)}).
    SADECE şu JSON formatında yanıt ver:
    {{
      "headline": "Ürünü anlatan 2 veya 3 kelimelik özel kısa başlık (ASLA 'ÇOK SATANLARDA DEV İNDİRİM' YAZMA! Örnekler: 'EVDE YÜRÜYÜŞ FIRSATI', 'AKILLI TEMİZLİK ZAMANI', 'KAHVE KEYFİ BAŞLASIN', 'KIŞA ÖZEL ŞIKLIK')",
      "full_title": "Sitedeki gibi Marka + Model + Tam Ürün Açıklaması (Ör: Relax RL-890 Portatif Yürüyüş Bandı veya Roborock Q7 Max Akıllı Robot Süpürge, en fazla 52 karakter)",
      "price": "Gerçekçi güncel indirimli TL fiyatı (Ör: 6.499 TL)",
      "en_kw": "Ürünün kendi 2 kelimelik İngilizce fotoğraf arama terimi (Ör: walking pad treadmill, robot vacuum, espresso machine)",
      "badge": "sepette ekstra indirim",
      "caption": "Bu spesifik ürünü tanıtan akıcı, heyecanlı 2 Türkçe cümle ve 5 popüler hashtag (link ekleme)"
    }}
    """
    try:
        res = client.models.generate_content(model="gemini-2.5-flash", contents=prompt)
        data = json.loads(res.text.strip().replace("```json", "").replace("```", "").strip())
        full_title = data["full_title"]
        direct_url = find_direct_product_url(chosen_store, full_title)
        return {
            "store": chosen_store["name"],
            "headline": data.get("headline", "GÜNÜN ÖZEL FIRSATI"),
            "full_title": full_title,
            "price": data.get("price", "FIRSAT FİYATI"),
            "en_kw": data.get("en_kw", chosen_cat["en"]),
            "badge": data.get("badge", "kupon & sepet indirimi"),
            "caption": data.get("caption", f"🔥 {full_title} şimdi {chosen_store['name']} mağazasında harika fiyatıyla! Fırsatı kaçırmamak için hikayemizdeki linke tıkla.\n\n#indirim #fırsat #kampanya #kup10indirim"),
            "link": direct_url
        }
    except Exception as e:
        print("Gemini yedeğe geçti:", e)
        fallback = "Relax RL-890 Portatif Yürüyüş Bandı"
        return {
            "store": chosen_store["name"], "headline": "EVDE YÜRÜYÜŞ FIRSATI",
            "full_title": fallback, "price": "6.499 TL", "en_kw": "treadmill fitness",
            "badge": "sepette ekstra indirim",
            "caption": f"🔥 {fallback} şimdi {chosen_store['name']} mağazasında harika fiyatıyla! Detaylar için hikayemizdeki linke tıkla.\n\n#indirim #fırsat #kampanya #kup10indirim",
            "link": find_direct_product_url(chosen_store, fallback)
        }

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
        ftitle = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", 40)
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

    # Ürüne özel kısa başlık (Ör: EVDE YÜRÜYÜŞ FIRSATI)
    h_words = product["headline"].upper().split()
    if len(h_words) <= 3:
        draw.text((W // 2, 265), " ".join(h_words), fill=(255, 255, 255), font=fhead, anchor="mm")
    else:
        mid = len(h_words) // 2
        draw.text((W // 2, 230), " ".join(h_words[:mid]), fill=(255, 255, 255), font=fhead, anchor="mm")
        draw.text((W // 2, 300), " ".join(h_words[mid:]), fill=(255, 255, 255), font=fhead, anchor="mm")

    # Beyaz ürün kartı
    draw.rounded_rectangle([65, 390, W - 65, 1355], radius=55, fill=(255, 255, 255))
    draw.rounded_rectangle([180, 440, W - 180, 945], radius=30, fill=(244, 244, 246))

    prod_img = fetch_real_product_photo(product["en_kw"])
    if prod_img:
        prod_img.thumbnail((680, 480), Image.Resampling.LANCZOS)
        bg.paste(prod_img, ((W - prod_img.width) // 2, 440 + (505 - prod_img.height) // 2))
    else:
        draw.text((W // 2, 690), product["store"].upper(), fill=(230, 75, 45), font=fprice, anchor="mm")

    # Görselin hemen altında ürünün sitedeki tam açıklaması (2 satır)
    words = product["full_title"].split()
    line1 = " ".join(words[:4])
    line2 = " ".join(words[4:9])
    draw.text((W // 2, 1005), line1, fill=(30, 30, 35), font=ftitle, anchor="mm")
    if line2:
        draw.text((W // 2, 1058), line2, fill=(30, 30, 35), font=ftitle, anchor="mm")

    # Onun da altında fiyatı
    draw.text((W // 2, 1165), product["price"], fill=(232, 68, 42), font=fprice, anchor="mm")

    # Alt turuncu hap rozet
    draw.rounded_rectangle([250, 1245, W - 250, 1310], radius=32, fill=(253, 237, 232))
    draw.text((W // 2, 1277), product["badge"], fill=(216, 67, 21), font=fpill, anchor="mm")

    # "ÜRÜNÜ İNCELE" butonu
    draw.rounded_rectangle([300, 1415, W - 300, 1520], radius=52, fill=(32, 24, 24))
    draw.text((W // 2, 1467), "ÜRÜNÜ İNCELE", fill=(255, 255, 255), font=fbtn, anchor="mm")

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
    chosen = get_best_product(history)
    print("Seçilen ürün:", chosen["store"], "-", chosen["full_title"], "-", chosen["price"])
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
            cl.photo_upload_to_story(s_path, links=[StoryLink(webUri=chosen["link"], x=0.5, y=0.76, width=0.45, height=0.07)])
            print("Doğrudan ürün linkli hikaye paylaşıldı:", chosen["link"])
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
            history.append(chosen["full_title"])
            save_history(history)
            print("Reels başarıyla yayınlandı!")

if __name__ == "__main__":
    main()

