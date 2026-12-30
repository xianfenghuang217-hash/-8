from verify import audit, reconcile, safe_reference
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
        if len(vals)!=len(frame) or not vals: raise ValueError('empty response')
        # Keep the existing Close archive unchanged; derive annual intraday extrema from the same OHLC download.
        ranges={}
        for i,row in frame.iterrows():
            day=str(i.date())
            if day not in vals: continue
            y=day[:4]
            item=ranges.setdefault(y,{'high':None,'low':None,'highDate':None,'lowDate':None,'count':0,'expectedCount':0})
            item['expectedCount']+=1
            try: high,low=float(row['High']),float(row['Low'])
            except (KeyError,TypeError,ValueError): continue
            if not (math.isfinite(high) and math.isfinite(low) and high>=vals[day]-0.000001 and low<=vals[day]+0.000001 and high>=low>0): continue
            high,low=round(high,6),round(low,6)
            item['count']+=1
            if item['high'] is None or high>item['high']:
                item['high'],item['highDate']=high,day
            if item['low'] is None or low<item['low']:
                item['low'],item['lowDate']=low,day
        return ticker, vals, ranges, None
    except Exception as e:
        print(f'{ticker}: {type(e).__name__}',flush=True)
        return ticker, {}, {}, 'fetch failed'
def refresh():
    global cached_at,cache
    now=datetime.now(TZ)
    with lock:
        # Daily refresh at first request after 11:00 Beijing, retry partial failures after 10 min.
        slot=(now-timedelta(hours=11)).date()
        if cached_at and (cached_at-timedelta(hours=11)).date()==slot and (not any(v['error'] for v in cache.values()) or (now-cached_at).total_seconds()<600):
            return cache,cached_at
        start=date(now.year-5,1,1)
        ends={t:cutoff(t) for t in TICKERS}
        with ThreadPoolExecutor(max_workers=5) as pool, ThreadPoolExecutor(max_workers=5) as checks:
            refs={t:checks.submit(safe_reference,t,start,ends[t]) for t in TICKERS}
            results=list(pool.map(lambda t:download(t,start),TICKERS))
        fresh={}
        for t,values,ranges,error in results:
            ref=refs[t].result()
            old=cache.get(t,{})
            applied=reconcile(t,values,ref) if not error else old.get('applied',[])
            if error:
                values=cache.get(t,{}).get('values',{})
                ranges=cache.get(t,{}).get('ranges',{})
            report=audit(t,values,start,ends[t],ref,error)
            fresh[t]=dict(values=values,ranges=ranges,error=error,audit=report,applied=applied,
                          updated=old.get('updated') if error else datetime.now(TZ).isoformat(timespec='seconds'))
        cache=fresh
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
        missing=item['audit']['missing']
        # Do not substitute an earlier close for a missing period end.
        for day in missing:
            if day > max((d for d in vals if d[:7]==day[:7]),default=''):
                months.pop(day[:7],None)
            if day > max((d for d in vals if d[:4]==day[:4]),default=''):
                years.pop(day[:4],None)
        latest=max(vals,default=None)
        range_data=item.get('ranges',{}).get(str(year))
        ytd=None
        if range_data and latest and latest[:4]==str(year) and range_data['high'] is not None and range_data['low'] is not None:
            high,low,close=range_data['high'],range_data['low'],vals[latest]
            ytd={**range_data,'latestClose':close,'latestDate':latest,'spreadPct':(high/low-1)*100,'fromHighPct':(close/high-1)*100,'fromLowPct':(close/low-1)*100,'complete':not any(d.startswith(str(year)) for d in missing) and range_data['count']==range_data['expectedCount'] and low<=close<=high}
        result[t]={'ytdRange':ytd,'annual':[years.get(str(y)) for y in range(year-4,year+1)],'monthly':[months.get(f'{year}-{m:02d}') for m in range(1,13)],'latestDate':max(vals,default=None),'latestPrice':vals.get(max(vals,default='')),'count':len(vals),'error':item['error']}
        result[t].update(audit=item['audit'],corrected=item['applied'],updated=item['updated'],
                         annualBase=years.get(str(year-5)),monthlyBase=years.get(str(year-1)))
        # Include the preceding year for early January windows and YTD returns.
        result[t]['daily'] = sorted((d, v) for d, v in vals.items() if d >= f'{year-1}-01-01')
    return jsonify(year=year,source='Yahoo Finance Close / Nasdaq / 腾讯证券 / 新浪历史校正，拆股调整，不计现金股息',fetchedAt=at.strftime('%Y-%m-%d %H:%M:%S'),stocks=result,available=sum(bool(s['latestDate']) and not s['error'] for s in result.values()),errors=[t for t,s in result.items() if s['error']])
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
