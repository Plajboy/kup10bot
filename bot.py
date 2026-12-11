import html
import importlib.metadata
import json
import os
import random
import re
import shutil
import subprocess
import textwrap
from html.parser import HTMLParser
from io import BytesIO
from pathlib import Path
from urllib.parse import quote_plus, urljoin, urlparse

import imageio_ffmpeg
import requests
from google import genai
from PIL import Image, ImageDraw, ImageFont

import publisher

# ==============================================================================
# TEST MODU:
# False -> Canlı yayın yapar (Tıklanabilir linkli Hikaye + Reels).
# True  -> Paylaşım yapmaz, sadece konsolda test çıktısı gösterir.
# ==============================================================================
TEST_MODE = False

HISTORY_FILE = "history.json"
GEMINI_MODEL = os.environ.get("GEMINI_MODEL", "gemini-3.5-flash-lite")
MIN_DISCOUNT_PCT = 10
MAX_DISCOUNT_PCT = 85

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
)

PRODUCT_URL_RE = re.compile(r"^https://www\.hepsiburada\.com/[^?#]+-(?:p|pm)-[a-z0-9]+$", re.I)
TL_PRICE_RE = re.compile(r"(\d{1,3}(?:\.\d{3})*(?:,\d{1,2})?|\d+(?:,\d{1,2})?)\s*(?:TL|₺)", re.I)
VOID_TAGS = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "param", "source", "track", "wbr"}

DEAL_PAGES = [
    ("Hepsiburada Süper Fiyatlar", "https://www.hepsiburada.com/super-fiyat-super-teklif"),
    ("Hepsiburada Günün Fırsatı", "https://www.hepsiburada.com/gunun-firsati-teklifi"),
]

SEARCH_TOPICS = [
    "spor ayakkabı",
    "sırt çantası",
    "güneş kremi",
    "parfüm",
    "termos",
    "bluetooth kulaklık",
    "kahve makinesi",
    "blender seti",
    "tava seti",
    "saç kurutma makinesi",
    "powerbank",
    "akıllı saat",
    "dikey süpürge",
    "airfryer",
    "oyuncu kulaklık",
    "kamp sandalyesi",
    "nevresim takımı",
    "cilt bakım serumu",
]


def log_system_ready():
    try:
        ig_ver = importlib.metadata.version("instagrapi")
    except Exception:
        ig_ver = "YÜKLÜ DEĞİL!"
    print(f"[SİSTEM] TEST_MODE      : {TEST_MODE}")
    print(f"[SİSTEM] instagrapi     : {ig_ver}")
    print(f"[SİSTEM] GEMINI_API_KEY : {'TANIMLI' if os.getenv('GEMINI_API_KEY') else 'EKSİK'}")
    print(f"[SİSTEM] IG_SESSIONID   : {'TANIMLI' if os.getenv('IG_SESSIONID') else 'EKSİK'}")
    print(f"[SİSTEM] IG_ACCESS_TOKEN: {'TANIMLI' if os.getenv('IG_ACCESS_TOKEN') else 'EKSİK'}")
    print(f"[SİSTEM] IG_USER_ID     : {'TANIMLI' if os.getenv('IG_USER_ID') else 'EKSİK'}")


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


def fetch_dom_with_chrome(url: str, timeout: int = 45) -> str:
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
            "--virtual-time-budget=7000",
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


def extract_tl_prices(text: str) -> list[float]:
    clean = re.sub(r"\s+", " ", html.unescape(text or ""))
    clean = re.sub(r"\s*,\s*", ",", clean)
    prices = []
    for m in TL_PRICE_RE.finditer(clean):
        val = parse_tr_number(m.group(1))
        if val and val >= 10:
            prices.append(val)
    return prices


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


