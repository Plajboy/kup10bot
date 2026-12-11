import html
import importlib.metadata
import json
import os
import random
import re
import subprocess
import textwrap
from io import BytesIO
from urllib.parse import urljoin, urlparse

import imageio_ffmpeg
import requests
from google import genai
from google.genai import types
from PIL import Image, ImageDraw, ImageFont

import publisher

# ==============================================================================
# TEST MODU:
# True  -> Instagram'da paylaşım YAPMAZ, sadece ürün/fiyat/görsel testini yapar.
# False -> Canlı paylaşım yapar (Story + Reels + Profil linki günceller).
# ==============================================================================
TEST_MODE = True

HISTORY_FILE = "history.json"
GEMINI_MODEL = os.environ.get("GEMINI_MODEL", "gemini-2.5-flash")
MIN_DISCOUNT_PCT = 10
MAX_DISCOUNT_PCT = 85

STORES = {
    "Trendyol": {
        "site": "trendyol.com",
        "url_pattern": re.compile(r"^https://(?:www\.)?trendyol\.com/[^?#]+-p-\d+", re.I),
        "blocked_parts": ("/sr", "/butik", "/magaza/", "/tum--urunler", "/arama"),
        "image_domains": ("cdn.dsmcdn.com", "dsmcdn.com", "trendyol.com"),
    },
    "Hepsiburada": {
        "site": "hepsiburada.com",
        "url_pattern": re.compile(r"^https://(?:www\.)?hepsiburada\.com/[^?#]+-(?:p|pm)-[a-z0-9]+", re.I),
        "blocked_parts": ("/ara", "/kampanyalar", "/magaza/", "/indirim"),
        "image_domains": ("productimages.hepsiburada.net", "hepsiburada.net", "hepsiburada.com"),
    },
    "Amazon TR": {
        "site": "amazon.com.tr",
        "url_pattern": re.compile(r"^https://(?:www\.)?amazon\.com\.tr/(?:[^?#]+/)?(?:dp|gp/product)/[A-Z0-9]{10}", re.I),
        "blocked_parts": ("/s?", "/s/", "/gp/bestsellers", "/deals", "/gp/goldbox"),
        "image_domains": ("m.media-amazon.com", "images-eu.ssl-images-amazon.com", "images-na.ssl-images-amazon.com"),
    },
    "n11": {
        "site": "n11.com",
        "url_pattern": re.compile(r"^https://(?:www\.)?n11\.com/urun/[^?#]+", re.I),
        "blocked_parts": ("/arama", "/magaza/", "/kampanyalar"),
        "image_domains": (
            "n11scdn.akamaized.net",
            "n11scdn1.akamaized.net",
            "n11scdn2.akamaized.net",
            "n11scdn3.akamaized.net",
            "n11scdn4.akamaized.net",
            "n11.com",
        ),
    },
    "Pazarama": {
        "site": "pazarama.com",
        "url_pattern": re.compile(r"^https://(?:www\.)?pazarama\.com/[^?#]+-p-[a-z0-9-]+", re.I),
        "blocked_parts": ("/arama", "/magaza/", "/kampanya"),
        "image_domains": ("img.pazarama.com", "cdn.pazarama.com", "pazarama.com"),
    },
}

SEARCH_TOPICS = [
    "bluetooth kulaklık indirim",
    "airfryer fritöz indirim",
    "robot süpürge fırsat",
    "filtre kahve makinesi indirim",
    "akıllı saat indirim",
    "powerbank hızlı şarj indirim",
    "çelik termos matara indirim",
    "spor ayakkabı indirim",
    "güneş kremi cilt bakım serumu indirim",
    "dikey süpürge indirim",
    "oyuncu kulaklık mouse indirim",
    "blender seti tost makinesi indirim",
    "sırt çantası indirim",
    "tava tencere seti indirim",
]


def log_environment():
    try:
        sdk_ver = importlib.metadata.version("google-genai")
    except Exception:
        sdk_ver = "bilinmiyor"
    print(f"[SİSTEM] google-genai sürümü : {sdk_ver}")
    print(f"[SİSTEM] Kullanılan model    : {GEMINI_MODEL}")
    print(f"[SİSTEM] TEST_MODE           : {TEST_MODE}")
    print(f"[SİSTEM] GEMINI_API_KEY      : {'TANIMLI' if os.getenv('GEMINI_API_KEY') else 'EKSİK!'}")


