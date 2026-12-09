import os, re, html, json, time, random, subprocess, requests
from PIL import Image, ImageDraw, ImageFont
import imageio_ffmpeg
from google import genai
from playwright.sync_api import sync_playwright

HISTORY_FILE = "history.json"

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

    g_host = "news." + "google.com"
    rss_sources = [
        f"https://{g_host}/rss/search?q=trendyol+indirim+kampanya&hl=tr&gl=TR&ceid=TR:tr",
        f"https://{g_host}/rss/search?q=amazon+indirim+firsati+TL&hl=tr&gl=TR&ceid=TR:tr",
        f"https://{g_host}/rss/search?q=hepsiburada+indirim+firsat&hl=tr&gl=TR&ceid=TR:tr"
    ]

    for rss_url in rss_sources:
        try:
            resp = requests.get(rss_url, headers=headers, timeout=25)
            items = re.findall(r'<item>(.*?)</item>', resp.text, re.DOTALL)

            for item in items[:15]:
                title_m = re.search(r'<title>(?:<!\[CDATA\[)?(.*?)(?:\]\]>)?</title>', item, re.DOTALL)
                link_m = re.search(r'<link>(?:<!\[CDATA\[)?(.*?)(?:\]\]>)?</link>', item, re.DOTALL)
                if not (title_m and link_m):
                    continue

                title = html.unescape(title_m.group(1)).split(" - ")[0].strip()
                link = link_m.group(1).strip()
                if link in seen or len(title) < 10:
                    continue
                seen.add(link)

                products.append({
                    "title": title,
                    "link": link,
                    "price": "GÜNÜN FIRSATI",
                    "discount": random.choice(["%50 İNDİRİM", "%60 FIRSAT", "SÜPER FİYAT", "KAMPANYA"])
                })
                if len(products) >= 10:
                    break
        except Exception as e:
            print(f"Kaynak hatası: {e}")
        if len(products) >= 10:
            break

    print(f"Hazırlanan indirim fırsatı: {len(products)}")
    return products

def select_best_product(products, history):
    available = [p for p in products if p["link"] not in history]
    if not available:
        available = products
    if not available:
        return None
    client = genai.Client(api_key=os.environ["GEMINI_API_KEY"])
    prompt = f'Aşağıdaki listeden alışveriş/indirimle en ilgili 1 fırsatı seç ve SADECE JSON dön: {{"index": 0, "badge": "SÜPER FIRSAT", "caption": "2 cümle heyecanlı Instagram açıklaması ve 5 Türkçe hashtag"}} Liste: {json.dumps(available, ensure_ascii=False)}'
    try:
        res = client.models.generate_content(model="gemini-2.5-flash", contents=prompt)
        data = json.loads(res.text.strip().replace("```json", "").replace("```", "").strip())
        chosen = available[int(data["index"])]
        chosen["badge"] = data.get("badge", "SÜPER FIRSAT")
        chosen["caption"] = data.get("caption", f"{chosen['title']}! #indirim #fırsat")
        return chosen
    except Exception:
        chosen = random.choice(available)
        chosen["badge"] = "SÜPER FIRSAT"
        chosen["caption"] = f"🔥 {chosen['title']}\n\n#indirim #fırsat #kup10indirim #kampanya"
        return chosen

