# -*- coding: utf-8 -*-
"""复验概念/行业/财务/龙虎榜免费源可达性（阶段 4.3/4.4）。"""
import urllib.request

UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)", "Referer": "https://finance.sina.com.cn/"}
TESTS = {
    "新浪行业列表": "https://vip.stock.finance.sina.com.cn/q/view/newSinaHy.php",
    "新浪A股成分行情": "https://vip.stock.finance.sina.com.cn/quotes_service/api/json_v2.php/Market_Center.getHQNodeData?page=1&num=5&sort=symbol&asc=1&node=hs_a",
    "同花顺概念页": "https://q.10jqka.com.cn/gn/detail/code/301558/",
    "东财概念板块(push2)": "https://push2.eastmoney.com/api/qt/clist/get?pn=1&pz=5&po=1&np=1&fltt=2&invt=2&fid=f3&fs=m:90+t:3&fields=f12,f14,f3",
    "新浪龙虎榜": "https://vip.stock.finance.sina.com.cn/q/go.php/vInvestConsult/kind/lhb/index.phtml",
    "新浪财务摘要(600519)": "https://money.finance.sina.com.cn/corp/go.php/vFD_FinanceSummary/stockid/600519.phtml",
}
for name, url in TESTS.items():
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=10) as r:
            raw = r.read(60000)
            print(f"[OK] {name}: {r.status} bytes={len(raw)}")
    except Exception as e:  # noqa: BLE001
        print(f"[ERR] {name}: {type(e).__name__}: {str(e)[:100]}")
