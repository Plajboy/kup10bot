import html
import json
import os
import random
import re
import shutil
import subprocess
import textwrap
from io import BytesIO
from urllib.parse import quote_plus, urljoin, urlparse

import imageio_ffmpeg
import requests
from google import genai
from PIL import Image, ImageDraw, ImageFont

# ==============================================================================
# TEST MODU:
# True  -> Instagram'da paylaşım YAPMAZ, sadece gerçek ürün/fiyat/görsel test eder.
# False -> Canlı paylaşım yapar (Tıklanabilir linkli Story + Resmi API Reels).
# ==============================================================================
TEST_MODE = True

HISTORY_FILE = "history.json"
GEMINI_MODEL = os.environ.get("GEMINI_MODEL", "gemini-3.5-flash-lite")
MIN_DISCOUNT_PCT = 10
MAX_DISCOUNT_PCT = 85

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
)

SEARCH_TOPICS = [
    "bluetooth kulaklık",
    "airfryer",
    "powerbank",
    "kahve makinesi",
    "akıllı saat",
    "termos",
    "robot süpürge",
    "dikey süpürge",
    "oyuncu kulaklık",
    "tost makinesi",
    "blender seti",
    "güneş kremi",
    "sırt çantası",
    "spor ayakkabı",
]


def load_history():
    if os.path.exists(HISTORY_FILE):
        with open(HISTORY_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    return []


def save_history(h):
    with open(HISTORY_FILE, "w", encoding="utf-8") as f:
        json.dump(h[-500:], f, ensure_ascii=False, indent=2)


def find_chrome() -> str:
    for name in ("google-chrome", "google-chrome-stable", "chromium", "chromium-browser"):
        path = shutil.which(name)
        if path:
            return path
    raise RuntimeError("Sistemde Chrome/Chromium bulunamadı.")


def fetch_dom_with_chrome(url: str, timeout: int = 30) -> str:
    chrome = find_chrome()
    proc = subprocess.run(
        [
            chrome,
            "--headless=new",
            "--no-sandbox",
            "--disable-gpu",
            "--disable-dev-shm-usage",
            "--disable-blink-features=AutomationControlled",
            "--lang=tr-TR",
            f"--user-agent={USER_AGENT}",
            "--virtual-time-budget=9000",
            "--dump-dom",
            url,
        ],
        capture_output=True,
        text=True,
        timeout=timeout,
    )
    return proc.stdout or ""


def parse_tr_number(val):
    if val is None:
        return None
    if isinstance(val, (int, float)):
        return float(val) if val > 0 else None
    s = re.sub(r"[^\d.,]", "", str(val).strip())
    if not s:
        return None
    if "." in s and "," in s:
        if s.rfind(",") > s.rfind("."):
            s = s.replace(".", "").replace(",", ".")
        else:
            s = s.replace(",", "")
    elif "," in s:
        parts = s.split(",")
        if len(parts[-1]) in (1, 2):
            s = "".join(parts[:-1]) + "." + parts[-1]
        else:
            s = s.replace(",", "")
    elif "." in s:
        parts = s.split(".")
        if len(parts[-1]) == 3 and len(parts) >= 2:
            s = "".join(parts)
    try:
        num = float(s)
        return num if num > 0 else None
    except ValueError:
        return None


def format_tr_price(price: float) -> str:
    if abs(price - round(price)) < 0.01:
        formatted = f"{int(round(price)):,}".replace(",", ".")
    else:
        formatted = f"{price:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")
    return f"{formatted} TL"


def clean_url(url: str) -> str:
    if not url:
        return ""
    parsed = urlparse(url.strip().split("#")[0])
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        return ""
    return f"https://{parsed.netloc}{parsed.path}".rstrip("/")


def strip_tags(s: str) -> str:
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", s or ""))).strip()


def extract_json_block(text: str):
    if not text:
        return None
    cleaned = re.sub(r"^```(?:json)?\s*", "", text.strip(), flags=re.I)
    cleaned = re.sub(r"\s*```$", "", cleaned)
    try:
        return json.loads(cleaned)
    except Exception:
        m = re.search(r"(\{.*\})", cleaned, flags=re.S)
        if m:
            try:
                return json.loads(m.group(1))
            except Exception:
                return None
    return None


