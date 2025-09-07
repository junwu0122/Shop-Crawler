# feebee.py
import requests
import urllib.parse
import csv
import os
import re
from bs4 import BeautifulSoup
from collections import defaultdict

# --- 模糊比對：優先用 rapidfuzz，沒有就退回 difflib ---
try:
    from rapidfuzz.fuzz import token_set_ratio as fuzz_ratio
except Exception:
    from difflib import SequenceMatcher
    def fuzz_ratio(a: str, b: str) -> int:
        return int(100 * SequenceMatcher(None, a, b).ratio())

FEEBEE_URL = 'https://feebee.com.tw'
CSV_FILE_NAME = 'feebee.csv'
COMPARE_TYPES_FILE = 'compare_types.csv'
COMPARE_BEST_FILE = 'compare_best.csv'
COMPARE_SAME_SKU_FILE = 'compare_same_sku.csv'


# ---------------- 抓頁面 ----------------
def get_web_content(url):
    headers = {
        "User-Agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                       "AppleWebKit/537.36 (KHTML, like Gecko) "
                       "Chrome/140.0.0.0 Safari/537.36")
    }
    try:
        resp = requests.get(url, headers=headers, timeout=12)
        resp.raise_for_status()
        return resp.text
    except requests.exceptions.RequestException as e:
        print(f"⚠️ Request failed: {e}")
        return None


def get_price_info(query, page):
    encoded_query = urllib.parse.quote(query)
    doms = []
    for p in range(1, page + 1):
        url = f"{FEEBEE_URL}/s/?q={encoded_query}&page={p}"
        html = get_web_content(url)
        if html:
            doms.append(BeautifulSoup(html, 'html5lib'))
    return doms


# ---------------- 資料清理 ----------------
def clean_price(price_str):
    try:
        return int(price_str.replace("NT$", "").replace(",", "").strip())
    except Exception:
        return None


def extract_results(dom):
    items = []
    for li in dom.select('li.js-item-container'):
        title_tag = li.select_one('h2.large')
        price_tag = li.select_one('span.price')
        shop_tag  = li.select_one('span.shop')

        title = title_tag.text.strip() if title_tag else "N/A"
        price = clean_price(price_tag.text.strip() if price_tag else "N/A")
        shop  = shop_tag.text.strip() if shop_tag else "N/A"

        if title and shop and price is not None:
            items.append({"Item": title, "Price": price, "Store": shop})
    return items


def normalize_title(title: str) -> str:
    # 只保留中英文/數字，空白分隔，轉小寫
    title = re.sub(r'[^0-9A-Za-z\u4e00-\u9fff]+', ' ', title)
    return title.strip().lower()


def remove_duplicates(items):
    """(標題norm + 商店) 去重，保留最低價"""
    best = {}
    for it in items:
        key = (normalize_title(it["Item"]), it["Store"])
        if key not in best or it["Price"] < best[key]["Price"]:
            best[key] = it
    return list(best.values())


# ---------------- 類型分類 ----------------
TYPE_RULES = [
    ("抱枕",    r"(抱枕|靠枕|枕)"),
    ("玩偶/公仔", r"(玩偶|娃娃|公仔|毛絨|絨毛|公仔款|兵器款)"),
    ("吊飾/掛飾", r"(吊飾|掛飾|掛件|吊掛|手機吊飾)"),
    ("鑰匙圈",  r"(鑰匙圈|鎖圈|keychain)"),
    ("包袋",    r"(帆布袋|手提袋|購物袋|側背包|背包|書包|單肩|斜挎|行李袋|包)"),
    ("服飾",    r"(睡衣|上衣|T恤|外套|褲|套裝|長袖|女士|男士)"),
    ("鞋履",    r"(拖鞋|涼鞋|鞋)"),
    ("餐廚/杯具", r"(湯匙|餐具|叉|筷|杯|水杯|保溫杯|冰霸杯|馬克杯)"),
    ("寢具",    r"(床包|涼被|被|床組|床單)"),
    ("安全帽",  r"(安全帽)"),
    ("行李箱",  r"(行李箱|拉桿箱|旅行箱)"),
    ("貼紙/文具", r"(貼紙|貼|筆|筆記|文具)"),
    ("打火機",  r"(打火機)")
]

def classify_type(title: str) -> str:
    for t, pattern in TYPE_RULES:
        if re.search(pattern, title, flags=re.IGNORECASE):
            return t
    return "其他"


