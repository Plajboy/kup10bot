import html
import json
import os
import random
import re
import subprocess
import time
from io import BytesIO
from pathlib import Path
from urllib.parse import urljoin, urlsplit

import requests
from PIL import Image, ImageDraw, ImageFont
from google import genai

from publisher import publish_instagram_media

HISTORY_FILE = Path("history.json")
PRODUCT_TOPICS = [
    "kablosuz kulaklık", "robot süpürge", "akıllı saat", "kahve makinesi",
    "airfryer", "yürüyüş bandı", "spor ayakkabı", "kadın çanta",
    "erkek mont", "saç kurutma makinesi", "blender seti", "dikey süpürge",
]

STORE_DOMAINS = {
    "Trendyol": ("trendyol.com",),
    "Hepsiburada": ("hepsiburada.com",),
    "Amazon TR": ("amazon.com.tr",),
    "n11": ("n11.com",),
    "Pazarama": ("pazarama.com",),
}
IMAGE_DOMAINS = (
    "trendyol.com", "dsmcdn.com", "hepsiburada.com", "hepsiburada.net",
    "amazon.com.tr", "media-amazon.com", "ssl-images-amazon.com",
    "n11.com", "n11scdn.akamaized.net", "pazarama.com",
)
USER_AGENT = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)
MAX_HTML_BYTES = 3_000_000
MAX_IMAGE_BYTES = 8_000_000
MIN_DISCOUNT_PERCENT = 10

PRODUCT_URL_RE = re.compile(
    r"https?://(?:www\.)?(?:"
    r"trendyol\.com/[^\"'\s<>]+?-p-\d+|"
    r"hepsiburada\.com/[^\"'\s<>]+?-pm-[A-Z0-9]+|"
    r"amazon\.com\.tr/[^\"'\s<>]+/dp/[A-Z0-9]{10}|"
    r"n11\.com/urun/[^\"'\s<>]+|"
    r"pazarama\.com/[^\"'\s<>]+?-p-[A-Z0-9]+"
    r")",
    re.I,
)
BESTSELLER_RE = re.compile(r"\b(çok satan|en çok satan|bestseller)\b", re.I)


def domain_allowed(url, domains):
    try:
        host = (urlsplit(url).hostname or "").lower().rstrip(".")
        return any(host == d or host.endswith("." + d) for d in domains)
    except ValueError:
        return False


def safe_get(url, allowed_domains, max_bytes, timeout=20):
    """İzinli alan adları dışına yönlendirme yapmadan sınırlı boyutta içerik indirir."""
    current = url
    headers = {"User-Agent": USER_AGENT}
    for _ in range(5):
        if urlsplit(current).scheme != "https" or not domain_allowed(current, allowed_domains):
            raise ValueError("URL HTTPS değil veya izinli alan adına ait değil")

        response = requests.get(
            current, headers=headers, timeout=timeout, stream=True,
            allow_redirects=False,
        )
        if response.is_redirect or response.is_permanent_redirect:
            location = response.headers.get("Location")
            response.close()
            if not location:
                raise ValueError("Yönlendirme adresi eksik")
            current = urljoin(current, location)
            continue

        response.raise_for_status()
        data = bytearray()
        for chunk in response.iter_content(64 * 1024):
            if not chunk:
                continue
            data.extend(chunk)
            if len(data) > max_bytes:
                response.close()
                raise ValueError("İndirilen dosya izin verilen boyutu aşıyor")
        final_url = response.url
        content_type = response.headers.get("Content-Type", "")
        response.close()
        if not domain_allowed(final_url, allowed_domains):
            raise ValueError("Son URL izinli alan adı dışında")
        return bytes(data), content_type, final_url

    raise ValueError("Çok fazla yönlendirme")


def load_history():
    if not HISTORY_FILE.exists():
        return []
    try:
        data = json.loads(HISTORY_FILE.read_text(encoding="utf-8"))
        return data if isinstance(data, list) else []
    except (OSError, json.JSONDecodeError):
        print("history.json okunamadı; güvenli biçimde boş geçmiş kullanılıyor.")
        return []