def extract_json_ld_product(dom: str) -> dict:
    scripts = re.findall(
        r'<script[^>]+type=["\']application/ld\+json["\'][^>]*>(.*?)</script>',
        dom,
        flags=re.I | re.S,
    )
    for raw in scripts:
        try:
            data = json.loads(raw.strip())
        except Exception:
            continue
        items = data if isinstance(data, list) else data.get("@graph", [data]) if isinstance(data, dict) else []
        for obj in items:
            if not isinstance(obj, dict):
                continue
            t = obj.get("@type", "")
            types_list = t if isinstance(t, list) else [t]
            if any(str(x).lower() == "product" for x in types_list):
                return obj
    return {}


def extract_meta_content(dom: str, prop: str) -> str:
    patterns = [
        rf'<meta[^>]+property=["\']{re.escape(prop)}["\'][^>]+content=["\']([^"\']+)["\']',
        rf'<meta[^>]+content=["\']([^"\']+)["\'][^>]+property=["\']{re.escape(prop)}["\']',
    ]
    for pat in patterns:
        m = re.search(pat, dom, flags=re.I)
        if m:
            return html.unescape(m.group(1)).strip()
    return ""


def extract_hepsiburada_urls(search_dom: str, history_set: set[str]) -> list[str]:
    hrefs = re.findall(r'href=["\']([^"\']+)["\']', search_dom, flags=re.I)
    product_re = re.compile(r"^https://www\.hepsiburada\.com/[^?#]+-(?:p|pm)-[a-z0-9]+$", re.I)
    urls = []
    seen = set()
    for h in hrefs:
        if "adservice.hepsiburada.com" in h or "redirect" in h.lower():
            continue
        full = clean_url(urljoin("https://www.hepsiburada.com", h))
        if not full or full in seen or full in history_set:
            continue
        if product_re.match(full):
            seen.add(full)
            urls.append(full)
    return urls


def extract_hepsiburada_prices(dom: str, sku: str, ld_price):
    """Ürün sayfasının kendi ana fiyatını ve üstü çizili eski/liste fiyatını doğrular."""
    # 1) utagData (Hepsiburada ana ürün veri katmanı)
    m_utag = re.search(r"var\s+utagData\s*=\s*(\{.*?\});", dom, flags=re.S)
    if m_utag:
        try:
            utag = json.loads(m_utag.group(1))
            cur = parse_tr_number(utag.get("product_unit_price") or utag.get("product_price"))
            orig = parse_tr_number(utag.get("product_list_price") or utag.get("product_original_price"))
            if cur and orig and orig > cur:
                return cur, orig, "utagData"
        except Exception:
            pass

    # 2) Doğrudan DOM fiyat test-id'leri
    def find_testid_price(test_ids):
        for tid in test_ids:
            m = re.search(
                rf'data-test-id=["\']{re.escape(tid)}["\'][^>]*>(.*?)</',
                dom,
                flags=re.I | re.S,
            )
            if m:
                val = parse_tr_number(strip_tags(m.group(1)))
                if val:
                    return val
        return None

    dom_cur = find_testid_price(["default-price", "price-current-price", "checkout-price", "final-price"])
    dom_orig = find_testid_price(["prev-price", "price-prev-price", "original-price"])
    if dom_cur and dom_orig and dom_orig > dom_cur:
        if ld_price is None or abs(dom_cur - ld_price) <= max(2.0, ld_price * 0.03):
            return dom_cur, dom_orig, "data-test-id"

    # 3) HTML del / originalPrice blokları
    m_orig_id = re.search(r'id=["\']originalPrice["\'][^>]*>(.*?)</', dom, flags=re.I | re.S)
    if m_orig_id and ld_price:
        orig = parse_tr_number(strip_tags(m_orig_id.group(1)))
        if orig and orig > ld_price:
            return ld_price, orig, "id=originalPrice+jsonld"

    # 4) SKU'ya bağlı gömülü JSON fiyat çifti
    if sku:
        for m_sku in re.finditer(re.escape(sku), dom, flags=re.I):
            chunk = dom[max(0, m_sku.start() - 400) : min(len(dom), m_sku.end() + 2500)]
            m_o = re.search(r'"originalPrice"\s*:\s*"?([\d.,]+)"?', chunk)
            m_p = re.search(r'"(?:price|currentPrice|finalPrice)"\s*:\s*"?([\d.,]+)"?', chunk)
            if m_o and m_p:
                orig = parse_tr_number(m_o.group(1))
                cur = parse_tr_number(m_p.group(1))
                if cur and orig and orig > cur:
                    if ld_price is None or abs(cur - ld_price) <= max(2.0, ld_price * 0.03):
                        return cur, orig, "sku-json"

    # Hata ayıklama için sayfada görülen fiyat etiketlerini özetle
    found_tids = sorted(set(re.findall(r'data-test-id=["\']([^"\']*price[^"\']*)["\']', dom, flags=re.I)))[:8]
    print(f"    [FİYAT DETAY] jsonld={ld_price} | dom_cur={dom_cur} | dom_orig={dom_orig} | price_tids={found_tids}")
    return None, None, "bulunamadı"


