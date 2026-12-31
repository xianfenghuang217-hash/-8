from verify import audit, reconcile, safe_reference
from flask import Flask, jsonify, Response, send_from_directory, request
from datetime import datetime, timedelta, date
from zoneinfo import ZoneInfo
from concurrent.futures import ThreadPoolExecutor
import csv, io, time, threading, math, re
import yfinance as yf
from stock_lookup import lookup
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
        turnover={}
        for i,row in frame.iterrows():
            day=str(i.date())
            if day not in vals: continue
            try:
                volume=float(row['Volume'])
                if math.isfinite(volume) and volume>0: turnover[day]=round(vals[day]*volume,2)
            except (KeyError,TypeError,ValueError): pass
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
        return ticker, vals, ranges, turnover, None
    except Exception as e:
        print(f'{ticker}: {type(e).__name__}',flush=True)
        return ticker, {}, {}, {}, 'fetch failed'
MAX_TICKERS=30
TICKER_RE=re.compile(r'^(?:[A-Z]{1,6}(?:-[A-Z]{1,2})?|[0-9]{4,5}\.HK|[0-9]{6}\.(?:SS|SZ))$')
def requested_tickers():
    raw=request.args.get('tickers')
    if raw is None: return list(TICKERS)
    if not raw: return []
    raw_parts=raw.upper().split(',')
    if len(raw_parts)>MAX_TICKERS or any(not TICKER_RE.fullmatch(t) for t in raw_parts):
        raise ValueError('无效股票代码或超过30只限制')
    parts=[]
    for t in raw_parts:
        if t.endswith('.HK'):
            number=int(t[:-3])
            if not number: raise ValueError('无效港股代码')
            t=f'{number:04d}.HK'
        if t not in parts: parts.append(t)
    return parts

def refresh(tickers=None):
    global cached_at,cache
    tickers=list(TICKERS) if tickers is None else tickers
    now=datetime.now(TZ)
    with lock:
        # Daily refresh at first request after 11:00 Beijing, retry partial failures after 10 min.
        slot=(now-timedelta(hours=11)).date()
        pending=[]
        for t in tickers:
            entry=cache.get(t,{})
            checked=entry.get('checked')
            if not checked or (checked-timedelta(hours=11)).date()!=slot or (entry.get('error') and (now-checked).total_seconds()>=600):
                pending.append(t)
        if pending:
            start=date(now.year-5,1,1)
            ends={t:cutoff(t) for t in pending}
            with ThreadPoolExecutor(max_workers=5) as pool, ThreadPoolExecutor(max_workers=5) as checks:
                refs={t:checks.submit(safe_reference,t,start,ends[t]) for t in pending}
                results=list(pool.map(lambda t:download(t,start),pending))
            for t,values,ranges,turnover,error in results:
                ref=refs[t].result()
                old=cache.get(t,{})
                applied=reconcile(t,values,ref) if not error else old.get('applied',[])
                if error:
                    values=old.get('values',{})
                    ranges=old.get('ranges',{})
                    turnover=old.get('turnover',{})
                report=audit(t,values,start,ends[t],ref,error)
                checked=datetime.now(TZ)
                cache[t]=dict(values=values,ranges=ranges,turnover=turnover,error=error,audit=report,applied=applied,checked=checked,
                              updated=old.get('updated') if error else checked.isoformat(timespec='seconds'))
            cached_at=datetime.now(TZ)
        # Bound the shared cache without changing the user's watchlist or local history.
        if len(cache)>150:
            for t in sorted(cache,key=lambda t:cache[t]['checked']):
                if t not in tickers and len(cache)>150: cache.pop(t,None)
        return {t:cache[t] for t in tickers},cached_at or now
@app.get('/')
def index(): return send_from_directory('.', 'index.html')
@app.get('/api/lookup')
def lookup_stock():
    q=request.args.get('query','').strip()
    market=request.args.get('market','all')
    if not q or len(q)>60 or market not in ('all','us','hk','sh','sz'):
        return jsonify(error='请输入有效股票名称或代码'),400
    return jsonify(results=lookup(q,market))