def load_history():
    if os.path.exists(HISTORY_FILE):
        with open(HISTORY_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    return []


def save_history(h):
    with open(HISTORY_FILE, "w", encoding="utf-8") as f:
        json.dump(h[-500:], f, ensure_ascii=False, indent=2)


def clean_url(url: str) -> str:
    if not url:
        return ""
    url = url.strip().split("#")[0]
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        return ""
    return f"https://{parsed.netloc}{parsed.path}".rstrip("/")


def is_valid_single_product_url(url: str, store_name: str) -> bool:
    cfg = STORES[store_name]
    low = url.lower()
    if any(b in low for b in cfg["blocked_parts"]):
        return False
    return bool(cfg["url_pattern"].match(url))


def resolve_grounding_uri(uri: str) -> str:
    """Google Search grounding yönlendirme linklerini mağaza sunucusuna takılmadan çözer."""
    if not uri:
        return ""
    current = uri.strip()
    headers = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"}
    for _ in range(5):
        host = (urlparse(current).hostname or "").lower()
        if "vertexaisearch.cloud.google.com" not in host and "google.com" not in host:
            return clean_url(current)
        try:
            r = requests.get(current, headers=headers, allow_redirects=False, timeout=10, stream=True)
            loc = r.headers.get("Location")
            r.close()
            if loc and 300 <= r.status_code < 400:
                current = urljoin(current, loc)
            else:
                break
        except Exception as exc:
            print(f"  [UYARI] Yönlendirme çözülemedi: {type(exc).__name__}")
            return ""
    return clean_url(current)


def extract_json_block(text: str):
    if not text:
        return None
    cleaned = text.strip()
    cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned, flags=re.I)
    cleaned = re.sub(r"\s*```$", "", cleaned)
    try:
        return json.loads(cleaned)
    except Exception:
        m = re.search(r"(\{.*\}|\[.*\])", cleaned, flags=re.S)
        if m:
            try:
                return json.loads(m.group(1))
            except Exception:
                return None
    return None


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


def price_matches_quote(price: float, quote: str) -> bool:
    if not quote or price is None:
        return False
    tokens = re.findall(r"\d+(?:[.,]\d+)*", quote)
    nums = [parse_tr_number(t) for t in tokens]
    return any(n is not None and abs(n - price) <= max(0.05, price * 0.001) for n in nums)


def format_tr_price(price: float) -> str:
    if abs(price - round(price)) < 0.01:
        formatted = f"{int(round(price)):,}".replace(",", ".")
    else:
        formatted = f"{price:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")
    return f"{formatted} TL"


def is_allowed_image_url(url: str, store_name: str) -> bool:
    if not url or not url.startswith("https://"):
        return False
    host = (urlparse(url).hostname or "").lower()
    allowed = STORES[store_name]["image_domains"]
    return any(host == dom or host.endswith("." + dom) for dom in allowed)


def download_and_validate_image(image_url: str, store_name: str, product_url: str):
    if not is_allowed_image_url(image_url, store_name):
        print(f"  [ELENDİ] Görsel adresi izinli mağaza CDN'inde değil: {image_url}")
        return None
    try:
        headers = {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/126.0.0.0 Safari/537.36",
            "Referer": product_url,
            "Accept": "image/avif,image/webp,image/apng,image/*,*/*;q=0.8",
        }
        r = requests.get(image_url, headers=headers, timeout=15)
        if r.status_code != 200:
            print(f"  [ELENDİ] Görsel indirilemedi (HTTP {r.status_code}): {image_url}")
            return None
        img = Image.open(BytesIO(r.content))
        img.load()
        if img.width < 200 or img.height < 200:
            print(f"  [ELENDİ] Görsel çözünürlüğü çok düşük ({img.width}x{img.height})")
            return None
        if img.mode in ("RGBA", "LA", "P"):
            img = img.convert("RGBA")
            white_bg = Image.new("RGBA", img.size, (255, 255, 255, 255))
            img = Image.alpha_composite(white_bg, img).convert("RGB")
        else:
            img = img.convert("RGB")
        print(f"  [GÖRSEL OK] {img.width}x{img.height} indirildi.")
        return img
    except Exception as exc:
        print(f"  [ELENDİ] Görsel açılırken hata: {type(exc).__name__}: {exc}")
        return None