def download_and_validate_image(image_url: str, referer: str):
    if not image_url or not image_url.startswith("https://"):
        return None
    host = (urlparse(image_url).hostname or "").lower()
    if not any(host == d or host.endswith("." + d) for d in ("productimages.hepsiburada.net", "hepsiburada.net", "hepsiburada.com")):
        print(f"    [ELENDİ] Görsel Hepsiburada CDN'inde değil: {image_url}")
        return None
    try:
        r = requests.get(
            image_url,
            headers={"User-Agent": USER_AGENT, "Referer": referer},
            timeout=15,
        )
        if r.status_code != 200:
            print(f"    [ELENDİ] Görsel HTTP {r.status_code}")
            return None
        img = Image.open(BytesIO(r.content))
        img.load()
        if img.width < 200 or img.height < 200:
            print(f"    [ELENDİ] Görsel çok küçük ({img.width}x{img.height})")
            return None
        if img.mode in ("RGBA", "LA", "P"):
            img = img.convert("RGBA")
            white = Image.new("RGBA", img.size, (255, 255, 255, 255))
            img = Image.alpha_composite(white, img).convert("RGB")
        else:
            img = img.convert("RGB")
        return img
    except Exception as exc:
        print(f"    [ELENDİ] Görsel açılamadı: {type(exc).__name__}")
        return None