class ListingCardParser(HTMLParser):
    """Yalnızca gerçek ürün kartlarını (<li> ve ürün <a> bloklarını) ayırır; sayfa afişlerini dışarıda bırakır."""

    def __init__(self):
        super().__init__()
        self.li_stack = []
        self.a_stack = []
        self.li_cards = []
        self.a_cards = []

    def handle_starttag(self, tag, attrs):
        t = tag.lower()
        if t in VOID_TAGS:
            return
        attr_map = {k.lower(): (v or "") for k, v in attrs}
        if t == "li":
            self.li_stack.append({"urls": set(), "text": []})
        elif t == "a":
            href = attr_map.get("href", "")
            prod_url = ""
            if href and "adservice.hepsiburada.com" not in href and "redirect" not in href.lower():
                full = clean_url(urljoin("https://www.hepsiburada.com", href))
                if full and PRODUCT_URL_RE.match(full):
                    prod_url = full
                    if self.li_stack:
                        self.li_stack[-1]["urls"].add(full)
            self.a_stack.append({"url": prod_url, "text": []})

    def handle_data(self, data):
        if not data or not data.strip():
            return
        if self.li_stack:
            self.li_stack[-1]["text"].append(data)
        if self.a_stack and self.a_stack[-1]["url"]:
            self.a_stack[-1]["text"].append(data)

    def handle_endtag(self, tag):
        t = tag.lower()
        if t == "li" and self.li_stack:
            item = self.li_stack.pop()
            if len(item["urls"]) == 1:
                self.li_cards.append((next(iter(item["urls"])), " ".join(item["text"])))
        elif t == "a" and self.a_stack:
            item = self.a_stack.pop()
            if item["url"]:
                self.a_cards.append((item["url"], " ".join(item["text"])))


def score_card_discount(card_text: str) -> int:
    """Kartın kendi metninde gerçek >=%10 indirim sinyali varsa puan döndürür."""
    txt = re.sub(r"\s+", " ", card_text or "").strip()
    prices = extract_tl_prices(txt)
    if not prices:
        return -1  # Fiyatı olmayan afiş/menü linki

    best_pct = 0
    for p_str in re.findall(r"%\s*(\d{1,2})", txt):
        p = int(p_str)
        if MIN_DISCOUNT_PCT <= p <= MAX_DISCOUNT_PCT and p > best_pct:
            best_pct = p

    # Kartta birden fazla fiyat varsa (eski + yeni veya liste + sepette) oran hesapla
    unique_prices = sorted(set(prices))
    if len(unique_prices) >= 2:
        low_p, high_p = unique_prices[0], unique_prices[-1]
        if high_p > low_p:
            calc_pct = round(((high_p - low_p) / high_p) * 100)
            if MIN_DISCOUNT_PCT <= calc_pct <= MAX_DISCOUNT_PCT and calc_pct > best_pct:
                best_pct = calc_pct

    if best_pct >= MIN_DISCOUNT_PCT:
        return best_pct
    if "sepette" in txt.lower():
        return 5
    return 0


def extract_hepsiburada_discounted_urls(listing_dom: str, history_set: set[str]) -> list[str]:
    parser = ListingCardParser()
    parser.feed(listing_dom)

    # Önce tam ürün kartı (<li>) bloklarını, yetersizse ürün <a> bloklarını kullan
    cards = parser.li_cards if len(parser.li_cards) >= 5 else (parser.li_cards + parser.a_cards)
    scored = {}
    for url, txt in cards:
        if url in history_set:
            continue
        sc = score_card_discount(txt)
        if sc < 0:
            continue
        if sc > scored.get(url, -1):
            scored[url] = sc

    strong = [u for u, sc in scored.items() if sc >= MIN_DISCOUNT_PCT]
    medium = [u for u, sc in scored.items() if 0 < sc < MIN_DISCOUNT_PCT]
    others = [u for u, sc in scored.items() if sc == 0]

    # Yüksek indirimli kartları üstte tut, ama çeşitlilik için en iyiler arasında hafif karıştır
    strong.sort(key=lambda u: scored[u], reverse=True)
    top_slice = strong[:12]
    rest_strong = strong[12:]
    random.shuffle(top_slice)
    random.shuffle(medium)
    random.shuffle(others)

    print(f"  Fiyatlı ürün kartı: {len(scored)} | Kartında >=%{MIN_DISCOUNT_PCT} indirim görünen: {len(strong)}")
    return top_slice + rest_strong + medium + others[:3]


