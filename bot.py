import base64
import html
import json
import os
import random
import re
import subprocess
import time
from html.parser import HTMLParser
from io import BytesIO
from pathlib import Path
from urllib.parse import parse_qs, unquote, urljoin, urlsplit

import requests
from PIL import Image, ImageDraw, ImageFont
from google import genai

from publisher import publish_instagram_media

HISTORY_FILE = Path("history.json")
USER_AGENT = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)
MAX_HTML_BYTES = 3_000_000
MAX_IMAGE_BYTES = 8_000_000
MIN_DISCOUNT_PERCENT = 10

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


class SkipProduct(Exception):
    """Ürün adayının neden güvenli biçimde atlandığını belirtir."""


class AnchorParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.hrefs = []

    def handle_starttag(self, tag, attrs):
        if tag.lower() == "a":
            attr_map = dict(attrs)
            href = attr_map.get("href")
            if href:
                self.hrefs.append(html.unescape(href))


def domain_allowed(url, domains):
    try:
        host = (urlsplit(url).hostname or "").lower().rstrip(".")
        return any(host == domain or host.endswith("." + domain) for domain in domains)
    except ValueError:
        return False


def safe_get(url, allowed_domains, max_bytes, timeout=20):
    """İzinli hostlarda sınırlı boyutta indirir; dış hosta yönlendirmeyi reddeder."""
    current_url = url
    headers = {"User-Agent": USER_AGENT}

    for _ in range(5):
        if urlsplit(current_url).scheme != "https" or not domain_allowed(current_url, allowed_domains):
            raise ValueError("URL HTTPS değil veya izinli alan adında değil")

        response = requests.get(
            current_url,
            headers=headers,
            timeout=timeout,
            stream=True,
            allow_redirects=False,
        )

        if response.is_redirect or response.is_permanent_redirect:
            location = response.headers.get("Location")
            response.close()
            if not location:
                raise ValueError("Yönlendirme adresi eksik")
            current_url = urljoin(current_url, location)
            continue

        response.raise_for_status()
        content = bytearray()
        for chunk in response.iter_content(64 * 1024):
            if chunk:
                content.extend(chunk)
                if len(content) > max_bytes:
                    response.close()
                    raise ValueError("İçerik boyut sınırını aşıyor")

        final_url = response.url
        content_type = response.headers.get("Content-Type", "")
        response.close()
        if not domain_allowed(final_url, allowed_domains):
            raise ValueError("Son URL izinli alan adı dışında")
        return bytes(content), content_type, final_url

    raise ValueError("Çok fazla yönlendirme")


def load_history():
    if not HISTORY_FILE.exists():
        return []
    try:
        data = json.loads(HISTORY_FILE.read_text(encoding="utf-8"))
        return data if isinstance(data, list) else []
    except (OSError, json.JSONDecodeError):
        print("UYARI: history.json okunamadı; boş geçmişle devam ediliyor.")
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
    if isinstance(value, (int, float)):
        return float(value)

    text = re.sub(r"[^\d,.]", "", str(value or ""))
    if not text:
        return None

    if "," in text and "." in text:
        if text.rfind(",") > text.rfind("."):
            text = text.replace(".", "").replace(",", ".")
        else:
            text = text.replace(",", "")
    elif "," in text:
        text = text.replace(".", "").replace(",", ".")
    elif "." in text:
        left, right = text.rsplit(".", 1)
        if len(right) == 3:
            text = left + right

    try:
        return float(text)
    except ValueError:
        return None


def format_price(value):
    whole = int(value)
    cents = int(round((value - whole) * 100))
    if cents == 100:
        whole += 1
        cents = 0
    return f"{whole:,}".replace(",", ".") + f",{cents:02d} TL"


