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
MAX_DISCOUNT_PCT = 65

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
)

PRODUCT_URL_RE = re.compile(r"^https://www\.hepsiburada\.com/[^?#]+-(?:p|pm)-[a-z0-9]+$", re.I)
TL_PRICE_RE = re.compile(r"(\d{1,3}(?:\.\d{3})*(?:,\d{1,2})?|\d+(?:,\d{1,2})?)\s*(?:TL|₺)", re.I)
PLAIN_PRICE_RE = re.compile(r"^\s*(\d{1,3}(?:\.\d{3})*(?:,\d{1,2})?|\d+(?:,\d{1,2})?)\s*(?:TL|₺)?\s*$", re.I)
VOID_TAGS = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "param", "source", "track", "wbr"}

NOISE_PRICE_PATTERNS = [
    re.compile(r"\d+\s*[x×]\s*\d[\d.,]*\s*(?:TL|₺)?", re.I),
    re.compile(
        r"(?:kazanc\w*|tasarruf\w*|kupon\w*|hepsipara|kargo|puan|iade)\s*"
        r"(?:gör|fırsatı|indirimi|tutarı)?\s*[:\-]?\s*\d[\d.,]*\s*(?:TL|₺)?",
        re.I,
    ),
    re.compile(
        r"\d[\d.,]*\s*(?:TL|₺)\s*(?:kazan\w*|indirim|kupon|hepsipara|kargo|puan|üzeri|altı|iade|tasarruf|taksit)",
        re.I,
    ),
]

STORE_HASHTAGS = {
    "Hepsiburada": "#hepsiburada",
    "Trendyol": "#trendyol",
    "Amazon TR": "#amazontr",
    "n11": "#n11",
    "Pazarama": "#pazarama",
}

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
    "koşu ayakkabısı",
    "tost makinesi",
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


def sanitize_price_text(text: str) -> str:
    clean = re.sub(r"\s+", " ", html.unescape(text or "")).strip()
    clean = re.sub(r"\s*,\s*", ",", clean)
    for pat in NOISE_PRICE_PATTERNS:
        clean = pat.sub(" ", clean)
    return re.sub(r"\s+", " ", clean).strip()


def extract_tl_prices(text: str, allow_plain: bool = False) -> list[float]:
    clean = sanitize_price_text(text)
    if not clean:
        return []
    prices = []
    for m in TL_PRICE_RE.finditer(clean):
        val = parse_tr_number(m.group(1))
        if val and val >= 10:
            prices.append(val)
    if not prices and allow_plain and len(clean) <= 30 and "%" not in clean:
        low = clean.lower()
        if not any(w in low for w in ("taksit", "kazanc", "kupon", "kargo", "hepsipara", "puan")):
            m2 = PLAIN_PRICE_RE.match(clean)
            if m2:
                val = parse_tr_number(m2.group(1))
                if val and val >= 10:
                    prices.append(val)
    return prices


def format_tr_price(price: float) -> str:
    cents = int(round(price * 100))
    if cents % 100 == 0:
        formatted = f"{cents // 100:,}".replace(",", ".")
    else:
        formatted = f"{cents / 100:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")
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


