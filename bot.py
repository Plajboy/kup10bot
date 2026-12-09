import os, re, html, json, time, random, subprocess, requests
from PIL import Image, ImageDraw, ImageFont
import imageio_ffmpeg
from google import genai

HISTORY_FILE = "history.json"

STORES = [
    {"name": "Trendyol", "query": "Trendyol çok satanlar indirim kupon kodu TL"},
    {"name": "Amazon TR", "query": "Amazon Türkiye çok satanlar indirim fırsatı TL"},
    {"name": "Hepsiburada", "query": "Hepsiburada çok satanlar sepette indirim kupon TL"},
    {"name": "n11", "query": "n11 çok satanlar indirim kupon kodu TL"},
    {"name": "Pazarama", "query": "Pazarama indirim kupon kodu fırsatı TL"}
]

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

    selected_stores = random.sample(STORES, 3)
    g_host = "news." + "google.com"

    for store in selected_stores:
        try:
            q = requests.utils.quote(store["query"])
            rss_url = f"https://{g_host}/rss/search?q={q}&hl=tr&gl=TR&ceid=TR:tr"
            resp = requests.get(rss_url, headers=headers, timeout=25)
            items = re.findall(r'<item>(.*?)</item>', resp.text, re.DOTALL)

            for item in items[:10]:
                title_m = re.search(r'<title>(?:<!\[CDATA\[)?(.*?)(?:\]\]>)?</title>', item, re.DOTALL)
                link_m = re.search(r'<link>(?:<!\[CDATA\[)?(.*?)(?:\]\]>)?</link>', item, re.DOTALL)
                if not (title_m and link_m): continue

                raw_title = html.unescape(title_m.group(1)).split(" - ")[0].strip()
                link = link_m.group(1).strip()
                if link in seen or len(raw_title) < 10: continue
                seen.add(link)

                prices = re.findall(r'(\d[\d\.,]*\s*TL)', raw_title)
                price = prices[0] if prices else "GÜNÜN FIRSATI"
                old_price = prices[1] if len(prices) > 1 else ""

                products.append({
                    "store": store["name"],
                    "title": raw_title,
                    "link": link,
                    "price": price,
                    "old_price": old_price
                })
                if len(products) >= 12:
                    break
        except Exception as e:
            print(f"{store['name']} tarama atlandı: {e}")

    print(f"Hazırlanan fırsat sayısı: {len(products)}")
    return products

def select_best_product(products, history):
    available = [p for p in products if p["link"] not in history]
    if not available: available = products
    if not available: return None

    client = genai.Client(api_key=os.environ["GEMINI_API_KEY"])
    prompt = f"""
    Aşağıdaki listeden kullanıcıların en çok tercih ettiği, yüksek indirimli veya kupon kodu avantajı sunan 1 fırsatı seç ve SADECE şu JSON formatında yanıt ver:
    {{
      "index": 0,
      "headline": "ÜST BÜYÜK MANŞET (EN FAZLA 2 SATIR, BÜYÜK HARF, ÖR: ÇOK SATANLARDA\\nDEV İNDİRİM)",
      "short_title": "Ürün veya kampanya kısa adı (en fazla 45 karakter)",
      "badge": "kupon fırsatı veya sepette ekstra indirim",
      "caption": "Reels için dikkat çekici 2 cümlelik açıklama ve 5 Türkçe hashtag (link ekleme)"
    }}
    Liste: {json.dumps(available, ensure_ascii=False)}
    """
    try:
        res = client.models.generate_content(model="gemini-2.5-flash", contents=prompt)
        data = json.loads(res.text.strip().replace("```json", "").replace("```", "").strip())
        chosen = available[int(data["index"])]
        chosen["headline"] = data.get("headline", "ÇOK SATANLARDA\nDEV İNDİRİM")
        chosen["short_title"] = data.get("short_title", chosen["title"][:45])
        chosen["badge"] = data.get("badge", "kupon & sepet indirimi")
        chosen["caption"] = data.get("caption", f"🔥 {chosen['title']}\n\n#indirim #kupon #fırsat #kup10indirim")
        return chosen
    except Exception:
        chosen = random.choice(available)
        chosen["headline"] = "ÇOK SATANLARDA\nDEV İNDİRİM"
        chosen["short_title"] = chosen["title"][:45]
        chosen["badge"] = "kupon & sepet indirimi"
        chosen["caption"] = f"🔥 {chosen['title']}\n\n#indirim #kupon #fırsat #kup10indirim"
        return chosen

def create_gradient_bg(W, H):
    base = Image.new("RGB", (W, H), (255, 138, 30))
    top_color = (255, 148, 26)
    mid_color = (252, 82, 48)
    bot_color = (229, 36, 53)
    draw = ImageDraw.Draw(base)
    for y in range(H):
        if y < H // 2:
            ratio = y / (H / 2)
            r = int(top_color[0] + (mid_color[0] - top_color[0]) * ratio)
            g = int(top_color[1] + (mid_color[1] - top_color[1]) * ratio)
            b = int(top_color[2] + (mid_color[2] - top_color[2]) * ratio)
        else:
            ratio = (y - H / 2) / (H / 2)
            r = int(mid_color[0] + (bot_color[0] - mid_color[0]) * ratio)
            g = int(mid_color[1] + (bot_color[1] - mid_color[1]) * ratio)
            b = int(mid_color[2] + (bot_color[2] - mid_color[2]) * ratio)
        draw.line([(0, y), (W, y)], fill=(r, g, b))
    return base