def create_media(product):
    W, H = 1080, 1920
    bg = Image.new("RGB", (W, H), (18, 18, 24))
    draw = ImageDraw.Draw(bg)

    draw.rectangle([0, 0, W, 170], fill=(255, 87, 34))
    draw.rectangle([60, 230, W - 60, 1680], fill=(255, 255, 255), outline=(255, 87, 34), width=10)
    draw.ellipse([290, 320, 790, 820], fill=(255, 87, 34), outline=(255, 193, 7), width=12)

    try:
        fh = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", 52)
        f_big = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", 72)
        ft = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", 44)
        fp = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", 64)
    except Exception:
        fh = f_big = ft = fp = ImageFont.load_default()

    draw.text((W // 2, 85), f"KUP10 İNDİRİM | {product['badge']}", fill=(255, 255, 255), font=fh, anchor="mm")
    draw.text((W // 2, 570), product["discount"], fill=(255, 255, 255), font=f_big, anchor="mm")

    words = product["title"].split()
    lines = [" ".join(words[:4]), " ".join(words[4:8]), " ".join(words[8:12])]
    y_pos = 960
    for line in lines:
        if line:
            draw.text((W // 2, y_pos), line, fill=(20, 20, 20), font=ft, anchor="mm")
            y_pos += 70

    draw.rectangle([150, 1440, W - 150, 1590], fill=(255, 87, 34))
    draw.text((W // 2, 1515), product["price"], fill=(255, 255, 255), font=fp, anchor="mm")
    draw.text((W // 2, 1790), "FIRSAT LİNKİ HEMEN AŞAĞIDA", fill=(255, 255, 255), font=ft, anchor="mm")
    bg.save("story.jpg", quality=95)

    ffmpeg_exe = imageio_ffmpeg.get_ffmpeg_exe()
    subprocess.run([ffmpeg_exe, "-y", "-loop", "1", "-i", "story.jpg", "-c:v", "libx264", "-t", "7", "-pix_fmt", "yuv420p", "reel.mp4"], check=True)
    return "story.jpg", "reel.mp4"

def publish_via_browser(product, reel_path):
    username = os.environ["IG_USERNAME"]
    password = os.environ["IG_PASSWORD"]

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True, args=["--disable-blink-features=AutomationControlled"])
        context = browser.new_context(
            user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
            viewport={"width": 1280, "height": 900},
            locale="tr-TR"
        )
        page = context.new_page()
        page.add_init_script("Object.defineProperty(navigator, 'webdriver', {get: () => undefined})")
        page.goto("https://instagram.com", timeout=60000)
        page.wait_for_timeout(5000)
        print("Açılış sayfası:", page.title(), page.url)

        # Çerez uyarısı çıkarsa kabul et
        for btn_text in ["Allow all cookies", "Tüm çerezlere izin ver", "İzin ver", "Kabul et", "Accept"]:
            try:
                page.locator(f"button:has-text('{btn_text}')").first.click(timeout=1500)
                page.wait_for_timeout(2000)
            except Exception:
                pass

        # Kullanıcı adı ve şifre kutularını esnek yakala
        user_input = page.locator("input[name='username'], input[type='text'], input[aria-label*='Telefon'], input[aria-label*='Phone']").first
        pass_input = page.locator("input[name='password'], input[type='password']").first

        user_input.fill(username, timeout=15000)
        pass_input.fill(password, timeout=15000)
        pass_input.press("Enter")
        page.wait_for_timeout(8000)

        print("Giriş sonrası sayfa:", page.title(), page.url)

        if "login" in page.url or "challenge" in page.url or "two_factor" in page.url:
            print("UYARI: Instagram giriş onayı veya doğrulama ekranı çıktı:", page.url)
            browser.close()
            return False

        # Bildirim / Bilgileri kaydet pencerelerini kapat
        for btn_text in ["Not Now", "Şimdi Değil", "Save Info", "Bilgileri Kaydet"]:
            try:
                page.locator(f"button:has-text('{btn_text}')").first.click(timeout=2000)
                page.wait_for_timeout(1500)
            except Exception:
                pass

        # Oluştur (+) butonuna tıkla ve dosyayı yükle
        with page.expect_file_chooser(timeout=15000) as fc_info:
            page.locator("svg[aria-label='New post'], svg[aria-label='Yeni gönderi'], span:has-text('Create'), span:has-text('Oluştur')").first.click()
            page.wait_for_timeout(2000)
            try:
                page.locator("button:has-text('Select from computer'), button:has-text('Bilgisayardan seç')").first.click(timeout=3000)
            except Exception:
                pass
        file_chooser = fc_info.value
        file_chooser.set_files(reel_path)
        page.wait_for_timeout(5000)

        # İleri -> İleri -> Açıklama yaz -> Paylaş
        for _ in range(2):
            try:
                page.locator("div[role='button']:has-text('Next'), div[role='button']:has-text('İleri')").first.click(timeout=5000)
                page.wait_for_timeout(3000)
            except Exception:
                pass

        caption_text = f"{product['caption']}\n\n🔗 Bağlantı:\n{product['link']}"
        page.locator("div[aria-label='Write a caption...'], div[aria-label='Açıklama yaz...']").first.fill(caption_text)
        page.wait_for_timeout(2000)
        page.locator("div[role='button']:has-text('Share'), div[role='button']:has-text('Paylaş')").first.click(timeout=5000)
        page.wait_for_timeout(12000)
        print("Reels paylaşımı tamamlandı!")
        browser.close()
        return True

def main():
    history = load_history()
    products = scrape_products()
    if not products:
        print("Ürün çekilemedi.")
        return
    chosen = select_best_product(products, history)
    if not chosen: return
    print("Seçilen fırsat:", chosen["title"])
    _, reel_path = create_media(chosen)
    print("Reels videosu oluşturuldu!")

    if publish_via_browser(chosen, reel_path):
        history.append(chosen["link"])
        save_history(history)

if __name__ == "__main__":
    main()