def extract_hepsiburada_discounted_urls(listing_dom: str, history_set: set[str]) -> list[str]:
    m_title = re.search(r"<title[^>]*>(.*?)</title>", listing_dom or "", flags=re.I | re.S)
    page_title = strip_tags(m_title.group(1))[:65] if m_title else "(başlık yok)"
    print(f"  Sayfa boyutu: {len(listing_dom)} | Başlık: '{page_title}'")

    body_dom = re.sub(r"<header\b[^>]*>.*?</header>", " ", listing_dom, flags=re.I | re.S)
    body_dom = re.sub(r"<nav\b[^>]*>.*?</nav>", " ", body_dom, flags=re.I | re.S)
    body_dom = re.sub(r"<footer\b[^>]*>.*?</footer>", " ", body_dom, flags=re.I | re.S)

    def collect_scored(html_src: str) -> dict[str, int]:
        found = {}
        for m in re.finditer(r'href=["\']([^"\']+)["\']', html_src, flags=re.I):
            raw_href = m.group(1)
            if "adservice.hepsiburada.com" in raw_href or "redirect" in raw_href.lower():
                continue
            full = clean_url(urljoin("https://www.hepsiburada.com", raw_href))
            if not full or full in history_set or not PRODUCT_URL_RE.match(full):
                continue

            snippet = html_src[m.end() : min(len(html_src), m.end() + 2200)]
            next_prod = re.search(r'href=["\'][^"\']+-(?:p|pm)-[a-z0-9]+', snippet, flags=re.I)
            if next_prod and next_prod.start() > 150:
                snippet = snippet[: next_prod.start()]

            score = 0
            text_snip = strip_tags(snippet)

            for p_str in re.findall(r"%\s*(\d{2})", text_snip):
                p = int(p_str)
                if MIN_DISCOUNT_PCT <= p <= MAX_DISCOUNT_PCT:
                    score = max(score, p)

            prices = sorted(set(extract_tl_prices(text_snip)))
            if len(prices) >= 2:
                calc_pct = round(((prices[-1] - prices[0]) / prices[-1]) * 100)
                if MIN_DISCOUNT_PCT <= calc_pct <= MAX_DISCOUNT_PCT:
                    score = max(score, calc_pct)

            if score == 0 and any(k in snippet.lower() for k in ("prev-price", "checkout-price", "sepette", "premium ile")):
                score = 5

            if score > found.get(full, -1):
                found[full] = score
        return found

    scored = collect_scored(body_dom)
    if len(scored) < 5:
        scored = collect_scored(listing_dom)

    for m_dr in re.finditer(r'"discountRate"\s*:\s*(\d{2})', listing_dom):
        rate = int(m_dr.group(1))
        if not (MIN_DISCOUNT_PCT <= rate <= MAX_DISCOUNT_PCT):
            continue
        win = listing_dom[max(0, m_dr.start() - 700) : min(len(listing_dom), m_dr.end() + 700)]
        for u in list(scored.keys()):
            sku = u.rsplit("-", 1)[-1]
            if len(sku) >= 8 and sku in win and rate > scored[u]:
                scored[u] = rate

    hot = [u for u, sc in scored.items() if sc >= MIN_DISCOUNT_PCT]
    warm = [u for u, sc in scored.items() if 0 < sc < MIN_DISCOUNT_PCT]
    normal = [u for u, sc in scored.items() if sc == 0]

    hot.sort(key=lambda u: scored[u], reverse=True)
    top_hot = hot[:12]
    rest_hot = hot[12:]
    random.shuffle(top_hot)
    random.shuffle(warm)
    random.shuffle(normal)

    print(f"  Toplam tekil ürün: {len(scored)} | >=%{MIN_DISCOUNT_PCT} indirim sinyali: {len(hot)}")
    return top_hot + rest_hot + warm + normal


class ProductPriceParser(HTMLParser):
    """Ürün sayfasındaki gerçek fiyat etiketlerini okur; buton içindeki 'Kazancımı gör' metinlerini atlar."""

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
        self.button_depth = 0

    def handle_starttag(self, tag, attrs):
        t = tag.lower()
        if t in VOID_TAGS:
            return
        attr_map = {k.lower(): (v or "") for k, v in attrs}
        tid = attr_map.get("data-test-id", "").strip().lower()
        elem_id = attr_map.get("id", "").strip()

        if t == "button":
            self.button_depth += 1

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
        if not data or not self.active or self.button_depth > 0:
            return
        for item in self.active:
            if len(item["parts"]) < 40:
                item["parts"].append(data)

    def handle_endtag(self, tag):
        t = tag.lower()
        if t == "button" and self.button_depth > 0:
            self.button_depth -= 1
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


def first_single_price(captured: dict, keys: list[str]):
    for k in keys:
        for txt in captured.get(k, []):
            prices = extract_tl_prices(txt, allow_plain=True)
            if prices:
                return prices[0]
    return None