def inspect_hepsiburada_product(url: str):
    print(f"  [ÜRÜN KONTROL] {url}")
    try:
        dom = fetch_dom_with_chrome(url, timeout=30)
    except Exception as exc:
        print(f"    [ELENDİ] Sayfa açılamadı: {type(exc).__name__}")
        return None

    if len(dom) < 20000:
        print(f"    [ELENDİ] Sayfa içeriği çok kısa (boyut={len(dom)})")
        return None
    if "Bu ürün geçici olarak temin edilememektedir" in dom or "Tükendi" in dom[:50000]:
        print("    [ELENDİ] Ürün stokta değil.")
        return None

    ld = extract_json_ld_product(dom)
    title = html.unescape(str(ld.get("name", "")).strip())
    if not title:
        title = extract_meta_content(dom, "og:title").split("|")[0].split("- Fiyatı")[0].strip()
    if len(title) < 8:
        print("    [ELENDİ] Ürün başlığı alınamadı.")
        return None

    offers = ld.get("offers")
    if isinstance(offers, list) and offers:
        offers = offers[0]
    ld_price = parse_tr_number(offers.get("price")) if isinstance(offers, dict) else None
    avail = str(offers.get("availability", "")) if isinstance(offers, dict) else ""
    if "outofstock" in avail.lower():
        print("    [ELENDİ] JSON-LD stok dışı.")
        return None

    m_sku = re.search(r"-(?:p|pm)-([a-z0-9]+)$", url, flags=re.I)
    sku = m_sku.group(1) if m_sku else ""

    cur_price, orig_price, source = extract_hepsiburada_prices(dom, sku, ld_price)
    if not cur_price or not orig_price:
        print("    [ELENDİ] Sayfada doğrulanabilir eski+yeni fiyat ikilisi bulunamadı.")
        return None

    discount_pct = round(((orig_price - cur_price) / orig_price) * 100)
    if discount_pct < MIN_DISCOUNT_PCT or discount_pct > MAX_DISCOUNT_PCT:
        print(f"    [ELENDİ] İndirim oranı %{discount_pct} (hedef %{MIN_DISCOUNT_PCT}-%{MAX_DISCOUNT_PCT})")
        return None

    img_candidates = []
    ld_img = ld.get("image")
    if isinstance(ld_img, str):
        img_candidates.append(ld_img)
    elif isinstance(ld_img, list):
        img_candidates.extend(str(x) for x in ld_img if isinstance(x, str))
    og_img = extract_meta_content(dom, "og:image")
    if og_img:
        img_candidates.append(og_img)

    pil_img = None
    chosen_img_url = ""
    for cand_url in img_candidates:
        cand_url = cand_url.strip()
        if cand_url.startswith("//"):
            cand_url = "https:" + cand_url
        pil_img = download_and_validate_image(cand_url, url)
        if pil_img is not None:
            chosen_img_url = cand_url
            break

    if pil_img is None:
        print("    [ELENDİ] Geçerli ürün kapak görseli indirilemedi.")
        return None

    print(
        f"    [KABUL][{source}] {title[:55]} | "
        f"{format_tr_price(orig_price)} -> {format_tr_price(cur_price)} (%{discount_pct})"
    )
    return {
        "store": "Hepsiburada",
        "url": url,
        "title": title,
        "price": format_tr_price(cur_price),
        "old_price": format_tr_price(orig_price),
        "discount_pct": discount_pct,
        "image_url": chosen_img_url,
        "pil_img": pil_img,
    }


def get_single_product(history: list[str]):
    history_set = {clean_url(u) for u in history}
    topics = random.sample(SEARCH_TOPICS, k=2)
    verified = []

    for topic in topics:
        search_url = f"https://www.hepsiburada.com/ara?q={quote_plus(topic)}&siralama=coksatan"
        print(f"\n=== Hepsiburada Araması: '{topic}' ===")
        try:
            dom = fetch_dom_with_chrome(search_url, timeout=30)
        except Exception as exc:
            print(f"  [HATA] Arama sayfası açılamadı: {type(exc).__name__}")
            continue

        urls = extract_hepsiburada_urls(dom, history_set)
        print(f"  Bulunan tekil ürün linki: {len(urls)}")
        random.shuffle(urls)

        for u in urls[:6]:
            item = inspect_hepsiburada_product(u)
            if item:
                verified.append(item)
                if len(verified) >= 2:
                    break
        if verified:
            break

    if not verified:
        print("\n[SONUÇ] Doğrulanmış indirimli tekil ürün bulunamadı; paylaşım yapılmadı.")
        return None

    verified.sort(key=lambda x: x["discount_pct"], reverse=True)
    return verified[0]