class ProductPriceParser(HTMLParser):
    """Ürün detay sayfasındaki iç içe geçmiş data-test-id fiyat etiketlerini eksiksiz okur."""

    TARGET_TIDS = {
        "checkout-price",
        "price-current-price",
        "default-price",
        "final-price",
        "prev-price",
        "price-prev-price",
        "original-price",
    }

    def __init__(self):
        super().__init__()
        self.active = []
        self.captured = {}

    def handle_starttag(self, tag, attrs):
        t = tag.lower()
        if t in VOID_TAGS:
            return
        attr_map = {k.lower(): (v or "") for k, v in attrs}
        tid = attr_map.get("data-test-id", "").strip().lower()
        elem_id = attr_map.get("id", "").strip()

        key = None
        if tid in self.TARGET_TIDS:
            key = tid
        elif elem_id == "originalPrice":
            key = "id:originalPrice"
        elif t == "del":
            key = "tag:del"

        if key:
            self.active.append({"key": key, "tag": t, "depth": 1, "parts": []})
        else:
            for item in self.active:
                if item["tag"] == t:
                    item["depth"] += 1

    def handle_data(self, data):
        if not data or not self.active:
            return
        for item in self.active:
            if len(item["parts"]) < 40:
                item["parts"].append(data)

    def handle_endtag(self, tag):
        t = tag.lower()
        if not self.active:
            return
        for idx in range(len(self.active) - 1, -1, -1):
            item = self.active[idx]
            if item["tag"] == t:
                item["depth"] -= 1
                if item["depth"] <= 0:
                    finished = self.active.pop(idx)
                    txt = re.sub(r"\s+", " ", " ".join(finished["parts"])).strip()
                    if txt:
                        self.captured.setdefault(finished["key"], []).append(txt)


def first_valid_prices(captured: dict, keys: list[str]) -> list[float]:
    for k in keys:
        for txt in captured.get(k, []):
            prices = extract_tl_prices(txt)
            if prices:
                return prices
    return []


def extract_hepsiburada_prices(dom: str, ld_price):
    """Hem liste fiyatı indirimini hem de sepette indirimi ürün sayfasından doğrular."""
    parser = ProductPriceParser()
    parser.feed(dom)
    cap = parser.captured

    checkout_list = first_valid_prices(cap, ["checkout-price"])
    cur_list = first_valid_prices(cap, ["price-current-price", "final-price", "default-price"])
    orig_list = first_valid_prices(cap, ["prev-price", "price-prev-price", "original-price", "id:originalPrice"])
    del_list = first_valid_prices(cap, ["tag:del"])

    dom_checkout = min(checkout_list) if checkout_list else None
    dom_cur = min(cur_list) if cur_list else None
    dom_orig = max(orig_list) if orig_list else (max(del_list) if del_list else None)

    def near_ld(val: float) -> bool:
        return ld_price is None or abs(val - ld_price) <= max(2.0, ld_price * 0.03)

    # 1) Sepette indirim (checkout-price < eski fiyat veya JSON-LD fiyat)
    if dom_checkout and dom_orig and dom_orig > dom_checkout and (near_ld(dom_orig) or near_ld(dom_checkout)):
        return dom_checkout, dom_orig, "sepette-indirim"

    if dom_checkout and ld_price and ld_price > dom_checkout:
        return dom_checkout, ld_price, "sepette-indirim-jsonld"

    # 2) Doğrudan liste fiyatı indirimi
    if dom_cur and dom_orig and dom_orig > dom_cur and (near_ld(dom_cur) or near_ld(dom_orig)):
        return dom_cur, dom_orig, "liste-indirimi"

    # 3) default-price bloğunun içinde hem eski hem yeni fiyat birlikte geçiyorsa
    if len(cur_list) >= 2:
        low_p, high_p = min(cur_list), max(cur_list)
        if high_p > low_p and (near_ld(low_p) or near_ld(high_p)):
            return low_p, high_p, "default-price-çift"

    return None, None, "bulunamadı"


def download_and_validate_image(image_url: str, referer: str):
    if not image_url or not image_url.startswith("https://"):
        return None
    host = (urlparse(image_url).hostname or "").lower()
    if not any(
        host == d or host.endswith("." + d)
        for d in ("productimages.hepsiburada.net", "hepsiburada.net", "hepsiburada.com")
    ):
        return None

    candidates = []
    if "/375/" in image_url:
        candidates.append(image_url.replace("/375/", "/1500/"))
    candidates.append(image_url)

    for cand in candidates:
        try:
            r = requests.get(cand, headers={"User-Agent": USER_AGENT, "Referer": referer}, timeout=15)
            if r.status_code != 200:
                continue
            img = Image.open(BytesIO(r.content))
            img.load()
            if img.width < 200 or img.height < 200:
                continue
            if img.mode in ("RGBA", "LA", "P"):
                img = img.convert("RGBA")
                white = Image.new("RGBA", img.size, (255, 255, 255, 255))
                img = Image.alpha_composite(white, img).convert("RGB")
            else:
                img = img.convert("RGB")
            return img, cand
        except Exception:
            continue
    return None


