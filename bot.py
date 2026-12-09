import os, re, html, json, time, random, subprocess, requests
from io import BytesIO
from PIL import Image, ImageDraw, ImageFont
import imageio_ffmpeg
from google import genai

HISTORY_FILE = "history.json"
STORES = [
    {"name": "Trendyol", "domain": "trendyol.com", "q": "Trendyol indirim kupon kodu fırsat"},
    {"name": "Hepsiburada", "domain": "hepsiburada.com", "q": "Hepsiburada indirim kupon kampanya"},
    {"name": "Amazon TR", "domain": "amazon.com.tr", "q": "Amazon Türkiye indirim fırsat"},
    {"name": "n11", "domain": "n11.com", "q": "n11 indirim kupon kampanya"},
    {"name": "Pazarama", "domain": "pazarama.com", "q": "Pazarama indirim kupon fırsat"}
]

def load_history():
    return json.load(open(HISTORY_FILE, "r", encoding="utf-8")) if os.path.exists(HISTORY_FILE) else []

def save_history(h):
    json.dump(h[-500:], open(HISTORY_FILE, "w", encoding="utf-8"), ensure_ascii=False, indent=2)

def fetch_product_image(english_keyword):
    headers = {"User-Agent": "Kup10IndirimBot/1.0 (https://instagram.com)"}
    api_host = "commons." + "wikimedia.org"
    try:
        params = {
            "action": "query",
            "generator": "search",
            "gsrsearch": f"filetype:bitmap {english_keyword}",
            "gsrnamespace": "6",
            "gsrlimit": "6",
            "prop": "imageinfo",
            "iiprop": "url",
            "iiurlwidth": "800",
            "format": "json"
        }
        res = requests.get(f"https://{api_host}/w/api.php", params=params, headers=headers, timeout=15).json()
        pages = list(res.get("query", {}).get("pages", {}).values())
        random.shuffle(pages)
        for p in pages:
            info = p.get("imageinfo", [{}])[0]
            img_u = info.get("thumburl") or info.get("url", "")
            if img_u and any(img_u.lower().endswith(ext) for ext in [".jpg", ".jpeg", ".png"]):
                ir = requests.get(img_u, headers=headers, timeout=15)
                img = Image.open(BytesIO(ir.content)).convert("RGB")
                if img.width >= 200 and img.height >= 200:
                    return img
    except Exception as e:
        print("Görsel arama uyarısı:", e)
    return None

def scrape_real_store_products():
    products, seen = [], set()
    headers = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"}
    g_host = "news." + "google.com"

    for store in random.sample(STORES, 3):
        try:
            q = requests.utils.quote(store["q"])
            resp = requests.get(f"https://{g_host}/rss/search?q={q}&hl=tr&gl=TR&ceid=TR:tr", headers=headers, timeout=25)
            for item in re.findall(r'<item>(.*?)</item>', resp.text, re.DOTALL)[:10]:
                tm = re.search(r'<title>(?:<!\[CDATA\[)?(.*?)(?:\]\]>)?</title>', item, re.DOTALL)
                lm = re.search(r'<link>(?:<!\[CDATA\[)?(.*?)(?:\]\]>)?</link>', item, re.DOTALL)
                if not (tm and lm): continue
                raw_title = html.unescape(tm.group(1)).split(" - ")[0].strip()
                link = lm.group(1).strip()
                if link in seen or len(raw_title) < 10: continue
                seen.add(link)
                prices = re.findall(r'(\d[\d\.,]*\s*TL)', raw_title)
                products.append({
                    "store": store["name"],
                    "store_url": f"https://www.{store['domain']}",
                    "title": raw_title,
                    "link": link,
                    "price": prices[0] if prices else "SÜPER FIRSAT"
                })
        except Exception as e:
            print(f"{store['name']} tarama atlandı: {e}")

    print(f"5 mağazadan hazırlanan fırsat sayısı: {len(products)}")
    return products