def search_store_candidates(client: genai.Client, store_name: str, topic: str, history_set: set[str]) -> list[str]:
    cfg = STORES[store_name]
    search_tool = types.Tool(google_search=types.GoogleSearch()) if hasattr(types, "GoogleSearch") else {"google_search": {}}
    prompt = (
        f"site:{cfg['site']} {topic}\n"
        f"{store_name} sitesinde şu an indirimde olan gerçek tekil ürün sayfalarını bul. "
        f"Kategori veya arama sayfası verme; yalnızca tekil ürün detay sayfalarının URL'lerini listele."
    )
    try:
        res = client.models.generate_content(
            model=GEMINI_MODEL,
            contents=prompt,
            config=types.GenerateContentConfig(tools=[search_tool], temperature=0.2),
        )
    except Exception as exc:
        print(f"[API HATASI][google_search][{store_name}] {type(exc).__name__}: {exc}")
        return []

    cited_urls = []
    candidates = getattr(res, "candidates", None) or []
    if candidates:
        gm = getattr(candidates[0], "grounding_metadata", None)
        chunks = getattr(gm, "grounding_chunks", None) or []
        print(f"[{store_name}] Google Search atıf (citation) sayısı: {len(chunks)}")
        for ch in chunks:
            web = getattr(ch, "web", None)
            uri = getattr(web, "uri", None) if web else None
            if uri:
                resolved = resolve_grounding_uri(uri)
                if resolved:
                    cited_urls.append(resolved)
    else:
        print(f"[{store_name}] Google Search yanıtında candidate yok.")

    valid_urls = []
    seen = set()
    for u in cited_urls:
        if u in seen or u in history_set:
            continue
        if is_valid_single_product_url(u, store_name):
            seen.add(u)
            valid_urls.append(u)
        else:
            print(f"  [ATLANDI] Tekil ürün URL'si değil: {u}")

    print(f"[{store_name}] İncelenecek tekil ürün URL sayısı: {len(valid_urls)}")
    return valid_urls[:2]