def extract_meta(raw, names):
    """Meta etiketlerini HTML özniteliklerinin sırasından bağımsız okur."""
    attr_pattern = r"""([a-zA-Z_:.-]+)\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s>]+))"""

    for tag in re.findall(r"<meta\b[^>]*>", raw, re.I):
        attrs = {}
        for match in re.finditer(attr_pattern, tag):
            key = match.group(1).lower()
            value = next((part for part in match.groups()[1:] if part is not None), "")
            attrs[key] = html.unescape(value)

        key = (attrs.get("property") or attrs.get("name") or attrs.get("itemprop") or "").lower()
        if key in names and attrs.get("content"):
            return attrs["content"]
    return None


def extract_prices_from_jsonld(raw):
    prices = []

    def walk(node):
        if isinstance(node, dict):
            if "price" in node:
                value = parse_turkish_money(node.get("price"))
                if value and value > 0:
                    prices.append(value)
            for value in node.values():
                walk(value)
        elif isinstance(node, list):
            for value in node:
                walk(value)

    pattern = r"<script[^>]+type=[\"']application/ld\+json[\"'][^>]*>(.*?)</script>"
    for block in re.findall(pattern, raw, re.I | re.S):
        try:
            walk(json.loads(html.unescape(block)))
        except (json.JSONDecodeError, TypeError):
            continue
    return prices


def extract_current_price(raw):
    prices = extract_prices_from_jsonld(raw)
    if prices:
        return min(prices)

    meta_value = extract_meta(
        raw,
        {"product:price:amount", "og:price:amount", "price", "itemprop:price"},
    )
    parsed = parse_turkish_money(meta_value)
    if parsed and parsed > 0:
        return parsed

    patterns = (
        r'''itemprop=["']price["'][^>]*content=["']([^"']+)''',
        r'''content=["']([^"']+)["'][^>]*itemprop=["']price["']''',
        r'''data-price=["']([\d.,]+)["']''',
    )
    for pattern in patterns:
        match = re.search(pattern, raw, re.I)
        if match:
            parsed = parse_turkish_money(match.group(1))
            if parsed and parsed > 0:
                return parsed
    return None


def extract_previous_price(raw, current_price):
    # Üstü çizili fiyat; HTML içinde etiketler araya girse de metin olarak temizlenir.
    struck_pattern = r"<(?:del|s)\b[^>]*>(.*?)</(?:del|s)>"
    old_prices = []
    for fragment in re.findall(struck_pattern, raw, re.I | re.S):
        value = parse_turkish_money(clean_text(fragment))
        if value and value > current_price:
            old_prices.append(value)

    # Bazı mağazalar eski fiyatı data-* özniteliğinde saklar.
    explicit_old_price_patterns = (
        r'''data-(?:old|original|list|price-before)-price=["']([\d.,]+)["']''',
        r'''data-(?:old|original|list|price-before)=["']([\d.,]+)["']''',
    )
    for pattern in explicit_old_price_patterns:
        for value_text in re.findall(pattern, raw, re.I):
            value = parse_turkish_money(value_text)
            if value and value > current_price:
                old_prices.append(value)

    # Eski fiyat sınıfı açıkça işaretlenmiş HTML öğelerinde aranır.
    marked_old_price_pattern = (
        r'''<(?:span|div|p)[^>]*(?:class|data-testid)=["'][^"']*'''
        r'''(?:old|original|list|market|previous|before)[^"']*["'][^>]*>'''
        r'''(.*?)</(?:span|div|p)>'''
    )
    for fragment in re.findall(marked_old_price_pattern, raw, re.I | re.S):
        value = parse_turkish_money(clean_text(fragment))
        if value and value > current_price:
            old_prices.append(value)

    if old_prices:
        return min(old_prices)
    return None


def decode_bing_url(url):
    url = html.unescape(url)
    parsed = urlsplit(url)
    if (parsed.hostname or "").lower().endswith("bing.com"):
        params = parse_qs(parsed.query)
        encoded = params.get("u", [""])[0]
        if encoded.startswith("a1"):
            try:
                padding = "=" * (-len(encoded[2:]) % 4)
                decoded = base64.urlsafe_b64decode(encoded[2:] + padding).decode("utf-8")
                if decoded.startswith("http"):
                    return decoded
            except Exception:
                pass
    return unquote(url)