def extract_page_traps_and_premium(dom: str):
    m_anchor = re.search(r'data-test-id=["\'](?:default-price|price-current-price|checkout-price)["\']', dom, flags=re.I)
    if m_anchor:
        region_html = dom[max(0, m_anchor.start() - 1200) : min(len(dom), m_anchor.end() + 6000)]
    else:
        region_html = dom[:60000]

    region_txt = re.sub(r"\s*,\s*", ",", strip_tags(region_html))

    savings = set()
    for m in re.finditer(r"kazanc\w*\s*(?:gör)?\s*[:\-]?\s*(\d[\d.,]*)\s*(?:TL|₺)", region_txt, flags=re.I):
        v = parse_tr_number(m.group(1))
        if v:
            savings.add(v)
    for m in re.finditer(r"(\d[\d.,]*)\s*(?:TL|₺)\s*(?:kazan\w*|kupon)", region_txt, flags=re.I):
        v = parse_tr_number(m.group(1))
        if v:
            savings.add(v)

    installments = set()
    for m in re.finditer(r"\d+\s*[x×]\s*(\d[\d.,]*)\s*(?:TL|₺)", region_txt, flags=re.I):
        v = parse_tr_number(m.group(1))
        if v:
            installments.add(v)

    premium_price = None
    m_prem = re.search(
        r"Premium\s+ile\s+(\d{1,3}(?:\.\d{3})*(?:,\d{1,2})?|\d+(?:,\d{1,2})?)\s*(?:TL|₺)",
        region_txt,
        flags=re.I,
    )
    if m_prem:
        premium_price = parse_tr_number(m_prem.group(1))

    return savings, installments, premium_price


def validate_price_pair(cur: float, orig: float, ld_price, savings: set[float], installments: set[float]) -> bool:
    if not cur or not orig or orig <= cur or cur < 25:
        return False

    if ld_price:
        near_cur = abs(cur - ld_price) <= max(2.0, ld_price * 0.03)
        near_orig = abs(orig - ld_price) <= max(2.0, ld_price * 0.03)
        if not (near_cur or near_orig):
            return False
        if cur < ld_price * 0.35:
            return False

    diff = orig - cur
    for s_val in savings:
        if abs(cur - s_val) <= max(2.0, s_val * 0.02) and abs(diff - s_val) > max(3.0, s_val * 0.03):
            print(f"    [GÜVENLİK] {cur} TL kazanç tutarı ({s_val} TL) ile çakıştı, reddedildi.")
            return False

    for inst_val in installments:
        if abs(cur - inst_val) <= 1.0 and (ld_price is None or abs(cur - ld_price) > 2.0):
            print(f"    [GÜVENLİK] {cur} TL taksit tutarı ({inst_val} TL) ile çakıştı, reddedildi.")
            return False

    pct = round(((orig - cur) / orig) * 100)
    if pct < MIN_DISCOUNT_PCT or pct > MAX_DISCOUNT_PCT:
        return False

    return True