def verify_product_page(client: genai.Client, store_name: str, url: str):
    print(f"  [URL CONTEXT] Sayfa inceleniyor: {url}")
    url_tool = types.Tool(url_context=types.UrlContext()) if hasattr(types, "UrlContext") else {"url_context": {}}
    prompt = f"""
    Aşağıdaki tekil ürün sayfasını oku ve YALNIZCA sayfada gerçekten gördüğün verilere göre JSON dön.
    Sayfaya erişemezsen veya fiyatlar sayfada açıkça yazmıyorsa accessible: false dön. ASLA fiyat uydurma.

    URL: {url}

    SADECE JSON dön:
    {{
      "accessible": true/false,
      "title": "Sayfadaki gerçek ürün başlığı",
      "in_stock": true/false,
      "current_price": 0,
      "original_price": 0,
      "current_price_quote": "Güncel fiyatın sayfada geçtiği birebir kısa metin alıntısı",
      "original_price_quote": "Üzeri çizili veya eski/liste fiyatının sayfada geçtiği birebir kısa metin alıntısı",
      "image_url": "Ürünün sayfadaki gerçek og:image veya ana ürün görseli HTTPS URL'si",
      "is_bestseller": true/false
    }}
    """
    try:
        res = client.models.generate_content(
            model=GEMINI_MODEL,
            contents=prompt,
            config=types.GenerateContentConfig(tools=[url_tool], temperature=0.0),
        )
    except Exception as exc:
        print(f"  [API HATASI][url_context] {type(exc).__name__}: {exc}")
        return None

    candidates = getattr(res, "candidates", None) or []
    if candidates:
        ucm = getattr(candidates[0], "url_context_metadata", None)
        url_meta = getattr(ucm, "url_metadata", None) or []
        if not url_meta:
            print("  [URL CONTEXT DURUMU] Meta veri dönmedi.")
        for item in url_meta:
            status = str(getattr(item, "url_retrieval_status", "UNKNOWN"))
            print(f"  [URL CONTEXT DURUMU] {status}")
            if any(err in status.upper() for err in ("FAILED", "ERROR", "UNSAFE", "PAYWALL")):
                print("  [ELENDİ] URL Context sayfaya erişemedi.")
                return None

    data = extract_json_block(getattr(res, "text", ""))
    if not isinstance(data, dict):
        print("  [ELENDİ] Modelden geçerli JSON gelmedi.")
        return None

    if not data.get("accessible"):
        print("  [ELENDİ] Model sayfanın okunamadığını bildirdi.")
        return None
    if not data.get("in_stock", False):
        print("  [ELENDİ] Stok doğrulaması geçmedi.")
        return None

    title = html.unescape(str(data.get("title", "")).strip())
    if len(title) < 8:
        print("  [ELENDİ] Ürün başlığı geçersiz.")
        return None

    cur_price = parse_tr_number(data.get("current_price"))
    orig_price = parse_tr_number(data.get("original_price"))
    cur_quote = str(data.get("current_price_quote", "")).strip()
    orig_quote = str(data.get("original_price_quote", "")).strip()

    if cur_price is None or orig_price is None:
        print("  [ELENDİ] Güncel fiyat veya eski/liste fiyatı bulunamadı.")
        return None
    if orig_price <= cur_price:
        print(f"  [ELENDİ] Eski fiyat ({orig_price}) güncel fiyattan ({cur_price}) büyük değil.")
        return None
    if not price_matches_quote(cur_price, cur_quote):
        print(f"  [ELENDİ] Güncel fiyat ({cur_price}) sayfa alıntısıyla eşleşmedi: '{cur_quote}'")
        return None
    if not price_matches_quote(orig_price, orig_quote):
        print(f"  [ELENDİ] Eski fiyat ({orig_price}) sayfa alıntısıyla eşleşmedi: '{orig_quote}'")
        return None

    discount_pct = round(((orig_price - cur_price) / orig_price) * 100)
    if discount_pct < MIN_DISCOUNT_PCT or discount_pct > MAX_DISCOUNT_PCT:
        print(f"  [ELENDİ] İndirim oranı kabul aralığı dışında: %{discount_pct}")
        return None

    image_url = str(data.get("image_url", "")).strip()
    pil_img = download_and_validate_image(image_url, store_name, url)
    if pil_img is None:
        return None

    print(
        f"  [KABUL] {store_name} | {title[:60]} | "
        f"Liste: {format_tr_price(orig_price)} -> Güncel: {format_tr_price(cur_price)} (%{discount_pct})"
    )
    return {
        "store": store_name,
        "url": url,
        "title": title,
        "price": format_tr_price(cur_price),
        "old_price": format_tr_price(orig_price),
        "discount_pct": discount_pct,
        "is_bestseller": bool(data.get("is_bestseller", False)),
        "image_url": image_url,
        "pil_img": pil_img,
    }


def get_single_product(history: list[str]):
    client = genai.Client(api_key=os.environ["GEMINI_API_KEY"])
    history_set = {clean_url(u) for u in history}
    store_names = list(STORES.keys())
    random.shuffle(store_names)
    topics = random.sample(SEARCH_TOPICS, k=min(2, len(SEARCH_TOPICS)))

    verified_candidates = []
    for topic in topics:
        print(f"\n=== Arama Konusu: '{topic}' ===")
        for store_name in store_names:
            urls = search_store_candidates(client, store_name, topic, history_set)
            for u in urls:
                item = verify_product_page(client, store_name, u)
                if item:
                    verified_candidates.append(item)
                    if len(verified_candidates) >= 3:
                        break
            if len(verified_candidates) >= 3:
                break
        if verified_candidates:
            break

    if not verified_candidates:
        print("\n[SONUÇ] Doğrulanmış indirimli tekil ürün bulunamadı; paylaşım yapılmadı.")
        return None

    verified_candidates.sort(key=lambda x: (x["discount_pct"], x["is_bestseller"]), reverse=True)
    chosen = verified_candidates[0]
    print(f"\n[SEÇİLEN ÜRÜN] {chosen['store']} | %{chosen['discount_pct']} | {chosen['url']}")
    return chosen