def save_history(history):
    HISTORY_FILE.write_text(
        json.dumps(history[-500:], ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )


def clean_text(value):
    value = html.unescape(re.sub(r"<[^>]+>", " ", value or ""))
    return re.sub(r"\s+", " ", value).strip()


def parse_turkish_money(value):
    """6.499,90 TL, 6499,90 TL veya 6499 TL biçimlerini sayıya çevirir."""
    if isinstance(value, (int, float)):
        return float(value)
    text = re.sub(r"[^\d,\.]", "", str(value or ""))
    if not text:
        return None
    if "," in text:
        text = text.replace(".", "").replace(",", ".")
    elif text.count(".") == 1:
        left, right = text.split(".")
        text = left + right if len(right) == 3 else text
    else:
        text = text.replace(".", "")
    try:
        return float(text)
    except ValueError:
        return None


def format_price(value):
    whole = int(value)
    cents = int(round((value - whole) * 100))
    return f"{whole:,}".replace(",", ".") + f",{cents:02d} TL"


def parse_jsonld_prices(raw):
    found = []

    def walk(obj):
        if isinstance(obj, dict):
            typ = obj.get("@type", "")
            types = typ if isinstance(typ, list) else [typ]
            if any(str(t).lower() == "offer" for t in types) or "price" in obj:
                price = parse_turkish_money(obj.get("price"))
                if price and price > 0:
                    found.append(price)
            for value in obj.values():
                walk(value)
        elif isinstance(obj, list):
            for value in obj:
                walk(value)

    for block in re.findall(
        r"<script[^>]+type=[\"']application/ld\+json[\"'][^>]*>(.*?)</script>",
        raw, re.I | re.S,
    ):
        try:
            walk(json.loads(html.unescape(block)))
        except (json.JSONDecodeError, TypeError):
            continue
    return found


def extract_meta(raw, names):
    for tag in re.findall(r"<meta\b[^>]*>", raw, re.I):
        attrs = {
            k.lower(): html.unescape(v)
            for k, _, v in re.findall(
                r"""([a-zA-Z_:.-]+)\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s>]+))""",
                tag,
            )
            for v in [next((x for x in (v,)), "")]
        }
        # HTML attribute parsing without assumptions about attribute order.
        attrs = {}
        for match in re.finditer(
            r"""([a-zA-Z_:.-]+)\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s>]+))""", tag
        ):
            attrs[match.group(1).lower()] = html.unescape(
                next(x for x in match.groups()[1:] if x is not None)
            )
        key = (attrs.get("property") or attrs.get("name") or attrs.get("itemprop") or "").lower()
        if key in names and attrs.get("content"):
            return attrs["content"]
    return None


def extract_product(url, store):
    allowed = STORE_DOMAINS[store]
    raw_bytes, _, _ = safe_get(url, allowed, MAX_HTML_BYTES)
    raw = raw_bytes.decode("utf-8", errors="replace")

    title = extract_meta(raw, {"og:title", "twitter:title"})
    image_url = extract_meta(raw, {"og:image", "twitter:image"})
    if not title or not image_url:
        return None

    title = clean_text(title)
    title = re.sub(
        r"\s*[-|]\s*(Trendyol|Hepsiburada|Amazon\.com\.tr|n11|Pazarama).*$",
        "", title, flags=re.I,
    ).strip()
    if len(title) < 6:
        return None

    # Güncel fiyat: ürün sayfasının JSON-LD Offer/price alanlarından alınır.
    prices = parse_jsonld_prices(raw)
    current = min(prices) if prices else None
    if current is None:
        raw_price = extract_meta(
            raw, {"product:price:amount", "og:price:amount", "price", "itemprop:price"}
        )
        current = parse_turkish_money(raw_price)
    if not current or current <= 0:
        return None

    # Önceki fiyat yalnızca üstü çizili <del>/<s> etiketlerinden kabul edilir.
    old_values = []
    for struck in re.findall(r"<(?:del|s)\b[^>]*>(.*?)</(?:del|s)>", raw, re.I | re.S):
        value = parse_turkish_money(clean_text(struck))
        if value and value > current:
            old_values.append(value)
    if not old_values:
        return None
    previous = min(old_values)

    discount = (previous - current) / previous * 100
    if discount < MIN_DISCOUNT_PERCENT:
        return None

    # Satış/popülerlik iddiası yalnızca ürün sayfasında açık sinyal varsa kullanılır.
    page_text = clean_text(raw)
    best_match = BESTSELLER_RE.search(page_text)
    if not best_match:
        return None

    if not image_url.startswith("https://") or not domain_allowed(image_url, IMAGE_DOMAINS):
        return None
    img_bytes, content_type, _ = safe_get(image_url, IMAGE_DOMAINS, MAX_IMAGE_BYTES, timeout=20)
    if not content_type.lower().startswith("image/"):
        return None
    try:
        image = Image.open(BytesIO(img_bytes))
        image.verify()
        image = Image.open(BytesIO(img_bytes)).convert("RGB")
        if image.width < 150 or image.height < 150 or image.width * image.height > 25_000_000:
            return None
    except Exception:
        return None

    return {
        "store": store,
        "title": title,
        "url": url,
        "image": image,
        "current": current,
        "previous": previous,
        "discount": round(discount),
        "sales_signal": best_match.group(0),
    }


def find_candidates(history):
    candidates = []
    domains = list(STORE_DOMAINS.items())
    topics = random.sample(PRODUCT_TOPICS, min(3, len(PRODUCT_TOPICS)))

    for topic in topics:
        for store, store_domains in domains:
            domain = store_domains[0]
            try:
                response = requests.get(
                    "https://www.bing.com/search",
                    params={"q": f"site:{domain} {topic}"},
                    headers={"User-Agent": USER_AGENT},
                    timeout=15,
                )
                response.raise_for_status()
                found = list(dict.fromkeys(PRODUCT_URL_RE.findall(html.unescape(response.text))))
            except requests.RequestException as exc:
                print("Arama başarısız:", store, exc)
                continue

            for url in found[:3]:
                url = url.rstrip(".,);]")
                if url in history or not domain_allowed(url, store_domains):
                    continue
                try:
                    product = extract_product(url, store)
                    if product:
                        candidates.append(product)
                except Exception as exc:
                    print("Ürün doğrulanamadı:", store, type(exc).__name__)
                time.sleep(1)

    return candidates


def make_copy(product):
    fallback = {
        "headline": "GERÇEK FİYAT FIRSATI",
        "caption": (
            f"{product['title']} için sayfada %{product['discount']} fiyat farkı görünüyor. "
            f"Ürünü ve güncel koşulları mağaza sayfasından inceleyebilirsin."
        ),
        "hashtags": "#indirim #fırsat #alışveriş #ürünönerisi #tanıtım",
    }
    try:
        client = genai.Client(api_key=os.environ["GEMINI_API_KEY"])
        prompt = f"""
Sadece JSON ver. Türkçe yaz.
Ürün: {product['title']}
Mağaza: {product['store']}
Güncel fiyat: {format_price(product['current'])}
Önceki fiyat: {format_price(product['previous'])}
Doğrulanmış indirim: %{product['discount']}
Doğrulanmış ürün sayfası sinyali: {product['sales_signal']}

JSON alanları:
headline: 2-3 kelime, ürünü anlatan kısa başlık. İndirim/satış iddiası ekleme.
caption: ürünü tanıtan 2 cümle. Fiyat ve link uydurma.
hashtags: en fazla 8 Türkçe hashtag. #tanıtım dahil.
"""
        result = client.models.generate_content(
            model="gemini-2.5-flash", contents=prompt
        )
        data = json.loads(
            result.text.strip().replace("```json", "").replace("```", "").strip()
        )
        headline = clean_text(data.get("headline", ""))[:60] or fallback["headline"]
        caption = clean_text(data.get("caption", ""))[:500] or fallback["caption"]
        tags = data.get("hashtags", fallback["hashtags"])
        tags = " ".join(re.findall(r"#[\wçğıöşüÇĞİÖŞÜ]+", str(tags)))[:300]
        if "#tanıtım" not in tags.lower():
            tags += " #tanıtım"
        return headline, caption, tags
    except Exception as exc:
        print("Gemini metin üretimi kullanılamadı; sabit metin kullanılacak:", type(exc).__name__)
        return fallback["headline"], fallback["caption"], fallback["hashtags"]


def load_font(size):
    path = "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"
    try:
        return ImageFont.truetype(path, size)
    except OSError:
        return ImageFont.load_default()


def fit_font(draw, text, max_width, size, minimum=24):
    while size > minimum:
        font = load_font(size)
        if draw.textbbox((0, 0), text, font=font)[2] <= max_width:
            return font
        size -= 2
    return load_font(minimum)


def make_media(product, headline):
    width, height = 1080, 1920
    img = Image.new("RGB", (width, height))
    draw = ImageDraw.Draw(img)

    top = (255, 148, 26)
    middle = (252, 82, 48)
    bottom = (229, 36, 53)
    for y in range(height):
        if y < height // 2:
            ratio, a, b = y / (height // 2), top, middle
        else:
            ratio, a, b = (y - height // 2) / (height // 2), middle, bottom
        color = tuple(int(a[i] + (b[i] - a[i]) * ratio) for i in range(3))
        draw.line((0, y, width, y), fill=color)

    draw.rounded_rectangle((55, 65, 420, 150), radius=38, fill=(214, 72, 24))
    draw.text((237, 108), "kup10 indirim", font=load_font(34), fill="white", anchor="mm")
    draw.rounded_rectangle((700, 65, 1025, 150), radius=38, fill="white")
    draw.text(
        (862, 108), product["store"], font=fit_font(draw, product["store"], 290, 34),
        fill=(210, 70, 40), anchor="mm",
    )

    headline = headline.upper()
    draw.text(
        (540, 265), headline, font=fit_font(draw, headline, 950, 58, 36),
        fill="white", anchor="mm",
    )

    draw.rounded_rectangle((60, 390, 1020, 1370), radius=50, fill="white")
    product_image = product["image"].copy()
    product_image.thumbnail((690, 500), Image.Resampling.LANCZOS)
    img.paste(product_image, ((width - product_image.width) // 2, 445))

    title = product["title"][:100]
    draw.text((540, 1010), title, font=fit_font(draw, title, 850, 42, 28),
              fill=(28, 28, 32), anchor="mm")

    draw.text((540, 1140), format_price(product["current"]),
              font=fit_font(draw, format_price(product["current"]), 700, 70, 40),
              fill=(232, 50, 58), anchor="mm")
    old_text = format_price(product["previous"])
    old_font = load_font(36)
    draw.text((540, 1210), old_text, font=old_font, fill=(115, 115, 115), anchor="mm")
    old_box = draw.textbbox((540, 1210), old_text, font=old_font, anchor="mm")
    draw.line((old_box[0], 1220, old_box[2], 1220), fill=(115, 115, 115), width=3)

    badge = f"Sayfa fiyatına göre %{product['discount']} indirim"
    draw.rounded_rectangle((210, 1260, 870, 1325), radius=30, fill=(255, 238, 232))
    draw.text((540, 1293), badge, font=fit_font(draw, badge, 600, 31, 22),
              fill=(195, 55, 35), anchor="mm")

    cta = "ÜRÜN LİNKİ PROFİLDE"
    draw.rounded_rectangle((220, 1440, 860, 1555), radius=54, fill=(32, 24, 24))
    draw.text((540, 1498), cta, font=fit_font(draw, cta, 590, 40, 28),
              fill="white", anchor="mm")
    draw.text((540, 1820), "#tanıtım", font=load_font(28), fill="white", anchor="mm")

    story_path = "story.jpg"
    reel_path = "reel.mp4"
    img.save(story_path, "JPEG", quality=94, optimize=True)

    ffmpeg = __import__("imageio_ffmpeg").get_ffmpeg_exe()
    subprocess.run(
        [
            ffmpeg, "-y", "-loop", "1", "-i", story_path,
            "-t", "7", "-r", "30", "-vf", "scale=1080:1920,format=yuv420p",
            "-c:v", "libx264", "-preset", "veryfast", "-movflags", "+faststart",
            reel_path,
        ],
        check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    return story_path, reel_path


def main():
    history = load_history()
    candidates = find_candidates(set(history))
    if not candidates:
        print("Doğrulanmış indirim ve çok satan sinyali bulunan ürün yok; paylaşım yapılmadı.")
        return

    # En yüksek doğrulanmış indirimli ürünü seç.
    candidates.sort(key=lambda p: p["discount"], reverse=True)
    product = candidates[0]
    headline, caption, hashtags = make_copy(product)

    product["headline"] = headline
    product["badge"] = f"Sayfa fiyatına göre %{product['discount']} indirim"
    print(
        "Seçilen ürün:", product["store"], product["title"],
        format_price(product["current"]), f"%{product['discount']}",
    )

    story_path, reel_path = make_media(product, headline)
    full_caption = (
        f"{caption}\n\n🔗 Ürün linki profilde!\n\n{hashtags} #tanıtım"
    )

    success = publish_instagram_media(
        story_path=story_path,
        reel_path=reel_path,
        product_url=product["url"],
        caption=full_caption,
        title=product["title"],
    )
    if success:
        history.append(product["url"])
        save_history(history)
        print("Hikâye ve Reels yayınlandı.")
    else:
        print("Yayınlama tamamlanmadı; geçmişe eklenmedi.")


if __name__ == "__main__":
    main()
