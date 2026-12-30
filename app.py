from flask import Flask, jsonify, Response, send_from_directory
from datetime import datetime, timedelta, date
from zoneinfo import ZoneInfo
from concurrent.futures import ThreadPoolExecutor
import csv, io, time, threading, math
import yfinance as yf
app=Flask(__name__)
TICKERS=['IVV','QQQ','MSFT','BRK-B','GOOGL','META','NVDA','AMZN','9992.HK','0700.HK','9988.HK','3690.HK','600519.SS']
TZ=ZoneInfo('Asia/Shanghai')
cache={}
cached_at=None
lock=threading.Lock()
def cutoff(ticker):
    now=datetime.now(ZoneInfo('America/New_York') if '.' not in ticker else TZ)
    # Exclude current local session until well after normal market close.
    return now.date() if now.hour>=18 else now.date()-timedelta(days=1)
def download(ticker,start):
    try:
        end=cutoff(ticker)
        frame=yf.Ticker(ticker).history(start=str(start),end=str(end+timedelta(days=1)),interval='1d',auto_adjust=False,actions=False,timeout=12,raise_errors=True)
        vals={str(i.date()):round(float(v),6) for i,v in frame['Close'].items() if i.date()<=end and math.isfinite(float(v)) and float(v)>0}
        if not vals: raise ValueError('empty response')
        return ticker, vals, None
    except Exception as e:
        print(f'{ticker}: {type(e).__name__}',flush=True)
        return ticker, {}, 'fetch failed'
def refresh():
    global cached_at,cache
    now=datetime.now(TZ)
    with lock:
        # Daily refresh at first request after 11:00 Beijing, retry partial failures after 10 min.
        slot=(now-timedelta(hours=11)).date()
        if cached_at and (cached_at-timedelta(hours=11)).date()==slot and (not any(v['error'] for v in cache.values()) or (now-cached_at).total_seconds()<600):
            return cache,cached_at
        start=date(now.year-5,1,1)
        with ThreadPoolExecutor(max_workers=5) as pool:
            results=list(pool.map(lambda t:download(t,start),TICKERS))
        for t,values,error in results:
            if error:
                values=cache.get(t,{}).get('values',{})
            cache[t]={'values':values,'error':error}
        cached_at=datetime.now(TZ)
        return cache,cached_at
@app.get('/')
def index(): return send_from_directory('.', 'index.html')
@app.get('/healthz')
def health(): return 'ok'
@app.get('/api/snapshot')
def snapshot():
    data,at=refresh()
    year=datetime.now(TZ).year
    result={}
    for t,item in data.items():
        vals=item['values']
        years={};months={}
        for d,v in sorted(vals.items()):
            years[d[:4]]=v;months[d[:7]]=v
        result[t]={'annual':[years.get(str(y)) for y in range(year-4,year+1)],'monthly':[months.get(f'{year}-{m:02d}') for m in range(1,13)],'latestDate':max(vals,default=None),'latestPrice':vals.get(max(vals,default='')),'count':len(vals),'error':item['error']}
    return jsonify(year=year,source='Yahoo Finance via yfinance; Close, split adjusted, excluding dividends',fetchedAt=at.strftime('%Y-%m-%d %H:%M:%S'),stocks=result,available=sum(bool(s['latestDate']) and not s['error'] for s in result.values()),errors=[t for t,s in result.items() if s['error']])
@app.get('/history.csv')
def history():
    data,at=refresh()
    if any(not data[t]['values'] for t in TICKERS):
        return Response('行情数据不完整，禁止覆盖归档',status=503)
    dates=sorted(set().union(*(data[t]['values'].keys() for t in TICKERS)))
    f=io.StringIO();w=csv.writer(f)
    w.writerow(['交易日期',*TICKERS])
    for d in dates:w.writerow([d,*[data[t]['values'].get(d,'') for t in TICKERS]])
    return Response(f.getvalue(),mimetype='text/csv',headers={'Cache-Control':'no-store'})