@app.get('/healthz')
def health(): return 'ok'
@app.get('/api/snapshot')
def snapshot():
    try: tickers=requested_tickers()
    except ValueError as e: return jsonify(error=str(e)),400
    data,at=refresh(tickers)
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
        if request.args.get('archive')=='1': result[t]['history']=sorted(vals.items())
    return jsonify(year=year,source='Yahoo Finance Close / Nasdaq / 腾讯证券 / 新浪历史校正，拆股调整，不计现金股息',fetchedAt=at.strftime('%Y-%m-%d %H:%M:%S'),stocks=result,available=sum(bool(s['latestDate']) and not s['error'] for s in result.values()),errors=[t for t,s in result.items() if s['error']])
@app.get('/history.csv')
def history():
    try: tickers=requested_tickers()
    except ValueError as e: return jsonify(error=str(e)),400
    data,at=refresh(tickers)
    if any(not data[t]['values'] for t in tickers):
        return Response('行情数据不完整，禁止覆盖归档',status=503)
    dates=sorted(set().union(*(data[t]['values'].keys() for t in tickers)))
    f=io.StringIO();w=csv.writer(f)
    w.writerow(['交易日期',*tickers])
    for d in dates:w.writerow([d,*[data[t]['values'].get(d,'') for t in tickers]])
    return Response(f.getvalue(),mimetype='text/csv',headers={'Cache-Control':'no-store'})

@app.get('/turnover')
def turnover_page(): return send_from_directory('.', 'turnover.html')

def turnover_series(item):
    # Use the historical completed trading sessions returned by Yahoo (positive volume only).
    values=item.get('turnover',{})
    days=sorted(values)
    if not days: return {'daily':[],'week':[],'month':[],'latestDate':None,'missing':[],'error':item.get('error') or 'no turnover data'}
    asof=date.fromisoformat(days[-1])
    missing=set(item.get('audit',{}).get('missing',[])) | (set(item.get('values',{}))-set(values))
    def change(v,p):return round((v/p-1)*100,2) if p and p>0 else None
    daily=[]
    for i,d in enumerate(days[-30:],max(0,len(days)-30)):
        prev=days[i-1] if i else None
        pct=change(values[d],values[prev]) if prev and not any(prev<m<d for m in missing) else None
        daily.append({'date':d,'amount':round(values[d]/1e8,3),'change':pct})
    def week_start(d):return d-timedelta(days=d.weekday())
    def month_back(d,n):
        index=d.year*12+d.month-1-n
        return date(index//12,index%12+1,1)
    weeks=[week_start(asof)-timedelta(weeks=i) for i in range(8,-1,-1)]
    months=[month_back(asof,i) for i in range(6,-1,-1)]
    def summarize(starts,key):
        records=[]
        by={}
        for d in days:
            day=date.fromisoformat(d)
            period=key(day)
            if period>=starts[0]: by.setdefault(period,[]).append(d)
        missing_periods={}
        for d in missing:
            day=date.fromisoformat(d)
            if starts[0]<=day<=asof:
                p=key(day)
                missing_periods[p]=missing_periods.get(p,0)+1
        prev=None
        previous_missing=False
        for p in starts:
            ds=by.get(p,[])
            avg=sum(values[d] for d in ds)/len(ds) if ds else None
            records.append({'date':p.isoformat(),'amount':round(avg/1e8,3) if avg is not None else None,
                'change':change(avg,prev) if avg is not None and not missing_periods.get(p,0) and not previous_missing else None,'count':len(ds),
                'missing':missing_periods.get(p,0)})
            prev=avg
            previous_missing=bool(missing_periods.get(p,0))
        return records[1:]
    week=summarize(weeks,week_start)
    month=summarize(months,lambda d:d.replace(day=1))
    oldest=min(weeks[1],months[1],date.fromisoformat(days[-30] if len(days)>=30 else days[0])).isoformat()
    return {'daily':daily,'week':week,'month':month,'latestDate':days[-1],
        'missing':sorted(d for d in missing if oldest<=d),'error':item.get('error'),
        'updated':item.get('updated')}

@app.get('/api/turnover')
def turnover_data():
    try: tickers=requested_tickers()
    except ValueError as e:return jsonify(error=str(e)),400
    data,at=refresh(tickers)
    out={}
    for t,item in data.items():
        out[t]=turnover_series(item)
        out[t]['currency']='HKD' if t.endswith('.HK') else 'CNY' if t.endswith(('.SS','.SZ')) else 'USD'
    return jsonify(stocks=out,fetchedAt=at.strftime('%Y-%m-%d %H:%M:%S'),
        source='Yahoo Finance 日线收盘价×成交股数；估算成交金额，各市场本币，不是资金净流入')