def enrich_product_text(product: dict) -> dict:
    try:
        client = genai.Client(api_key=os.environ["GEMINI_API_KEY"])
        prompt = f"""
        Tekil Ürün: {product['title']}
        Mağaza: {product['store']}
        Güncel Fiyat: {product['price']}
        Sayfadaki Eski/Liste Fiyatı: {product['old_price']} (%{product['discount_pct']} indirim)

        KURALLAR:
        - Fiyat veya teknik özellik uydurma.
        - "Son 30 günün en düşüğü" gibi kanıtlanmamış iddialar yazma.
        - SADECE JSON dön:
        {{
          "headline": "Ürünü anlatan 2 veya 3 kelimelik vurucu Türkçe başlık (Ör: EVDE KAHVE KEYFİ)",
          "badge": "SAYFADA %{product['discount_pct']} İNDİRİM",
          "caption": "Bu tekil ürünü ve sayfadaki indirimli fiyatını tanıtan akıcı 2 Türkçe cümle (link yazma)",
          "hashtags": "#indirim #fırsat #kampanya #keşfet #alisveris + ürüne özel 8 Türkçe hashtag"
        }}
        """
        res = client.models.generate_content(model=GEMINI_MODEL, contents=prompt)
        data = extract_json_block(getattr(res, "text", "")) or {}
        product["headline"] = data.get("headline", "GÜNÜN FIRSAT ÜRÜNÜ")
        product["badge"] = data.get("badge", f"SAYFADA %{product['discount_pct']} İNDİRİM")
        cap = data.get(
            "caption",
            f"🔥 {product['title']} şimdi {product['store']} mağazasında {product['old_price']} yerine {product['price']}!",
        )
        tags = data.get("hashtags", "#indirim #fırsat #kampanya #keşfet #alisveris #ürünönerisi")
        product["full_caption"] = f"{cap}\n\n🔗 Ürün linki hikayede!\n\n{tags} #tanıtım"
    except Exception as exc:
        print(f"[UYARI] Gemini metin fallback: {type(exc).__name__}")
        product["headline"] = "GÜNÜN FIRSAT ÜRÜNÜ"
        product["badge"] = f"SAYFADA %{product['discount_pct']} İNDİRİM"
        product["full_caption"] = (
            f"🔥 {product['title']} şimdi {product['store']} mağazasında "
            f"{product['old_price']} yerine {product['price']}!\n\n"
            f"🔗 Ürün linki hikayede!\n\n#indirim #fırsat #kampanya #keşfet #tanıtım"
        )
    return product


def load_font(path: str, size: int):
    try:
        return ImageFont.truetype(path, size)
    except Exception:
        return ImageFont.load_default()


