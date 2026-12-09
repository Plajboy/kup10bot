import os, re, html, json, time, random, subprocess, requests
from io import BytesIO
from PIL import Image, ImageDraw, ImageFont
import imageio_ffmpeg
from google import genai

HISTORY_FILE = "history.json"

PRODUCT_TOPICS = [
    "erkek mont", "kadın çanta", "yürüyüş bandı", "robot süpürge",
    "kahve makinesi", "airfryer fritöz", "kablosuz kulaklık", "akıllı saat",
    "dikey süpürge", "spor ayakkabı", "kadın bot", "erkek parfüm",
    "saç kurutma makinesi", "blender seti", "çamaşır deterjanı", "oto süpürge"
]

def load_history():
    return json.load(open(HISTORY_FILE, "r", encoding="utf-8")) if os.path.exists(HISTORY_FILE) else []

def save_history(h):
    json.dump(h[-500:], open(HISTORY_FILE, "w", encoding="utf-8"), ensure_ascii=False, indent=2)

def detect_store(url):
    if "trendyol.com" in url: return "Trendyol"
    if "hepsiburada.com" in url: return "Hepsiburada"
    if "amazon.com.tr" in url: return "Amazon TR"
    if "n11.com" in url: return "n11"
    if "pazarama.com" in url: return "Pazarama"
    return "Fırsat"

def fetch_verified_single_product(url):
    r_host = "r." + "jina.ai"
    headers = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"}
    try:
        res = requests.get(f"https://{r_host}/{url}", headers={"X-Return-Format": "html"}, timeout=25)
        raw = html.unescape(res.text)

        # 1. Ürünün kendi resmi kapak fotoğrafı (og:image)
        img_m = re.search(r'property=["\']og:image["\'][^>]*content=["\'](https://[^"\']+)["\']', raw) or \
                re.search(r'content=["\'](https://[^"\']+)["\'][^>]*property=["\']og:image["\']', raw)
        if not img_m:
            return None
        cover_url = img_m.group(1)

        # 2. Ürünün kendi resmi başlığı (og:title)
        title_m = re.search(r'property=["\']og:title["\'][^>]*content=["\']([^"\']+)["\']', raw) or \
                  re.search(r'content=["\']([^"\']+)["\'][^>]*property=["\']og:title["\']', raw)
        if not title_m:
            return None
        title = re.sub(r'\s*[-|]\s*(Trendyol|Hepsiburada|Amazon\.com\.tr|n11|Pazarama).*$', '', title_m.group(1), flags=re.I).strip()
        if len(title) < 6 or "aradığınız" in title.lower() or "bulunamadı" in title.lower():
            return None

        # 3. Ürünün kendi gerçek satış fiyatı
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

        # Kapak fotoğrafını indir ve boyutunu doğrula
        ir = requests.get(cover_url, headers=headers, timeout=15)
        pil_img = Image.open(BytesIO(ir.content)).convert("RGB")
        if pil_img.width < 150 or pil_img.height < 150:
            return None

        return {
            "store": detect_store(url),
            "full_title": title,
            "price": price_str,
            "url": url,
            "pil_img": pil_img
        }
    except Exception:
        return None

