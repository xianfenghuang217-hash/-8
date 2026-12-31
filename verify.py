"""Independent market closes, in local trading dates and currencies."""
from datetime import date, datetime
import requests

def reference(ticker, start, end):
    prices = {}
    def add(day, value):
        if str(start) <= day <= str(end):
            if day in prices or not 0 < value < 1e9:
                raise ValueError('invalid reference')
            prices[day] = value

    def get(url):
        r = requests.get(url, headers={'User-Agent':'Mozilla/5.0'}, timeout=7)
        r.raise_for_status()
        return r.json()['data']

    if '.' not in ticker:
        symbol = ticker.replace('-', '.')
        kinds = ('etf','stocks') if ticker in ('IVV','QQQ') else ('stocks','etf')
        rows=None
        for kind in kinds:
            try:
                data=get(f'https://api.nasdaq.com/api/quote/{symbol}/historical?assetclass={kind}&fromdate={start}&todate={end}&limit=2000')
                rows=data['tradesTable']['rows']
                if rows: break
            except Exception: continue
        if not rows: return {}
        for row in rows:
            day = datetime.strptime(row['date'], '%m/%d/%Y').date()
            add(str(day), float(row['close'].replace('$','').replace(',','')))
    else:
        symbol = 'hk'+ticker.split('.')[0].zfill(5) if ticker.endswith('.HK') else ('sz' if ticker.endswith('.SZ') else 'sh')+ticker[:6]
        for y in range(start.year, end.year+1, 2):
            stop = min(end,date(y+1,12,31))
            data = get(f'https://web.ifzq.gtimg.cn/appstock/app/fqkline/get?param={symbol},day,{y}-01-01,{stop},600,')
            for row in data[symbol]['day']:
                add(row[0],float(row[2]))
    return prices

from functools import lru_cache
import exchange_calendars as xc

@lru_cache(maxsize=12)
def sessions(market,start,end):
    return set(xc.get_calendar(market).sessions_in_range(str(start),str(end)).strftime('%Y-%m-%d'))

def audit(ticker, values, start, end, ref, error):
    warnings = []
    market = 'XSHG' if ticker.endswith(('.SS','.SZ')) else 'XHKG' if ticker.endswith('.HK') else 'XNYS'
    try:
        expected = sessions(market,start,end)
    except Exception:
        expected = set(values)
        warnings.append('交易日历不可用')
    missing = sorted(expected-values.keys())
    extra = sorted(values.keys()-expected)
    if error or not values:
        warnings.append('行情获取失败或沿用旧缓存')
    if missing or extra:
        warnings.append(f'缺少 {len(missing)} 日，多出 {len(extra)} 日')
    if not ref:
        warnings.append('交叉来源不可用')
    absent = sorted(values.keys()-ref.keys())
    conflicts = {d:[v,ref[d]] for d,v in values.items() if d in ref and abs(v-ref[d])>0.0051}
    if absent:
        warnings.append(f'{len(absent)} 日无对照')
    if conflicts:
        warnings.append(f'{len(conflicts)} 日价格分歧（如 {min(conflicts)}）')
    disputed = [d for d in ('2021-03-26','2021-04-27') if ticker.endswith('.HK') and d in values]
    if disputed:
        warnings.append('新浪与腾讯证券存在分歧 ' + '、'.join(disputed))
    return dict(verified=not warnings, warnings=warnings, disputed=disputed, ignored=sorted(ref.keys()-expected), missing=missing, extra=extra,
                conflicts=conflicts, unmatched=absent, matched=len(values)-len(absent)-len(conflicts),
                source='腾讯证券' if '.' in ticker else 'Nasdaq')

# Yahoo original -> unadjusted close agreed by Sina and Tencent, 2026-12-30.
# Never apply a historical override to a different upstream price scale.
import json
from pathlib import Path
CORRECTIONS = json.loads(Path(__file__).with_name('corrections.json').read_text())

def reconcile(ticker, values, ref):
    applied = []
    for day,(original,price) in CORRECTIONS.get(ticker,{}).items():
        if day in values and abs(values[day]-original)<0.0001 and abs(ref.get(day,price)-price)<0.0051:
            values[day] = price
            applied.append(day)
    return applied

def safe_reference(ticker,start,end):
    try:
        return reference(ticker,start,end)
    except Exception as exc:
        print(ticker,'reference',type(exc).__name__,flush=True)
        return {}