def search_product_urls(store_domain, topic):
    providers = [
        (
            "Bing",
            "https://www.bing.com/search",
            {"q": f"site:{store_domain} {topic}"},
        ),
        (
            "DuckDuckGo",
            "https://html.duckduckgo.com/html/",
            {"q": f"site:{store_domain} {topic}"},
        ),
    ]

    found_urls = []

    for provider_name, endpoint, params in providers:
        try:
            response = requests.get(
                endpoint,
                params=params,
                headers={
                    "User-Agent": USER_AGENT,
                    "Accept-Language": "tr-TR,tr;q=0.9,en;q=0.8",
                },
                timeout=20,
            )
            response.raise_for_status()
            raw = html.unescape(response.text)

            parser = AnchorParser()
            parser.feed(raw)
            candidates = list(parser.hrefs)
            candidates.extend(PRODUCT_URL_RE.findall(raw))

            for href in candidates:
                candidate = urljoin(endpoint, href)
                parsed = urlsplit(candidate)
                host = (parsed.hostname or "").lower()

                if "duckduckgo.com" in host:
                    target = parse_qs(parsed.query).get("uddg", [""])[0]
                    if target:
                        candidate = unquote(target)

                candidate = decode_bing_url(candidate)
                candidate = html.unescape(candidate).replace("&amp;", "&")

                match = PRODUCT_URL_RE.search(candidate)
                if match:
                    product_url = match.group(0).rstrip(".,);]")
                    if domain_allowed(product_url, (store_domain,)):
                        found_urls.append(product_url)
                        continue

                final = urlsplit(candidate)
                path = final.path.lower()
                if not domain_allowed(candidate, (store_domain,)):
                    continue

                looks_like_product = (
                    "/dp/" in path
                    or "/gp/product/" in path
                    or "/urun/" in path
                    or "-p-" in path
                    or "-pm-" in path
                )
                if looks_like_product:
                    found_urls.append(candidate.split("#", 1)[0])

            found_urls = list(dict.fromkeys(found_urls))
            print(
                f"    {provider_name}: HTTP {response.status_code}, "
                f"{len(found_urls)} ürün URL'si"
            )

            if found_urls:
                break

            page_title = re.search(
                r"<title[^>]*>(.*?)</title>", raw, re.I | re.S
            )
            if page_title:
                print(
                    f"    {provider_name} sayfa başlığı: "
                    f"{clean_text(page_title.group(1))[:120]}"
                )

        except requests.RequestException as exc:
            print(
                f"    {provider_name} arama isteği başarısız: "
                f"{type(exc).__name__}: {str(exc)[:160]}"
            )

    return list(dict.fromkeys(found_urls))