def extract_hepsiburada_prices(dom: str, ld_price):
    parser = ProductPriceParser()
    parser.feed(dom)
    cap = parser.captured

    savings, installments, premium_price = extract_page_traps_and_premium(dom)

    dom_checkout = first_single_price(cap, ["checkout-price"])
    dom_cur = first_single_price(cap, ["price-current-price", "final-price", "default-price"])
    dom_orig = first_single_price(cap, ["prev-price", "price-prev-price", "original-price", "id:originalPrice"])
    dom_del = first_single_price(cap, ["tag:del"])
    if dom_orig is None:
        dom_orig = dom_del

    candidates = []
    if dom_checkout and dom_orig and dom_orig > dom_checkout:
        candidates.append((dom_checkout, dom_orig, "sepette-indirim"))
    if dom_checkout and ld_price and ld_price > dom_checkout:
        candidates.append((dom_checkout, ld_price, "sepette-indirim-jsonld"))

    if dom_cur and dom_orig and dom_orig > dom_cur:
        candidates.append((dom_cur, dom_orig, "liste-indirimi"))
    if ld_price and dom_orig and dom_orig > ld_price:
        candidates.append((ld_price, dom_orig, "jsonld+eski-fiyat"))

    base_price = dom_cur or ld_price
    if premium_price and base_price and base_price > premium_price:
        candidates.append((premium_price, base_price, "premium-indirim"))

    for cur, orig, src in candidates:
        if validate_price_pair(cur, orig, ld_price, savings, installments):
            return cur, orig, src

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

    if "sepette" in source:
        badge_hint = "sepette indirim"
    elif "premium" in source:
        badge_hint = "premium ile indirim"
    else:
        badge_hint = "liste fiyatından indirim"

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

    sources = []
    for topic in random.sample(SEARCH_TOPICS, k=4):
        sources.append(
            (
                f"Hepsiburada Arama: '{topic}'",
                f"https://www.hepsiburada.com/ara?q={quote_plus(topic)}",
            )
        )
    sources.append(("Hepsiburada Günün Fırsatı", "https://www.hepsiburada.com/gunun-firsati-teklifi"))

    for label, list_url in sources:
        print(f"\n=== {label} ===")
        try:
            dom = fetch_dom_with_chrome(list_url, timeout=45)
        except Exception as exc:
            print(f"  [HATA] Liste sayfası açılamadı: {type(exc).__name__}")
            continue

        urls = extract_hepsiburada_discounted_urls(dom, history_set)
        for u in urls[:6]:
            if u in checked_urls:
                continue
            checked_urls.add(u)
            item = inspect_hepsiburada_product(u)
            if item:
                verified.append(item)
                if len(verified) >= 2:
                    break
        if verified:
            break

    if not verified:
        print("\n[SONUÇ] Doğrulanmış en az %10 indirimli tekil ürün bulunamadı; paylaşım atlandı.")
        return None

    verified.sort(key=lambda x: x["discount_pct"], reverse=True)
    return verified[0]


def merge_viral_hashtags(raw_tags: str, store_name: str) -> str:
    base = [
        "#keşfet",
        "#keşfetteyiz",
        "#indirim",
        "#fırsat",
        "#kampanya",
        "#indirimhaberleri",
        "#fırsatürünleri",
        "#alışveriş",
    ]
    store_tag = STORE_HASHTAGS.get(store_name)
    if store_tag:
        base.append(store_tag)

    extracted = re.findall(r"#[A-Za-z0-9_ÇĞİÖŞÜçğıöşü]+", raw_tags or "")
    final = []
    seen = set()
    for tag in base + extracted:
        low = tag.lower()
        if low in ("#tanıtım", "#tanitim"):
            continue
        if low not in seen:
            seen.add(low)
            final.append(tag)
        if len(final) >= 19:
            break
    final.append("#tanıtım")
    return " ".join(final)


def enrich_product_text(product: dict) -> dict:
    hint = product.get("badge_hint", "")
    if "sepette" in hint:
        default_badge = f"Sepette %{product['discount_pct']} indirim"
    elif "premium" in hint:
        default_badge = f"Premium ile %{product['discount_pct']} indirim"
    else:
        default_badge = f"Sayfada %{product['discount_pct']} indirim"

    try:
        client = genai.Client(api_key=os.environ["GEMINI_API_KEY"])
        prompt = f"""
        Sen Türkiye'de yüksek izlenen Instagram Reels indirim içerikleri üreten bir uzmansın.
        Tekil Ürün: {product['title']}
        Mağaza: {product['store']}
        Güncel Fiyat: {product['price']}
        Sayfadaki Eski/Liste Fiyatı: {product['old_price']} ({default_badge})

        KURALLAR:
        - Fiyat veya teknik özellik uydurma.
        - "Son 30 günün en düşüğü" gibi kanıtlanmamış iddialar yazma.
        - SADECE JSON dön:
        {{
          "headline": "Ürünü anlatan 3-5 kelimelik, 2 satıra sığacak çok vurucu Türkçe afiş başlığı (Ör: KOŞU KONFORUNDA BÜYÜK İNDİRİM)",
          "caption": "Reels izleyenleri durduracak, ürünü ve sayfadaki fiyat avantajını anlatan akıcı 2 Türkçe cümle (link yazma)",
          "hashtags": "Bu ürüne, markasına, kullanım alanına ve hedef kitlesine özel Instagram Türkiye'de en çok görüntülenme ve keşfet getiren 10 adet Türkçe hashtag (sadece #etiket şeklinde boşluklu)"
        }}
        """
        res = client.models.generate_content(model=GEMINI_MODEL, contents=prompt)
        data = extract_json_block(getattr(res, "text", "")) or {}
        product["headline"] = data.get("headline", "GÜNÜN FIRSAT ÜRÜNÜ")
        product["badge"] = default_badge
        cap = data.get(
            "caption",
            f"🔥 {product['title']} şimdi {product['store']} mağazasında {product['old_price']} yerine {product['price']}!",
        )
        tags = merge_viral_hashtags(data.get("hashtags", ""), product["store"])
        product["full_caption"] = f"{cap}\n\n🔗 Ürün linki hikayede!\n\n{tags}"
    except Exception as exc:
        print(f"[UYARI] Gemini metin fallback: {type(exc).__name__}")
        product["headline"] = "GÜNÜN FIRSAT ÜRÜNÜ"
        product["badge"] = default_badge
        tags = merge_viral_hashtags("#ürünönerisi #indirimliürünler #gününfırsatı", product["store"])
        product["full_caption"] = (
            f"🔥 {product['title']} şimdi {product['store']} mağazasında "
            f"{product['old_price']} yerine {product['price']}!\n\n"
            f"🔗 Ürün linki hikayede!\n\n{tags}"
        )
    return product