def inspect_hepsiburada_product(url: str):
    print(f"  [ÜRÜN KONTROL] {url}")
    try:
        dom = fetch_dom_with_chrome(url, timeout=45)
    except Exception as exc:
        print(f"    [ELENDİ] Sayfa açılamadı: {type(exc).__name__}")
        return None

    if len(dom) < 20000:
        print(f"    [ELENDİ] Sayfa içeriği kısa (boyut={len(dom)})")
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
        print("    [ELENDİ] Stok dışı.")
        return None

    cur_price, orig_price, source = extract_hepsiburada_prices(dom, ld_price)
    if not cur_price or not orig_price:
        print("    [ELENDİ] Sayfada doğrulanabilir eski+yeni fiyat ikilisi yok.")
        return None

    discount_pct = round(((orig_price - cur_price) / orig_price) * 100)
    if discount_pct < MIN_DISCOUNT_PCT or discount_pct > MAX_DISCOUNT_PCT:
        print(f"    [ELENDİ] İndirim %{discount_pct} (hedef %{MIN_DISCOUNT_PCT}-%{MAX_DISCOUNT_PCT})")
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
        res_img = download_and_validate_image(cand_url, url)
        if res_img is not None:
            pil_img, chosen_img_url = res_img
            break

    if pil_img is None:
        print("    [ELENDİ] Ürün fotoğrafı indirilemedi.")
        return None

    badge_hint = "sepette indirim" if "sepette" in source else "liste fiyatından indirim"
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
        "badge_hint": badge_hint,
        "image_url": chosen_img_url,
        "pil_img": pil_img,
    }


def get_single_product(history: list[str]):
    history_set = {clean_url(u) for u in history}
    verified = []
    checked_urls = set()

    # Önce fırsat sayfaları, ardından 4 farklı kategori araması
    sources = list(DEAL_PAGES)
    random.shuffle(sources)
    for topic in random.sample(SEARCH_TOPICS, k=4):
        sources.append(
            (
                f"Hepsiburada Arama: '{topic}'",
                f"https://www.hepsiburada.com/ara?q={quote_plus(topic)}",
            )
        )

    for label, list_url in sources:
        print(f"\n=== {label} ===")
        try:
            dom = fetch_dom_with_chrome(list_url, timeout=45)
        except Exception as exc:
            print(f"  [HATA] Liste sayfası açılamadı: {type(exc).__name__}")
            continue

        urls = extract_hepsiburada_discounted_urls(dom, history_set)
        for u in urls[:5]:
            if u in checked_urls:
                continue
            checked_urls.add(u)
            item = inspect_hepsiburada_product(u)
            if item:
                verified.append(item)
                if len(verified) >= 2:
                    break
        if len(verified) >= 2:
            break

    if not verified:
        print("\n[SONUÇ] Doğrulanmış en az %10 indirimli tekil ürün bulunamadı; paylaşım atlandı.")
        return None

    verified.sort(key=lambda x: x["discount_pct"], reverse=True)
    return verified[0]