def find_real_product(history):
    headers = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"}
    # Sadece tekil ürün sayfası URL kalıpları (-p-, -pm-, /dp/, /urun/)
    single_url_regex = r'https?://(?:www\.)?(?:trendyol\.com/[^"\'\s<>]+-p-\d+|hepsiburada\.com/[^"\'\s<>]+-pm-[A-Z0-9]+|amazon\.com\.tr/[^"\'\s<>]+/dp/[A-Z0-9]{10}|n11\.com/urun/[^"\'\s<>]+|pazarama\.com/[^"\'\s<>]+-p-[A-Z0-9]+)'

    # 1. Google / Bing / DuckDuckGo üzerinden doğrudan tekil ürün sayfalarını bul
    for topic in random.sample(PRODUCT_TOPICS, 5):
        print("Tekil ürün aranıyor:", topic)
        urls = []
        for dom in ["trendyol.com", "hepsiburada.com", "amazon.com.tr", "n11.com", "pazarama.com"]:
            try:
                q = f"site:{dom} {topic}"
                r = requests.get("https://bing.com", params={"q": q, "cc": "TR", "setlang": "tr"}, headers=headers, timeout=12)
                urls += re.findall(single_url_regex, html.unescape(r.text))
            except Exception:
                pass
            if len(urls) >= 3:
                break

        if not urls:
            try:
                r2 = requests.post("https://duckduckgo.com", data={"q": f"trendyol hepsiburada amazon n11 pazarama {topic}"}, headers=headers, timeout=12)
                urls += re.findall(single_url_regex, requests.utils.unquote(r2.text))
            except Exception:
                pass

        for raw_u in list(dict.fromkeys(urls)):
            clean_u = raw_u.split("?")[0].split("#")[0]
            if clean_u in history:
                continue
            prod = fetch_verified_single_product(clean_u)
            if prod:
                # Gemini ile ürüne özel 2-3 kelimelik başlık ve Reels öne çıkaran hashtag'ler üret
                client = genai.Client(api_key=os.environ["GEMINI_API_KEY"])
                prompt = f"""
                Tekil Ürün: {prod['full_title']} | Mağaza: {prod['store']} | Fiyat: {prod['price']}
                SADECE JSON dön:
                {{
                  "headline": "Ürünü anlatan 2 veya 3 kelimelik vurucu Türkçe başlık (Ör: EVDE YÜRÜYÜŞ FIRSATI)",
                  "badge": "sepette ekstra indirim",
                  "caption": "Bu tekil ürünü tanıtan akıcı, ilgi çekici 2 Türkçe cümle (link ekleme)",
                  "hashtags": "#indirim #fırsat #kampanya #keşfet #alisveris #ürünönerisi #{prod['store'].lower().replace(' ', '')} + ürüne özel 7 yüksek erişimli Türkçe hashtag"
                }}
                """
                try:
                    res = client.models.generate_content(model="gemini-2.5-flash", contents=prompt)
                    data = json.loads(res.text.strip().replace("```json", "").replace("```", "").strip())
                    prod["headline"] = data.get("headline", "GÜNÜN FIRSAT ÜRÜNÜ")
                    prod["badge"] = data.get("badge", "günün fırsatı")
                    prod["caption"] = data.get("caption", f"🔥 {prod['full_title']} şimdi {prod['store']} mağazasında {prod['price']} fiyatıyla!")
                    prod["hashtags"] = data.get("hashtags", "#indirim #fırsat #kampanya #keşfet #alisveris #ürünönerisi #aktüel #fırsatürünleri")
                except Exception:
                    prod["headline"] = "GÜNÜN FIRSAT ÜRÜNÜ"
                    prod["badge"] = "günün fırsatı"
                    prod["caption"] = f"🔥 {prod['full_title']} şimdi {prod['store']} mağazasında {prod['price']} fiyatıyla!"
                    prod["hashtags"] = "#indirim #fırsat #kampanya #keşfet #alisveris #ürünönerisi #aktüel #fırsatürünleri"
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

    # Tekil ürüne özel 2-3 kelimelik başlık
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

    # Sadece bu tekil ürünün kendi kapak görselini ortala
    prod_img = product["pil_img"]
    prod_img.thumbnail((680, 480), Image.Resampling.LANCZOS)
    bg.paste(prod_img, ((W - prod_img.width) // 2, 435 + (510 - prod_img.height) // 2))

    # Kapak görselinin hemen altında ürünün sitedeki açıklaması (2 satır)
    words = product["full_title"][:68].split()
    line1 = " ".join(words[:4])
    line2 = " ".join(words[4:9])
    draw.text((W // 2, 1005), line1, fill=(30, 30, 35), font=ftitle, anchor="mm")
    if line2:
        draw.text((W // 2, 1058), line2, fill=(30, 30, 35), font=ftitle, anchor="mm")

    # Onun da altında ürünün gerçek fiyatı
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
    chosen = find_real_product(history)
    if not chosen:
        print("Tekil ürün sayfası doğrulanamadı.")
        return
    print("Doğrulanan tekil ürün:", chosen["full_title"], "-", chosen["price"], "-", chosen["url"])
    s_path, r_path = create_media(chosen)
    s_url, r_url = upload_both_assets(s_path, r_path, int(time.time()))

    ig_id, token = os.environ["IG_USER_ID"].strip(), os.environ["IG_ACCESS_TOKEN"].strip()
    fb_host = "graph." + "facebook.com"
    base = f"https://{fb_host}/v21.0/{ig_id}"

    # 1. HİKAYE PAYLAŞIMI: Doğrudan tekil ürün satın alma sayfası linki ile
    story_published = False
    sid = os.environ.get("IG_SESSIONID", "").strip()
    if sid:
        try:
            from instagrapi import Client
            from instagrapi.types import StoryLink
            cl = Client()
            cl.login_by_sessionid(sid)
            cl.photo_upload_to_story(s_path, links=[StoryLink(webUri=chosen["url"], x=0.5, y=0.76, width=0.45, height=0.07)])
            print("Tekil ürün linkli hikaye paylaşıldı:", chosen["url"])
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

    # 2. REELS PAYLAŞIMI (Keşfet öne çıkaran hashtag'lerle)
    cap = f"{chosen['caption']}\n\n🔗 Ürün linki hikayede!\n\n{chosen['hashtags']} #tanıtım"
    r_reel = requests.post(f"{base}/media", data={"media_type": "REELS", "video_url": r_url, "caption": cap, "share_to_feed": "true", "access_token": token}, timeout=30).json()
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
            print("Tekil ürün Reels başarıyla yayınlandı!")

if __name__ == "__main__":
    main()