def enrich_product_text(product: dict) -> dict:
    try:
        client = genai.Client(api_key=os.environ["GEMINI_API_KEY"])
        prompt = f"""
        Tekil Ürün: {product['title']}
        Mağaza: {product['store']}
        Güncel Fiyat: {product['price']}
        Sayfadaki Liste/Karşılaştırma Fiyatı: {product['old_price']} (%{product['discount_pct']} fark)

        KURALLAR:
        - Fiyat veya teknik özellik uydurma.
        - "Son 30 günün en düşüğü" veya "tarihi dip" gibi kanıtlanmamış ifadeler kullanma.
        - İndirimi yalnızca mağaza sayfasındaki liste fiyatına göre ifade et.

        SADECE JSON dön:
        {{
          "headline": "Ürünü anlatan 2 veya 3 kelimelik vurucu Türkçe başlık (Ör: EVDE KAHVE KEYFİ)",
          "badge": "sayfada %{product['discount_pct']} indirim",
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
        product["full_caption"] = f"{cap}\n\n🔗 Ürün linki profilde!\n\n{tags} #tanıtım"
    except Exception as exc:
        print(f"[UYARI] Metin üretimi fallback kullanıyor: {exc}")
        product["headline"] = "GÜNÜN FIRSAT ÜRÜNÜ"
        product["badge"] = f"SAYFADA %{product['discount_pct']} İNDİRİM"
        product["full_caption"] = (
            f"🔥 {product['title']} şimdi {product['store']} mağazasında "
            f"{product['old_price']} yerine {product['price']}!\n\n"
            f"🔗 Ürün linki profilde!\n\n#indirim #fırsat #kampanya #keşfet #tanıtım"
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
    fbtn = load_font(bold_path, 38)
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

    draw.rounded_rectangle([65, 390, W - 65, 1375], radius=55, fill=(255, 255, 255))
    draw.rounded_rectangle([180, 435, W - 180, 935], radius=30, fill=(255, 255, 255), outline=(235, 235, 238), width=3)

    cover = product["pil_img"].copy()
    cover.thumbnail((680, 470), Image.Resampling.LANCZOS)
    bg.paste(cover, ((W - cover.width) // 2, 435 + (500 - cover.height) // 2))

    title_lines = textwrap.wrap(product["title"], width=34)[:2]
    draw.text((W // 2, 995), title_lines[0], fill=(30, 30, 35), font=ftitle, anchor="mm")
    if len(title_lines) > 1:
        draw.text((W // 2, 1045), title_lines[1], fill=(30, 30, 35), font=ftitle, anchor="mm")

    # Sayfadaki eski/liste fiyatı (üzeri çizili)
    old_txt = product["old_price"]
    bbox = draw.textbbox((W // 2, 1112), old_txt, font=fold, anchor="mm")
    draw.text((W // 2, 1112), old_txt, fill=(135, 135, 145), font=fold, anchor="mm")
    draw.line([(bbox[0] - 8, 1112), (bbox[2] + 8, 1112)], fill=(135, 135, 145), width=3)

    draw.text((W // 2, 1188), product["price"], fill=(232, 68, 42), font=fprice, anchor="mm")
    draw.rounded_rectangle([200, 1265, W - 200, 1332], radius=32, fill=(253, 237, 232))
    draw.text((W // 2, 1298), product["badge"].upper(), fill=(216, 67, 21), font=fpill, anchor="mm")

    draw.rounded_rectangle([210, 1430, W - 210, 1535], radius=52, fill=(32, 24, 24))
    draw.text((W // 2, 1482), "ÜRÜN LİNKİ PROFİLDE", fill=(255, 255, 255), font=fbtn, anchor="mm")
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


def main():
    log_environment()
    history = load_history()
    chosen = get_single_product(history)
    if not chosen:
        return

    chosen = enrich_product_text(chosen)
    story_path, reel_path = create_media(chosen)
    print(f"[MEDYA OK] {story_path} ve {reel_path} oluşturuldu.")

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
        return

    published = publisher.publish_instagram_media(
        story_path=story_path,
        reel_path=reel_path,
        product_url=chosen["url"],
        caption=chosen["full_caption"],
        title=chosen["title"],
    )
    if published:
        history.append(chosen["url"])
        save_history(history)
        print("[YAYIN OK] Story ve Reels yayınlandı, history.json güncellendi.")
    else:
        print("[YAYIN UYARI] Yayın tamamlanamadığı için history.json güncellenmedi.")


if __name__ == "__main__":
    main()
