import sys, os
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "backend"))
import collector
WL=[{"code":"sh510300","name":"沪深300ETF华泰柏瑞","type":"etf","group":"宽基"},
    {"code":"sh512480","name":"半导体ETF国联安","type":"etf","group":"行业"},
    {"code":"sh600519","name":"贵州茅台","type":"stock","group":"股票"},
    {"code":"sh000001","name":"上证指数","type":"index","group":"指数"},
    {"code":"sz399006","name":"创业板指","type":"index","group":"指数"}]
HS=[{"code":"sh512480","name":"半导体ETF国联安","type":"etf","shares":9900.0,"cost":1.0,"buy_date":"2026-01-01"}]
collector.save_watchlist("alice", WL); collector.save_holdings("alice", HS)
print("已恢复 alice：%d 自选 / %d 持仓" % (len(collector.get_watchlist("alice")), len(collector.get_holdings("alice"))))