def enrich_product_text(product: dict) -> dict:
    default_badge = (
        f"SEPETTE %{product['discount_pct']} İNDİRİM"
        if "sepette" in product.get("badge_hint", "")
        else f"SAYFADA %{product['discount_pct']} İNDİRİM"
    )
    try:
        client = genai.Client(api_key=os.environ["GEMINI_API_KEY"])
        prompt = f"""
        Tekil Ürün: {product['title']}
        Mağaza: {product['store']}
        Güncel Fiyat: {product['price']}
        Sayfadaki Eski/Liste Fiyatı: {product['old_price']} (%{product['discount_pct']} {product.get('badge_hint', 'indirim')})

        KURALLAR:
        - Fiyat veya teknik özellik uydurma.
        - "Son 30 günün en düşüğü" gibi kanıtlanmamış ifadeler yazma.
        - SADECE JSON dön:
        {{
          "headline": "Ürünü anlatan 2 veya 3 kelimelik vurucu Türkçe başlık (Ör: EVDE KAHVE KEYFİ)",
          "badge": "{default_badge}",
          "caption": "Bu tekil ürünü ve sayfadaki indirimli fiyatını tanıtan akıcı 2 Türkçe cümle (link yazma)",
          "hashtags": "#indirim #fırsat #kampanya #keşfet #alisveris + ürüne özel 8 Türkçe hashtag"
        }}
        """
        res = client.models.generate_content(model=GEMINI_MODEL, contents=prompt)
        data = extract_json_block(getattr(res, "text", "")) or {}
        product["headline"] = data.get("headline", "GÜNÜN FIRSAT ÜRÜNÜ")
        product["badge"] = data.get("badge", default_badge)
        cap = data.get(
            "caption",
            f"🔥 {product['title']} şimdi {product['store']} mağazasında {product['old_price']} yerine {product['price']}!",
        )
        tags = data.get("hashtags", "#indirim #fırsat #kampanya #keşfet #alisveris #ürünönerisi")
        product["full_caption"] = f"{cap}\n\n🔗 Ürün linki hikayede!\n\n{tags} #tanıtım"
    except Exception as exc:
        print(f"[UYARI] Gemini metin fallback: {type(exc).__name__}")
        product["headline"] = "GÜNÜN FIRSAT ÜRÜNÜ"
        product["badge"] = default_badge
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

    # Tıklanabilir StoryLink etiketi (x=0.5, y=0.76) bu siyah butonun tam ortasına oturur.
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


def publish_story_and_reel(story_path: str, reel_path: str, chosen: dict) -> bool:
    sid = os.environ.get("IG_SESSIONID", "").strip()
    if not sid:
        raise RuntimeError("IG_SESSIONID eksik; tıklanabilir linkli Hikaye paylaşılamaz.")

    from instagrapi import Client
    from instagrapi.types import StoryLink

    print("[YAYIN] 1/2 Tıklanabilir linkli Hikaye yükleniyor...")
    try:
        cl = Client()
        cl.login_by_sessionid(sid)
        cl.photo_upload_to_story(
            Path(story_path),
            links=[StoryLink(webUri=chosen["url"], x=0.5, y=0.76, width=0.45, height=0.07)],
        )
        print("[YAYIN OK] Tıklanabilir linkli Hikaye yayınlandı!")
    except Exception as exc:
        print(f"[HATA] Hikaye paylaşımı başarısız ({type(exc).__name__}: {exc})")
        print("[BİLGİ] IG_SESSIONID süresi dolmuş veya Instagram doğrulama istemiş olabilir. Reels paylaşılmadı.")
        return False

    print("[YAYIN] 2/2 Reels yükleniyor...")
    _, reel_url = publisher.upload_assets(story_path, reel_path)
    token = os.environ["IG_ACCESS_TOKEN"].strip()
    ig_id = os.environ["IG_USER_ID"].strip()

    reel = publisher.checked_json(
        requests.post(
            f"{publisher.GRAPH}/{ig_id}/media",
            data={
                "media_type": "REELS",
                "video_url": reel_url,
                "caption": chosen["full_caption"],
                "share_to_feed": "true",
                "access_token": token,
            },
            timeout=40,
        ),
        "Reels konteyneri oluşturulamadı",
    )
    publisher.poll_container(reel["id"], token)
    reel_result = publisher.publish_container(reel["id"], ig_id, token)
    print("[YAYIN OK] Reels yayınlandı!")
    return bool(reel_result.get("id"))


def main():
    log_system_ready()
    history = load_history()
    chosen = get_single_product(history)
    if not chosen:
        return

    chosen = enrich_product_text(chosen)
    story_path, reel_path = create_media(chosen)
    print(f"\n[MEDYA OK] {story_path} ve {reel_path} oluşturuldu.")
    print(
        f"[SEÇİLEN] {chosen['store']} | {chosen['title']} | "
        f"{chosen['old_price']} -> {chosen['price']} (%{chosen['discount_pct']})"
    )
    print(f"[URL]     {chosen['url']}")

    if TEST_MODE:
        print("[TEST_MODE] Canlı yayın kapalı, işlem burada durdu.")
        return

    if publish_story_and_reel(story_path, reel_path, chosen):
        history.append(chosen["url"])
        save_history(history)
        print("[TAMAMLANDI] Hikaye + Reels yayınlandı ve history.json güncellendi.")


if __name__ == "__main__":
    main()