# ---------------- 聚類（同款近似SKU） ----------------
def cluster_items(items_in_type, threshold=90):
    """
    依標題模糊相似度聚類。回傳 clusters：List[List[item]]
    每個 item = {"Item","Price","Store","Type"}
    """
    used = [False] * len(items_in_type)
    clusters = []
    for i, it in enumerate(items_in_type):
        if used[i]:
            continue
        rep_norm = normalize_title(it["Item"])
        group = [it]
        used[i] = True
        for j in range(i + 1, len(items_in_type)):
            if used[j]:
                continue
            cand_norm = normalize_title(items_in_type[j]["Item"])
            if fuzz_ratio(rep_norm, cand_norm) >= threshold:
                group.append(items_in_type[j])
                used[j] = True
        clusters.append(group)
    return clusters


# ---------------- 輸出檔案 ----------------
def write_main_csv(items):
    with open(CSV_FILE_NAME, 'w', encoding='UTF-8', newline='') as f:
        writer = csv.DictWriter(f, fieldnames=['Item', 'Price', 'Store'])
        writer.writeheader()
        for it in items:
            writer.writerow(it)


def write_compare_types(items_by_type):
    with open(COMPARE_TYPES_FILE, 'w', encoding='UTF-8', newline='') as f:
        writer = csv.DictWriter(f, fieldnames=['Type', 'Item', 'Store', 'Price'])
        writer.writeheader()
        for t, arr in items_by_type.items():
            # 類型內依價格排序，直接用來比價
            for it in sorted(arr, key=lambda x: x['Price']):
                writer.writerow({'Type': t, 'Item': it['Item'], 'Store': it['Store'], 'Price': it['Price']})


def write_compare_best(clusters_by_type):
    """
    針對每一個「同款群組」，輸出該群組最低價與商店，
    另存詳細群組明細到 compare_same_sku.csv
    """
    with open(COMPARE_BEST_FILE, 'w', encoding='UTF-8', newline='') as fb, \
         open(COMPARE_SAME_SKU_FILE, 'w', encoding='UTF-8', newline='') as fs:
        best_writer = csv.DictWriter(fb, fieldnames=['Type', 'GroupName', 'BestPrice', 'BestStore', 'NumStores'])
        best_writer.writeheader()
        same_writer = csv.DictWriter(fs, fieldnames=['Type', 'GroupName', 'Item', 'Store', 'Price'])
        same_writer.writeheader()

        for t, clusters in clusters_by_type.items():
            for group in clusters:
                # 群組代表名：選取最短的標題當代表
                rep_name = min((g['Item'] for g in group), key=lambda s: len(s))
                # 最低價
                best_item = min(group, key=lambda x: x['Price'])
                best_writer.writerow({
                    'Type': t,
                    'GroupName': rep_name,
                    'BestPrice': best_item['Price'],
                    'BestStore': best_item['Store'],
                    'NumStores': len(group)
                })
                # 詳細明細
                for it in sorted(group, key=lambda x: x['Price']):
                    same_writer.writerow({
                        'Type': t,
                        'GroupName': rep_name,
                        'Item': it['Item'],
                        'Store': it['Store'],
                        'Price': it['Price']
                    })


# ---------------- 主流程 ----------------
def main():
    query = '烏薩奇'
    page = 3

    # 清理舊檔
    for f in [CSV_FILE_NAME, COMPARE_TYPES_FILE, COMPARE_BEST_FILE, COMPARE_SAME_SKU_FILE]:
        if os.path.exists(f):
            os.remove(f)

    # 爬取
    doms = get_price_info(query, page)
    raw_items = []
    for dom in doms:
        raw_items.extend(extract_results(dom))

    # 去重
    dedup_items = remove_duplicates(raw_items)

    # 依價格排序（主清單）
    main_items = sorted(dedup_items, key=lambda x: x['Price'])
    write_main_csv(main_items)

    # 類型分類
    for it in main_items:
        it['Type'] = classify_type(it['Item'])

    items_by_type = defaultdict(list)
    for it in main_items:
        items_by_type[it['Type']].append(it)

    # 類型內直接比價清單
    write_compare_types(items_by_type)

    # 同款近似SKU聚類 + 最低價摘要（在各類型內做）
    clusters_by_type = {}
    for t, arr in items_by_type.items():
        if not arr:
            continue
        clusters_by_type[t] = cluster_items(arr, threshold=90)
    write_compare_best(clusters_by_type)

    # 統計輸出
    print(f"\n共抓到 {len(raw_items)} 筆，去重後 {len(main_items)} 筆。")
    print(f"已輸出：{CSV_FILE_NAME}（主清單，已排序）")
    print(f"已輸出：{COMPARE_TYPES_FILE}（依『商品類型』分組，比價）")
    print(f"已輸出：{COMPARE_BEST_FILE}（各類型內同款群組的最低價摘要）")
    print(f"已輸出：{COMPARE_SAME_SKU_FILE}（各同款群組的完整明細）")


if __name__ == '__main__':
    main()