def create_media(product):
    W, H = 1080, 1920
    bg = create_gradient_bg(W, H)
    draw = ImageDraw.Draw(bg)

    try:
        f_pill = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", 34)
        f_head = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", 62)
        f_title = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", 44)
        f_price = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", 72)
        f_badge = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", 34)
        f_btn = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", 40)
        f_tag = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", 36)
    except Exception:
        f_pill = f_head = f_title = f_price = f_badge = f_btn = f_tag = ImageFont.load_default()

    # Sol üst "kup10 indirim" rozeti
    draw.rounded_rectangle([65, 65, 395, 145], radius=40, fill=(214, 72, 24))
    draw.text((230, 105), "kup10 indirim", fill=(255, 255, 255), font=f_pill, anchor="mm")

    # Sağ üst mağaza rozeti
    draw.rounded_rectangle([740, 65, 1015, 145], radius=40, fill=(255, 255, 255))
    draw.text((877, 105), product["store"], fill=(242, 101, 34), font=f_pill, anchor="mm")

    # Üst manşet yazısı
    head_lines = product["headline"].split("\n")
    hy = 235
    for line in head_lines[:2]:
        draw.text((W // 2, hy), line.upper(), fill=(255, 255, 255), font=f_head, anchor="mm")
        hy += 75

    # Ortadaki yuvarlatılmış beyaz ana kart
    draw.rounded_rectangle([65, 390, W - 65, 1340], radius=55, fill=(255, 255, 255))

    # Kart içi ürün/kampanya görsel alanı
    draw.rounded_rectangle([180, 445, W - 180, 960], radius=30, fill=(244, 244, 246))
    draw.text((W // 2, 700), product["store"].upper(), fill=(230, 75, 45), font=f_price, anchor="mm")

    # Ürün başlığı (2 satır)
    words = product["short_title"].split()
    t1 = " ".join(words[:4])
    t2 = " ".join(words[4:8])
    draw.text((W // 2, 1020), t1, fill=(30, 30, 35), font=f_title, anchor="mm")
    if t2:
        draw.text((W // 2, 1075), t2, fill=(30, 30, 35), font=f_title, anchor="mm")

    # Fiyat alanı
    draw.text((W // 2, 1170), product["price"], fill=(232, 68, 42), font=f_price, anchor="mm")

    # Alt turuncu-krem hap rozet
    draw.rounded_rectangle([250, 1235, W - 250, 1300], radius=32, fill=(253, 237, 232))
    draw.text((W // 2, 1267), product["badge"], fill=(216, 67, 21), font=f_badge, anchor="mm")

    # "ÜRÜNÜ İNCELE" koyu buton
    draw.rounded_rectangle([300, 1400, W - 300, 1505], radius=52, fill=(32, 24, 24))
    draw.text((W // 2, 1452), "ÜRÜNÜ İNCELE", fill=(255, 255, 255), font=f_btn, anchor="mm")

    # En altta bir tık büyütülmüş #tanıtım etiketi
    draw.text((W // 2, 1825), "#tanıtım", fill=(255, 255, 255), font=f_tag, anchor="mm")

    story_path = "story.jpg"
    bg.save(story_path, quality=95)

    reel_path = "reel.mp4"
    ffmpeg_exe = imageio_ffmpeg.get_ffmpeg_exe()
    subprocess.run([
        ffmpeg_exe, "-y", "-loop", "1", "-i", story_path,
        "-c:v", "libx264", "-t", "7", "-pix_fmt", "yuv420p", reel_path
    ], check=True)

    return story_path, reel_path

def upload_to_github_release(file_path, file_name, content_type):
    repo = os.environ["GITHUB_REPOSITORY"]
    gh_token = os.environ["GITHUB_TOKEN"]
    api_host = "api." + "github.com"
    headers = {
        "Authorization": f"Bearer {gh_token}",
        "Accept": "application/vnd.github+json"
    }

    r_old = requests.get(f"https://{api_host}/repos/{repo}/releases/tags/media-host", headers=headers, timeout=20)
    if r_old.status_code == 200:
        rel_id = r_old.json()["id"]
        requests.delete(f"https://{api_host}/repos/{repo}/releases/{rel_id}", headers=headers, timeout=20)

    r_rel = requests.post(
        f"https://{api_host}/repos/{repo}/releases",
        headers=headers,
        json={"tag_name": "media-host", "name": "Media Host", "draft": False, "prerelease": False},
        timeout=20
    ).json()

    upload_url = r_rel["upload_url"].split("{")[0]
    with open(file_path, "rb") as f:
        r_up = requests.post(
            f"{upload_url}?name={file_name}",
            headers={"Authorization": f"Bearer {gh_token}", "Content-Type": content_type},
            data=f.read(),
            timeout=60
        ).json()
    return r_up["browser_download_url"]

def publish_reels_and_story(product, story_url, reel_url):
    ig_user_id = os.environ["IG_USER_ID"].strip()