def extract_product(url, store):
    raw_bytes, _, _ = safe_get(url, STORE_DOMAINS[store], MAX_HTML_BYTES)
    raw = raw_bytes.decode("utf-8", errors="replace")

    title = extract_meta(raw, {"og:title", "twitter:title"})
    image_url = extract_meta(raw, {"og:image", "twitter:image"})
    if not title:
        raise SkipProduct("ürün başlığı meta etiketinde yok")
    if not image_url:
        raise SkipProduct("ürün görseli meta etiketinde yok")

    title = clean_text(title)
    title = re.sub(
        r"\s*[-|]\s*(Trendyol|Hepsiburada|Amazon\.com\.tr|n11|Pazarama).*$",
        "", title, flags=re.I,
    ).strip()
    if len(title) < 6:
        raise SkipProduct("başlık çok kısa")

    current = extract_current_price(raw)
    if not current:
        raise SkipProduct("güncel fiyat bulunamadı")

    previous = extract_previous_price(raw, current)
    if not previous:
        raise SkipProduct("karşılaştırılabilir eski fiyat bulunamadı")

    discount = (previous - current) / previous * 100
    if discount < MIN_DISCOUNT_PERCENT:
        raise SkipProduct(f"indirim %{discount:.1f}; alt sınır %{MIN_DISCOUNT_PERCENT}")

    bestseller = BESTSELLER_RE.search(clean_text(raw))
    sales_signal = bestseller.group(0) if bestseller else ""

    if not image_url.startswith("https://") or not domain_allowed(image_url, IMAGE_DOMAINS):
        raise SkipProduct("görsel URL'si izinli hostta değil")

    image_bytes, content_type, _ = safe_get(image_url, IMAGE_DOMAINS, MAX_IMAGE_BYTES)
    if not content_type.lower().startswith("image/"):
        raise SkipProduct("görsel sunucusu image/* döndürmedi")

    try:
        image = Image.open(BytesIO(image_bytes))
        image.verify()
        image = Image.open(BytesIO(image_bytes)).convert("RGB")
        if image.width < 150 or image.height < 150:
            raise SkipProduct("görsel çözünürlüğü düşük")
        if image.width * image.height > 25_000_000:
            raise SkipProduct("görsel piksel sınırını aşıyor")
    except SkipProduct:
        raise
    except Exception as exc:
        raise SkipProduct(f"görsel açılamadı: {type(exc).__name__}") from exc

    return {
        "store": store,
        "title": title,
        "url": url,
        "image": image,
        "current": current,
        "previous": previous,
        "discount": round(discount),
        "sales_signal": sales_signal,
    }


def _response_data(response):
    try:
        return response.model_dump(mode="json")
    except Exception:
        try:
            return response.model_dump()
        except Exception:
            return {}


def _response_text(response, data):
    text = getattr(response, "output_text", "") or ""
    if text:
        return text.strip()
    blocks = []
    for step in data.get("steps", []) if isinstance(data, dict) else []:
        if not isinstance(step, dict) or step.get("type") != "model_output":
            continue
        for block in step.get("content", []):
            if isinstance(block, dict) and block.get("type") == "text":
                blocks.append(block.get("text", ""))
    return "\n".join(blocks).strip()


def _cited_urls(node):
    urls = set()
    if isinstance(node, dict):
        if node.get("type") == "url_citation" and node.get("url"):
            urls.add(str(node["url"]))
        for value in node.values():
            urls.update(_cited_urls(value))
    elif isinstance(node, list):
        for value in node:
            urls.update(_cited_urls(value))
    return urls


def _same_page(url_a, url_b):
    try:
        a, b = urlsplit(url_a), urlsplit(url_b)
        host_a = (a.hostname or "").lower().removeprefix("www.")
        host_b = (b.hostname or "").lower().removeprefix("www.")
        return host_a == host_b and a.path.rstrip("/") == b.path.rstrip("/")
    except ValueError:
        return False


def _specific_product_page(url, store):
    if not domain_allowed(url, STORE_DOMAINS[store]):
        return False
    parsed = urlsplit(url)
    path = parsed.path.lower()
    if not path or path == "/":
        return False
    if any(part in path for part in ("/arama", "/search", "/sr", "/kategori", "/campaign", "/kampanya")):
        return False
    if store == "Amazon TR":
        return bool(re.search(r"/(?:dp|gp/product)/[a-z0-9]{10}", path, re.I))
    if store == "Trendyol":
        return bool(re.search(r"-p-\d+", path))
    if store == "n11":
        return "/urun/" in path
    if store == "Hepsiburada":
        return bool(re.search(r"-p(?:m)?-[a-z0-9]+", path))
    if store == "Pazarama":
        return "/urun/" in path or bool(re.search(r"-p-[a-z0-9]+", path))
    return False


def _money_values_in_text(text):
    pattern = r"(?<!\d)(?:\d{1,3}(?:[.\s]\d{3})+|\d+)(?:,\d{1,2})?\s*(?:₺|TL)"
    values = []
    for match in re.finditer(pattern, str(text or ""), re.I):
        value = parse_turkish_money(match.group(0))
        if value and value > 0:
            values.append(value)
    return values