def load_font(path: str, size: int):
    try:
        return ImageFont.truetype(path, size)
    except Exception:
        return ImageFont.load_default()


def build_gradient_bg(W: int, H: int) -> Image.Image:
    sw, sh = 90, 160
    small = Image.new("RGB", (sw, sh))
    px = small.load()

    tl, tr = (248, 86, 38), (255, 198, 40)
    ml, mr = (246, 78, 54), (252, 134, 42)
    bl, br = (224, 34, 68), (222, 32, 66)

    for y in range(sh):
        vy = y / (sh - 1)
        if vy < 0.5:
            t = vy / 0.5
            left = tuple(tl[i] + (ml[i] - tl[i]) * t for i in range(3))
            right = tuple(tr[i] + (mr[i] - tr[i]) * t for i in range(3))
        else:
            t = (vy - 0.5) / 0.5
            left = tuple(ml[i] + (bl[i] - ml[i]) * t for i in range(3))
            right = tuple(mr[i] + (br[i] - mr[i]) * t for i in range(3))
        for x in range(sw):
            vx = x / (sw - 1)
            px[x, y] = tuple(int(left[i] + (right[i] - left[i]) * vx) for i in range(3))

    return small.resize((W, H), Image.Resampling.BICUBIC)


def apply_watermark(bg: Image.Image, box: tuple[int, int, int, int], font_path: str) -> Image.Image:
    """Ürün fotoğrafı kutusunun ortasına çapraz ve yarı saydam filigran ekler.
    Depoda 'logo.png' dosyası varsa onu, yoksa 'kup10 indirim' yazısını kullanır."""
    x1, y1, x2, y2 = box
    bw, bh = x2 - x1, y2 - y1
    box_layer = Image.new("RGBA", (bw, bh), (0, 0, 0, 0))

    logo_file = Path("logo.png")
    if logo_file.exists():
        try:
            logo = Image.open(logo_file).convert("RGBA")
            logo.thumbnail((int(bw * 0.72), int(bh * 0.45)), Image.Resampling.LANCZOS)
            r, g, b, a = logo.split()
            a = a.point(lambda v: int(v * 0.30))
            logo = Image.merge("RGBA", (r, g, b, a))
            rotated = logo.rotate(28, expand=True, resample=Image.Resampling.BICUBIC)
            temp = Image.new("RGBA", (bw * 2, bh * 2), (0, 0, 0, 0))
            temp.alpha_composite(
                rotated,
                ((temp.width - rotated.width) // 2, (temp.height - rotated.height) // 2),
            )
            cx, cy = temp.width // 2, temp.height // 2
            cropped = temp.crop((cx - bw // 2, cy - bh // 2, cx - bw // 2 + bw, cy - bh // 2 + bh))
            box_layer.alpha_composite(cropped, (0, 0))
            out = bg.convert("RGBA")
            out.alpha_composite(box_layer, (x1, y1))
            return out.convert("RGB")
        except Exception as exc:
            print(f"[UYARI] logo.png okunamadı, metin filigrana geçiliyor: {type(exc).__name__}")

    txt_canvas = Image.new("RGBA", (bw * 2, bh * 2), (0, 0, 0, 0))
    tdraw = ImageDraw.Draw(txt_canvas)
    wm_font = load_font(font_path, 66)
    tdraw.text(
        (bw, bh),
        "kup10 indirim",
        fill=(140, 140, 145, 92),
        font=wm_font,
        anchor="mm",
    )
    rotated = txt_canvas.rotate(28, resample=Image.Resampling.BICUBIC)
    cx, cy = rotated.width // 2, rotated.height // 2
    cropped = rotated.crop((cx - bw // 2, cy - bh // 2, cx - bw // 2 + bw, cy - bh // 2 + bh))
    box_layer.alpha_composite(cropped, (0, 0))

    out = bg.convert("RGBA")
    out.alpha_composite(box_layer, (x1, y1))
    return out.convert("RGB")


def create_media(product: dict):
    W, H = 1080, 1920
    bg = build_gradient_bg(W, H)
    draw = ImageDraw.Draw(bg)

    bold_path = "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"
    reg_path = "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"

    fpill = load_font(bold_path, 32)
    fhead = load_font(bold_path, 56)
    ftitle = load_font(bold_path, 38)
    fbadge = load_font(bold_path, 32)
    fbtn = load_font(bold_path, 34)
    ftag = load_font(reg_path, 26)

    draw.rounded_rectangle([58, 245, 330, 320], radius=37, fill=(204, 65, 32))
    draw.text((194, 282), "kup10 indirim", fill=(255, 255, 255), font=fpill, anchor="mm")

    store_name = str(product.get("store", "Mağaza")).strip()
    sb = draw.textbbox((0, 0), store_name, font=fpill)
    sw = max(195, (sb[2] - sb[0]) + 72)
    sx1 = 1022 - sw
    draw.rounded_rectangle([sx1, 245, 1022, 320], radius=37, fill=(255, 255, 255))
    draw.text(((sx1 + 1022) // 2, 282), store_name, fill=(238, 92, 38), font=fpill, anchor="mm")

    h_lines = textwrap.wrap(product["headline"].upper(), width=22)[:2]
    if len(h_lines) == 1:
        draw.text((W // 2, 430), h_lines[0], fill=(255, 255, 255), font=fhead, anchor="mm")
    else:
        draw.text((W // 2, 395), h_lines[0], fill=(255, 255, 255), font=fhead, anchor="mm")
        draw.text((W // 2, 468), h_lines[1], fill=(255, 255, 255), font=fhead, anchor="mm")

    draw.rounded_rectangle([58, 530, W - 58, 1545], radius=52, fill=(255, 255, 255))

    box_x1, box_y1, box_x2, box_y2 = 235, 570, W - 235, 1140
    draw.rounded_rectangle([box_x1, box_y1, box_x2, box_y2], radius=18, fill=(246, 246, 248))

    cover = product["pil_img"].copy()
    cover.thumbnail((580, 540), Image.Resampling.LANCZOS)
    px_img = (W - cover.width) // 2
    py_img = box_y1 + ((box_y2 - box_y1) - cover.height) // 2
    bg.paste(cover, (px_img, py_img))

    # Ürün fotoğrafının üzerine çapraz yarı saydam filigran bas
    bg = apply_watermark(bg, (box_x1, box_y1, box_x2, box_y2), bold_path)
    draw = ImageDraw.Draw(bg)

    title_lines = textwrap.wrap(product["title"], width=31)[:2]
    if len(title_lines) == 1:
        draw.text((W // 2, 1222), title_lines[0], fill=(26, 26, 30), font=ftitle, anchor="mm")
    else:
        draw.text((W // 2, 1198), title_lines[0], fill=(26, 26, 30), font=ftitle, anchor="mm")
        draw.text((W // 2, 1250), title_lines[1], fill=(26, 26, 30), font=ftitle, anchor="mm")

    cur_txt = product["price"]
    old_txt = product["old_price"]
    fprice = load_font(bold_path, 72)
    fold = load_font(reg_path, 38)
    gap = 24

    cb = draw.textbbox((0, 0), cur_txt, font=fprice)
    ob = draw.textbbox((0, 0), old_txt, font=fold)
    total_w = (cb[2] - cb[0]) + gap + (ob[2] - ob[0])
    if total_w > 860:
        fprice = load_font(bold_path, 58)
        fold = load_font(reg_path, 32)
        cb = draw.textbbox((0, 0), cur_txt, font=fprice)
        ob = draw.textbbox((0, 0), old_txt, font=fold)
        total_w = (cb[2] - cb[0]) + gap + (ob[2] - ob[0])

    cur_w = cb[2] - cb[0]
    old_w = ob[2] - ob[0]
    start_x = (W - total_w) // 2
    price_y = 1352

    draw.text((start_x, price_y), cur_txt, fill=(229, 42, 54), font=fprice, anchor="lm")
    old_x = start_x + cur_w + gap
    old_y = price_y + 10
    draw.text((old_x, old_y), old_txt, fill=(130, 130, 138), font=fold, anchor="lm")
    draw.line([(old_x - 6, old_y), (old_x + old_w + 6, old_y)], fill=(130, 130, 138), width=3)

    badge_txt = product["badge"]
    bb = draw.textbbox((0, 0), badge_txt, font=fbadge)
    bw = min(840, max(440, (bb[2] - bb[0]) + 84))
    bx1 = (W - bw) // 2
    draw.rounded_rectangle([bx1, 1425, bx1 + bw, 1495], radius=35, fill=(253, 238, 234))
    draw.text((W // 2, 1460), badge_txt, fill=(182, 52, 24), font=fbadge, anchor="mm")

    draw.rounded_rectangle([345, 1585, 735, 1680], radius=47, fill=(24, 18, 18))
    draw.text((W // 2, 1632), "ÜRÜNÜ İNCELE", fill=(255, 255, 255), font=fbtn, anchor="mm")

    draw.text((W // 2, 1852), "#tanıtım", fill=(255, 255, 255), font=ftag, anchor="mm")

    story_path, reel_path = "story.jpg", "reel.mp4"
    bg.save(story_path, quality=95)

    ffmpeg = imageio_ffmpeg.get_ffmpeg_exe()
    try:
        subprocess.run(
            [
                ffmpeg,
                "-y",
                "-loop", "1",
                "-i", story_path,
                "-f", "lavfi",
                "-i", "anullsrc=channel_layout=stereo:sample_rate=44100",
                "-c:v", "libx264",
                "-c:a", "aac",
                "-b:a", "128k",
                "-t", "7",
                "-pix_fmt", "yuv420p",
                "-shortest",
                reel_path,
            ],
            check=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    except Exception:
        subprocess.run(
            [
                ffmpeg,
                "-y",
                "-loop", "1",
                "-i", story_path,
                "-c:v", "libx264",
                "-t", "7",
                "-pix_fmt", "yuv420p",
                reel_path,
            ],
            check=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    return story_path, reel_path


def publish_story_and_reel(story_path: str, reel_path: str, chosen: dict) -> tuple[bool, bool]:
    sid = os.environ.get("IG_SESSIONID", "").strip()
    if not sid:
        raise RuntimeError("IG_SESSIONID eksik; tıklanabilir linkli Hikaye paylaşılamaz.")

    from instagrapi import Client
    from instagrapi.types import StoryLink

    story_ok = False
    reel_ok = False
    cl = Client()

    print("[YAYIN] 1/2 Tıklanabilir linkli Hikaye yükleniyor...")
    try:
        cl.login_by_sessionid(sid)
        cl.photo_upload_to_story(
            Path(story_path),
            links=[StoryLink(webUri=chosen["url"], x=0.5, y=0.85, width=0.40, height=0.06)],
        )
        story_ok = True
        print("[YAYIN OK] Tıklanabilir linkli Hikaye yayınlandı!")
    except Exception as exc:
        print(f"[HATA] Hikaye paylaşımı başarısız ({type(exc).__name__}: {exc})")
        print("[BİLGİ] IG_SESSIONID süresi dolmuş veya Instagram doğrulama istemiş olabilir. Reels atlandı.")
        return False, False

    print("[YAYIN] 2/2 Reels yükleniyor (Resmî Meta API deneniyor)...")
    try:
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
        reel_ok = bool(reel_result.get("id"))
        if reel_ok:
            print("[YAYIN OK] Reels (Resmî Meta API ile) yayınlandı!")
    except Exception as exc:
        print(f"[UYARI] Resmî Meta API Reels hatası: {exc}")
        print("[YAYIN] Yedek yol deneniyor: Reels doğrudan oturum (instagrapi) ile yükleniyor...")
        try:
            cl.clip_upload(
                Path(reel_path),
                caption=chosen["full_caption"],
                thumbnail=Path(story_path),
            )
            reel_ok = True
            print("[YAYIN OK] Reels (oturum/instagrapi yedek yoluyla) yayınlandı!")
        except Exception as exc2:
            print(f"[HATA] Yedek Reels yükleme de başarısız ({type(exc2).__name__}: {exc2})")

    return story_ok, reel_ok


def probe_akakce_seller_mechanism():
    """Diğer 4 mağazayı (Trendyol, Amazon TR, n11, Pazarama) eklemek için Akakçe buton yapısını inceler."""
    print("\n--- DİĞER MAĞAZALAR İÇİN AKAKÇE LİNK İNCELEMESİ ---")
    try:
        r = requests.get(
            "https://www.akakce.com/fiyati-dusen-urunler/",
            headers={"User-Agent": USER_AGENT, "Accept-Language": "tr-TR,tr;q=0.9"},
            timeout=15,
        )
        m = re.search(r'href=["\']([^"\']+fiyati,\d+\.html)["\']', r.text, flags=re.I)
        if not m:
            print("  Ürün bulunamadı.")
            return
        prod_url = urljoin("https://www.akakce.com", m.group(1))
        pr = requests.get(prod_url, headers={"User-Agent": USER_AGENT, "Accept-Language": "tr-TR,tr;q=0.9"}, timeout=15)
        pr.encoding = "utf-8"
        text = pr.text

        m_pl = re.search(r'<ul[^>]+id=["\']PL["\'][^>]*>(.*?)</ul>', text, flags=re.I | re.S)
        if m_pl:
            items = re.findall(r"<li[^>]*>.*?</li>", m_pl.group(1), flags=re.I | re.S)
            if items:
                full_li = re.sub(r"\s+", " ", items[0]).strip()
                print(f"  İlk #PL satırı boyutu: {len(full_li)}")
                print(f"  İlk #PL satırı tamamı: {full_li[:1400]}")

        hints = re.findall(r"[^\n]{0,60}(?:/c/\?|/r/\?|data-c|data-u|bt_v8|goToSeller)[^\n]{0,80}", text, flags=re.I)
        print(f"  Script/HTML ipucu sayısı: {len(hints)}")
        for h in hints[:5]:
            clean_h = re.sub(r"\s+", " ", h).strip()
            print(f"    İpucu: {clean_h[:160]}")
    except Exception as exc:
        print(f"  İnceleme hatası: {type(exc).__name__}")


def main():
    log_system_ready()
    history = load_history()
    chosen = get_single_product(history)
    if chosen:
        chosen = enrich_product_text(chosen)
        story_path, reel_path = create_media(chosen)
        print(f"\n[MEDYA OK] {story_path} ve {reel_path} oluşturuldu.")
        print(
            f"[SEÇİLEN] {chosen['store']} | {chosen['title']} | "
            f"{chosen['old_price']} -> {chosen['price']} (%{chosen['discount_pct']})"
        )
        print(f"[URL]     {chosen['url']}")
        print(f"[REELS METNİ]\n{chosen['full_caption']}")

        if not TEST_MODE:
            story_ok, reel_ok = publish_story_and_reel(story_path, reel_path, chosen)
            if story_ok or reel_ok:
                history.append(chosen["url"])
                save_history(history)
                print(
                    f"[TAMAMLANDI] Hikaye={'OK' if story_ok else 'HATA'} | "
                    f"Reels={'OK' if reel_ok else 'HATA'} | history.json güncellendi."
                )

    probe_akakce_seller_mechanism()


if __name__ == "__main__":
    main()