def select_best_product(products, history):
    avail = [p for p in products if p["link"] not in history] or products
    if not avail: return None
    client = genai.Client(api_key=os.environ["GEMINI_API_KEY"])
    prompt = f"""
    Aşağıdaki listeden alışveriş ve indirimle en ilgili 1 fırsatı seç. Haber başlığı gibi anlamsız cümleler kurma; doğrudan kullanıcıya hitap eden temiz, çekici bir Türkçe kampanya kartı hazırla ve SADECE şu JSON formatında yanıt ver:
    {{
      "index": 0,
      "headline": "ÇOK SATANLARDA\\nDEV İNDİRİM",
      "short_title": "Temiz ve anlaşılır ürün/kategori adı (en fazla 40 karakter)",
      "english_keyword": "ürünü temsil eden 2 kelimelik İngilizce arama kelimesi (ör: wireless headphones, sneaker shoes, coffee machine, smartphone, backpack)",
      "badge": "sepette ekstra indirim",
      "caption": "Alışveriş severlere hitap eden akıcı, anlamlı 2 Türkçe cümle ve 5 popüler hashtag (link yazma)"
    }}
    Liste: {json.dumps(avail[:12], ensure_ascii=False)}
    """
    try:
        res = client.models.generate_content(model="gemini-2.5-flash", contents=prompt)
        data = json.loads(res.text.strip().replace("```json", "").replace("```", "").strip())
        c = avail[int(data["index"])]
        c.update({
            "headline": data.get("headline", "ÇOK SATANLARDA\nDEV İNDİRİM"),
            "short_title": data.get("short_title", f"{c['store']} Özel İndirim Fırsatı")[:42],
            "english_keyword": data.get("english_keyword", "shopping gift box"),
            "badge": data.get("badge", "kupon & sepet indirimi"),
            "caption": data.get("caption", f"🔥 {c['store']} platformunda çok tercih edilen ürünlerde kaçırılmayacak indirim başladı! Fırsatı yakalamak için hikayemizdeki bağlantıya göz atabilirsin.\n\n#indirim #kupon #fırsat #kampanya #kup10indirim")
        })
        return c
    except Exception:
        c = random.choice(avail)
        c.update({
            "headline": "ÇOK SATANLARDA\nDEV İNDİRİM",
            "short_title": f"{c['store']} Seçili Ürünlerde İndirim",
            "english_keyword": "smartphone headphones",
            "badge": "kupon & sepet indirimi",
            "caption": f"🔥 {c['store']} mağazasında çok satan ürünlerde harika indirim ve kupon fırsatları seni bekliyor! Detaylar için hikayemizdeki linke tıkla.\n\n#indirim #kupon #fırsat #kampanya #kup10indirim"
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

    prod_img = fetch_product_image(product["english_keyword"])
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
    products = scrape_real_store_products()
    chosen = select_best_product(products, history)
    if not chosen: return
    print("Seçilen:", chosen["store"], "-", chosen["short_title"])
    s_path, r_path = create_media(chosen)
    s_url, r_url = upload_both_assets(s_path, r_path, int(time.time()))

    ig_id, token = os.environ["IG_USER_ID"].strip(), os.environ["IG_ACCESS_TOKEN"].strip()
    fb_host = "graph." + "facebook.com"
    base = f"https://{fb_host}/v21.0/{ig_id}"

    # 1. HİKAYE PAYLAŞIMI (Önce IG_SESSIONID ile tıklanabilir linkli dener, olmazsa resmi API ile kesin yayınlar)
    story_published = False
    sid = os.environ.get("IG_SESSIONID", "").strip()
    if sid:
        try:
            from instagrapi import Client
            from instagrapi.types import StoryLink
            cl = Client()
            cl.login_by_sessionid(sid)
            cl.photo_upload_to_story(s_path, links=[StoryLink(webUri=chosen["store_url"], x=0.5, y=0.76, width=0.45, height=0.07)])
            print("Tıklanabilir linkli hikaye paylaşıldı!")
            story_published = True
        except Exception as e:
            print("SessionID hikaye atlandı, resmi API ile hikaye atılıyor:", e)

    if not story_published:
        r_st = requests.post(f"{base}/media", data={"image_url": s_url, "media_type": "STORIES", "access_token": token}, timeout=30).json()
        if "id" in r_st:
            for _ in range(8):
                time.sleep(4)
                st = requests.get(f"https://{fb_host}/v21.0/{r_st['id']}", params={"fields": "status_code", "access_token": token}, timeout=20).json()
                if st.get("status_code") == "FINISHED": break
            print("Resmi API Hikaye yayın:", requests.post(f"{base}/media_publish", data={"creation_id": r_st["id"], "access_token": token}, timeout=30).json())

    # 2. REELS PAYLAŞIMI (Linksiz ve anlamlı Türkçe açıklamayla)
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