def _json_from_model(text):
    cleaned = re.sub(r"^```(?:json)?\s*|\s*```$", "", text.strip(), flags=re.I)
    start, end = cleaned.find("{"), cleaned.rfind("}")
    if start < 0 or end <= start:
        raise ValueError("Gemini JSON nesnesi döndürmedi")
    return json.loads(cleaned[start:end + 1])


def find_candidates(history):
    """Google Search ile ürün bulur; URL Context ve sayfa alıntıları olmadan paylaşmaz."""
    client = genai.Client(api_key=os.environ["GEMINI_API_KEY"])
    topic = random.choice(PRODUCT_TOPICS)
    stores = list(STORE_DOMAINS)
    search_prompt = f"""
Türkiye'de şu beş mağazanın her birinde ayrı ayrı Google Search yap: {', '.join(stores)}.
Arama konusu: {topic}. Her mağaza için en fazla bir güncel, tekil ürün sayfası bul.
Ürün detay URL'si ver; mağazanın arama/kategori sayfasını, ana sayfayı veya yönlendirme linkini verme.
Ürün sayfasında indirim işareti veya eski fiyat gösterildiği görünen adayları öncele. Fiyat uydurma; fiyatları ikinci adımda sayfa üzerinden denetleyeceğiz.
Yalnız JSON döndür: {{"candidates":[{{"store":"...","title":"...","url":"https://..."}}]}}.
"""
    try:
        search_response = client.interactions.create(
            model="gemini-2.5-flash",
            input=search_prompt,
            tools=[{"type": "google_search"}],
        )
    except Exception as exc:
        print(f"Gemini Google Search başarısız: {type(exc).__name__}: {str(exc)[:220]}")
        return []

    search_data = _response_data(search_response)
    try:
        search_payload = _json_from_model(_response_text(search_response, search_data))
    except Exception as exc:
        print(f"Gemini arama sonucu okunamadı: {exc}")
        return []

    search_citations = _cited_urls(search_data)
    page_candidates = []
    seen = set()
    for item in search_payload.get("candidates", []):
        if not isinstance(item, dict):
            continue
        store = item.get("store")
        url = str(item.get("url", "")).strip()
        title = clean_text(item.get("title", ""))
        if store not in STORE_DOMAINS or len(title) < 6 or not _specific_product_page(url, store):
            print("    ATLANDI: mağaza alan adı veya tekil ürün URL'si geçersiz")
            continue
        if not any(_same_page(url, cited) for cited in search_citations):
            print(f"    ATLANDI: arama sonucu kaynak atfında yok ({store})")
            continue
        if url in history or url in seen:
            continue
        seen.add(url)
        page_candidates.append({"store": store, "title": title, "url": url})

    if not page_candidates:
        print(f"Tarama özeti: konu={topic}, kaynaklı tekil ürün URL'si=0, doğrulanmış aday=0")
        return []

    verify_prompt = f"""
Yalnız aşağıdaki ürün URL'lerini URL Context ile aç ve her sayfayı ayrı denetle. Google Search kullanma.
Bir URL'ye erişemediysen, ürün sayfası değilse veya kanıt sayfada açıkça görünmüyorsa o ürünü sonuçtan çıkar.
Güncel fiyatı ve üzeri çizili ya da açıkça liste/eski fiyat olarak etiketlenmiş fiyatı sayfadan aynen alıntıla. Alıntı içinde fiyat ve TL/₺ açıkça yer alsın. Alıntıdan rakamı bulamıyorsan ürünü çıkar.
İndirim en az %10 olmalı. Stokta olmayan ürünü çıkar. Sayfada bulunmayan fiyatı, stok bilgisini veya çok-satan iddiasını üretme.
og:image adresini sayfadan aynen al. Her mağaza için en fazla bir ürün döndür.
Ürün URL'leri: {json.dumps(page_candidates, ensure_ascii=False)}
Yalnız JSON döndür: {{"candidates":[{{"store":"...","title":"...","url":"https://...","current_price":"... TL","previous_price":"... TL","current_quote":"...","previous_quote":"...","image_url":"https://...","bestseller_evidence":""}}]}}.
"""
    try:
        verify_response = client.interactions.create(
            model="gemini-2.5-flash",
            input=verify_prompt,
            tools=[{"type": "url_context"}],
        )
    except Exception as exc:
        print(f"Gemini URL Context fiyat denetimi başarısız: {type(exc).__name__}: {str(exc)[:220]}")
        return []

    verify_data = _response_data(verify_response)
    try:
        verify_payload = _json_from_model(_response_text(verify_response, verify_data))
    except Exception as exc:
        print(f"Gemini fiyat denetimi sonucu okunamadı: {exc}")
        return []

    citations = _cited_urls(verify_data)
    candidates = []
    for item in verify_payload.get("candidates", []):
        if not isinstance(item, dict):
            continue
        store = item.get("store")
        url = str(item.get("url", "")).strip()
        title = clean_text(item.get("title", ""))
        if store not in STORE_DOMAINS or not _specific_product_page(url, store):
            print("    ATLANDI: mağaza alan adı veya tekil ürün URL'si doğrulanmadı")
            continue
        if not any(_same_page(url, known.get("url", "")) and store == known.get("store") for known in page_candidates):
            print(f"    ATLANDI: URL arama aşamasında bulunmamıştı ({store})")
            continue
        if not any(_same_page(url, cited) for cited in citations):
            print(f"    ATLANDI: URL Context kaynak atfı yok ({store})")
            continue

        current = parse_turkish_money(item.get("current_price"))
        previous = parse_turkish_money(item.get("previous_price"))
        current_quote = str(item.get("current_quote", ""))
        previous_quote = str(item.get("previous_quote", ""))
        if not current or not previous or previous <= current:
            print(f"    ATLANDI: güncel/eski fiyat değerleri geçersiz ({store})")
            continue
        if not any(abs(value - current) < 0.02 for value in _money_values_in_text(current_quote)):
            print(f"    ATLANDI: güncel fiyat sayfa alıntısıyla eşleşmiyor ({store})")
            continue
        if not any(abs(value - previous) < 0.02 for value in _money_values_in_text(previous_quote)):
            print(f"    ATLANDI: eski fiyat sayfa alıntısıyla eşleşmiyor ({store})")
            continue
        discount = (previous - current) / previous * 100
        if discount < MIN_DISCOUNT_PERCENT:
            print(f"    ATLANDI: doğrulanan indirim %{discount:.1f}, gereken en az %{MIN_DISCOUNT_PERCENT}")
            continue
        if len(title) < 6:
            print(f"    ATLANDI: ürün başlığı yok ({store})")
            continue

        image_url = str(item.get("image_url", "")).strip()
        if not image_url.startswith("https://") or not domain_allowed(image_url, IMAGE_DOMAINS):
            print(f"    ATLANDI: ürün görseli izinli CDN alanında değil ({store})")
            continue
        try:
            image_bytes, content_type, _ = safe_get(image_url, IMAGE_DOMAINS, MAX_IMAGE_BYTES)
            if not content_type.lower().startswith("image/"):
                raise ValueError("CDN image/* döndürmedi")
            image = Image.open(BytesIO(image_bytes))
            image.verify()
            image = Image.open(BytesIO(image_bytes)).convert("RGB")
            if image.width < 150 or image.height < 150 or image.width * image.height > 25_000_000:
                raise ValueError("görsel boyutları uygun değil")
        except Exception as exc:
            print(f"    ATLANDI: ürün görseli doğrulanamadı ({type(exc).__name__})")
            continue

        bestseller_evidence = clean_text(item.get("bestseller_evidence", ""))
        sales_signal = bestseller_evidence if BESTSELLER_RE.search(bestseller_evidence) else ""
        candidates.append({
            "store": store, "title": title, "url": url, "image": image,
            "current": current, "previous": previous, "discount": round(discount),
            "sales_signal": sales_signal,
        })
        marker = "çok satan ibaresi var" if sales_signal else "çok satan bilgisi yok"
        print(f"    DOĞRULANMIŞ ADAY: {store}, %{discount:.1f}, {marker}")

    print(f"Tarama özeti: konu={topic}, bulunan ürün sayfası={len(page_candidates)}, URL Context atfı={len(citations)}, doğrulanmış aday={len(candidates)}")
    return candidates