def create_media(product: dict):
    W, H = 1080, 1920
    bg = Image.new("RGB", (W, H), (255, 138, 30))
    draw = ImageDraw.Draw(bg)
    top_c, mid_c, bot_c = (255, 148, 26), (252, 82, 48), (229, 36, 53)
    for y in range(H):
        ratio = (y / (H / 2)) if y < H // 2 else ((y - H / 2) / (H / 2))
        c1, c2 = (top_c, mid_c) if y < H // 2 else (mid_c, bot_c)
        draw.line([(0, y), (W, y)], fill=tuple(int(c1[i] + (c2[i] - c1[i]) * ratio) for i in range(3)))

    bold_path = "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"
    reg_path = "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"
    fpill = load_font(bold_path, 34)
    fhead = load_font(bold_path, 56)
    ftitle = load_font(bold_path, 36)
    fold = load_font(reg_path, 36)
    fprice = load_font(bold_path, 70)
    fbtn = load_font(bold_path, 40)
    ftag = load_font(bold_path, 42)

    draw.rounded_rectangle([65, 65, 395, 145], radius=40, fill=(214, 72, 24))
    draw.text((230, 105), "kup10 indirim", fill=(255, 255, 255), font=fpill, anchor="mm")
    draw.rounded_rectangle([720, 65, 1015, 145], radius=40, fill=(255, 255, 255))
    draw.text((867, 105), product["store"], fill=(242, 101, 34), font=fpill, anchor="mm")

    h_lines = textwrap.wrap(product["headline"].upper(), width=18)[:2]
    if len(h_lines) == 1:
        draw.text((W // 2, 265), h_lines[0], fill=(255, 255, 255), font=fhead, anchor="mm")
    else:
        draw.text((W // 2, 230), h_lines[0], fill=(255, 255, 255), font=fhead, anchor="mm")
        draw.text((W // 2, 300), h_lines[1], fill=(255, 255, 255), font=fhead, anchor="mm")

    draw.rounded_rectangle([65, 390, W - 65, 1365], radius=55, fill=(255, 255, 255))
    draw.rounded_rectangle([180, 435, W - 180, 930], radius=30, fill=(255, 255, 255), outline=(235, 235, 238), width=3)

    cover = product["pil_img"].copy()
    cover.thumbnail((680, 465), Image.Resampling.LANCZOS)
    bg.paste(cover, ((W - cover.width) // 2, 435 + (495 - cover.height) // 2))

    title_lines = textwrap.wrap(product["title"], width=34)[:2]
    draw.text((W // 2, 990), title_lines[0], fill=(30, 30, 35), font=ftitle, anchor="mm")
    if len(title_lines) > 1:
        draw.text((W // 2, 1040), title_lines[1], fill=(30, 30, 35), font=ftitle, anchor="mm")

    old_txt = product["old_price"]
    bbox = draw.textbbox((W // 2, 1105), old_txt, font=fold, anchor="mm")
    draw.text((W // 2, 1105), old_txt, fill=(135, 135, 145), font=fold, anchor="mm")
    draw.line([(bbox[0] - 8, 1105), (bbox[2] + 8, 1105)], fill=(135, 135, 145), width=3)

    draw.text((W // 2, 1180), product["price"], fill=(232, 68, 42), font=fprice, anchor="mm")
    draw.rounded_rectangle([200, 1255, W - 200, 1322], radius=32, fill=(253, 237, 232))
    draw.text((W // 2, 1288), product["badge"].upper(), fill=(216, 67, 21), font=fpill, anchor="mm")

    draw.rounded_rectangle([300, 1410, W - 300, 1515], radius=52, fill=(32, 24, 24))
    draw.text((W // 2, 1462), "ÜRÜNÜ İNCELE", fill=(255, 255, 255), font=fbtn, anchor="mm")
    draw.text((W // 2, 1820), "#tanıtım", fill=(255, 255, 255), font=ftag, anchor="mm")

    story_path, reel_path = "story.jpg", "reel.mp4"
    bg.save(story_path, quality=95)
    subprocess.run(
        [
            imageio_ffmpeg.get_ffmpeg_exe(),
            "-y",
            "-loop",
            "1",
            "-i",
            story_path,
            "-c:v",
            "libx264",
            "-t",
            "7",
            "-pix_fmt",
            "yuv420p",
            reel_path,
        ],
        check=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    return story_path, reel_path


def probe_akakce_for_other_stores():
    print("\n--- EK KONTROL: AKAKÇE (DİĞER 4 MAĞAZA İÇİN) ---")
    try:
        r = requests.get(
            "https://www.akakce.com/",
            headers={"User-Agent": USER_AGENT, "Accept-Language": "tr-TR,tr;q=0.9"},
            timeout=12,
        )
        m_title = re.search(r"<title[^>]*>(.*?)</title>", r.text or "", flags=re.I | re.S)
        t = strip_tags(m_title.group(1)) if m_title else "(yok)"
        deal_links = sorted(set(re.findall(r'href=["\']([^"\']*(?:indirim|firsat|dusen)[^"\']*)["\']', r.text, flags=re.I)))[:6]
        print(f"  Akakçe Ana Sayfa: HTTP {r.status_code} | boyut={len(r.content)} | başlık='{t[:60]}'")
        print(f"  Bulunan fırsat linkleri: {deal_links}")
    except Exception as exc:
        print(f"  Akakçe hata: {type(exc).__name__}")


def main():
    history = load_history()
    chosen = get_single_product(history)
    if chosen:
        chosen = enrich_product_text(chosen)
        story_path, reel_path = create_media(chosen)
        print(f"\n[MEDYA OK] {story_path} ve {reel_path} başarıyla üretildi!")
        if TEST_MODE:
            print("\n================ TEST MODU ÖZETİ (YAYIN YAPILMADI) ================")
            print(f"Mağaza      : {chosen['store']}")
            print(f"Başlık      : {chosen['title']}")
            print(f"Liste Fiyatı: {chosen['old_price']}")
            print(f"Güncel Fiyat: {chosen['price']} (%{chosen['discount_pct']} indirim)")
            print(f"Ürün URL    : {chosen['url']}")
            print(f"Görsel URL  : {chosen['image_url']}")
            print(f"Kart Başlık : {chosen['headline']}")
            print(f"Reels Metni :\n{chosen['full_caption']}")
            print("===================================================================")

    if TEST_MODE:
        probe_akakce_for_other_stores()


if __name__ == "__main__":
    main()