def make_copy(product):
    fallback = {
        "headline": "GÜNÜN ÜRÜNÜ",
        "caption": (
            f"{product['title']} için mağaza sayfasında %{product['discount']} fiyat farkı görünüyor. "
            "Güncel koşulları ürün sayfasından kontrol edebilirsin."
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
Sayfadaki fiyat farkı: %{product['discount']}
Satış sinyali: {product['sales_signal'] or 'sayfada bulunamadı'}

Alanlar:
headline: 2-3 kelimelik kısa başlık; doğrulanmamış iddia ekleme.
caption: Ürünü tanıtan iki cümle; fiyat veya özellik uydurma.
hashtags: En fazla 8 Türkçe hashtag; #tanıtım dahil olsun.
"""
        result = client.models.generate_content(
            model="gemini-2.5-flash",
            contents=prompt,
        )
        data = json.loads(
            result.text.strip().replace("```json", "").replace("```", "").strip()
        )

        headline = clean_text(data.get("headline", ""))[:60] or fallback["headline"]
        caption = clean_text(data.get("caption", ""))[:500] or fallback["caption"]
        tags = " ".join(re.findall(r"#[\wçğıöşüÇĞİÖŞÜ]+", str(data.get("hashtags", ""))))[:300]
        if not tags:
            tags = fallback["hashtags"]
        if "#tanıtım" not in tags.lower():
            tags += " #tanıtım"
        return headline, caption, tags
    except Exception as exc:
        print(f"Gemini metin üretimi atlandı: {type(exc).__name__}")
        return fallback["headline"], fallback["caption"], fallback["hashtags"]


def load_font(size):
    font_path = "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"
    try:
        return ImageFont.truetype(font_path, size)
    except OSError:
        return ImageFont.load_default()


def fit_font(draw, text, max_width, size, minimum=24):
    current_size = size
    while current_size > minimum:
        font = load_font(current_size)
        if draw.textbbox((0, 0), text, font=font)[2] <= max_width:
            return font
        current_size -= 2
    return load_font(minimum)


def make_media(product, headline):
    width, height = 1080, 1920
    canvas = Image.new("RGB", (width, height))
    draw = ImageDraw.Draw(canvas)
    top, middle, bottom = (255, 148, 26), (252, 82, 48), (229, 36, 53)

    for y in range(height):
        if y < height // 2:
            ratio, color_a, color_b = y / (height // 2), top, middle
        else:
            ratio, color_a, color_b = (y - height // 2) / (height // 2), middle, bottom
        color = tuple(int(color_a[i] + (color_b[i] - color_a[i]) * ratio) for i in range(3))
        draw.line((0, y, width, y), fill=color)

    draw.rounded_rectangle((55, 65, 420, 150), radius=38, fill=(214, 72, 24))
    draw.text((237, 108), "kup10 indirim", font=load_font(34), fill="white", anchor="mm")
    draw.rounded_rectangle((700, 65, 1025, 150), radius=38, fill="white")
    draw.text(
        (862, 108), product["store"],
        font=fit_font(draw, product["store"], 290, 34),
        fill=(210, 70, 40), anchor="mm",
    )

    draw.text(
        (540, 265), headline.upper(),
        font=fit_font(draw, headline.upper(), 950, 58, 36),
        fill="white", anchor="mm",
    )
    draw.rounded_rectangle((60, 390, 1020, 1370), radius=50, fill="white")

    product_image = product["image"].copy()
    product_image.thumbnail((690, 500), Image.Resampling.LANCZOS)
    canvas.paste(product_image, ((width - product_image.width) // 2, 445))

    title = product["title"][:100]
    draw.text(
        (540, 1010), title,
        font=fit_font(draw, title, 850, 42, 28),
        fill=(28, 28, 32), anchor="mm",
    )

    current_text = format_price(product["current"])
    draw.text(
        (540, 1140), current_text,
        font=fit_font(draw, current_text, 700, 70, 40),
        fill=(232, 50, 58), anchor="mm",
    )

    previous_text = format_price(product["previous"])
    previous_font = load_font(36)
    draw.text((540, 1210), previous_text, font=previous_font, fill=(115, 115, 115), anchor="mm")
    old_box = draw.textbbox((540, 1210), previous_text, font=previous_font, anchor="mm")
    draw.line((old_box[0], 1220, old_box[2], 1220), fill=(115, 115, 115), width=3)

    badge = f"Sayfa fiyatına göre %{product['discount']} indirim"
    draw.rounded_rectangle((210, 1260, 870, 1325), radius=30, fill=(255, 238, 232))
    draw.text(
        (540, 1293), badge,
        font=fit_font(draw, badge, 600, 31, 22),
        fill=(195, 55, 35), anchor="mm",
    )

    cta = "ÜRÜN LİNKİ PROFİLDE"
    draw.rounded_rectangle((220, 1440, 860, 1555), radius=54, fill=(32, 24, 24))
    draw.text(
        (540, 1498), cta,
        font=fit_font(draw, cta, 590, 40, 28),
        fill="white", anchor="mm",
    )
    draw.text((540, 1820), "#tanıtım", font=load_font(28), fill="white", anchor="mm")

    story_path, reel_path = "story.jpg", "reel.mp4"
    canvas.save(story_path, "JPEG", quality=94, optimize=True)

    import imageio_ffmpeg
    ffmpeg = imageio_ffmpeg.get_ffmpeg_exe()
    subprocess.run(
        [
            ffmpeg, "-y", "-loop", "1", "-i", story_path,
            "-t", "7", "-r", "30",
            "-vf", "scale=1080:1920,format=yuv420p",
            "-c:v", "libx264", "-preset", "veryfast",
            "-movflags", "+faststart", reel_path,
        ],
        check=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    return story_path, reel_path


def main():
    history = set(load_history())
    candidates = find_candidates(history)

    if not candidates:
        print("Uygun ürün adayı bulunmadı; paylaşım yapılmadı.")
        return

    # İndirimli adaylar arasından en yüksek fiyat farkını seç.
    # Çok satan sinyali olanlar eşit indirimde öne alınır.
    candidates.sort(
        key=lambda item: (item["discount"], bool(item["sales_signal"])),
        reverse=True,
    )
    product = candidates[0]
    headline, caption, hashtags = make_copy(product)

    print(
        "Seçilen ürün:", product["store"], product["title"],
        format_price(product["current"]), f"%{product['discount']}",
    )
    if product["sales_signal"]:
        print("Satış sinyali:", product["sales_signal"])
    else:
        print("Not: Ürün sayfasında çok-satan sinyali bulunmadı.")

    story_path, reel_path = make_media(product, headline)
    full_caption = f"{caption}\n\n🔗 Ürün linki profilde!\n\n{hashtags} #tanıtım"

    success = publish_instagram_media(
        story_path=story_path,
        reel_path=reel_path,
        product_url=product["url"],
        caption=full_caption,
        title=product["title"],
    )

    if success:
        history = list(history)
        history.append(product["url"])
        save_history(history)
        print("Hikâye ve Reels yayınlandı.")
    else:
        print("Yayınlama tamamlanmadı; ürün geçmişe eklenmedi.")


if __name__ == "__main__":
    main()
