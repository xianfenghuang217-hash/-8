"""Market-specific company/code discovery. Never infer an ambiguous company."""
import re
import requests
from functools import lru_cache
import yfinance as yf

KNOWN={'IVV':'标普500','QQQ':'纳指100','MSFT':'微软','BRK-B':'伯克希尔','GOOGL':'谷歌','GOOG':'谷歌','META':'Meta','NVDA':'英伟达','AMZN':'亚马逊','AAPL':'苹果','9992.HK':'泡泡玛特','0700.HK':'腾讯控股','9988.HK':'阿里巴巴','3690.HK':'美团','9888.HK':'百度集团','BIDU':'百度','600519.SS':'贵州茅台','0005.HK':'汇丰控股'}
TOKEN=re.compile(r'^(?:[A-Z]{1,6}(?:-[A-Z]{1,2})?|[0-9]{4,5}\.HK|[0-9]{6}\.(?:SS|SZ))$')
HEADERS={'User-Agent':'Mozilla/5.0','Referer':'https://gu.qq.com/'}
def canonical(raw):
    t=str(raw).strip().upper()
    if t.endswith('.HK') and t[:-3].isdigit() and int(t[:-3])>0:
        t=f'{int(t[:-3]):04d}.HK'
    if re.fullmatch(r'[A-Z]{1,6}\.[A-Z]{1,2}',t) and not t.endswith(('.HK','.SS','.SZ')): t=t.replace('.','-')
    return t if TOKEN.fullmatch(t) else None
def market_of(t):
    return 'hk' if t.endswith('.HK') else 'sh' if t.endswith('.SS') else 'sz' if t.endswith('.SZ') else 'us'
def candidate(t,name,source):
    t=canonical(t)
    if not t:return None
    name=str(name or '').strip()
    # Reject control chars and strings that could break the existing HTML renderer.
    name=re.sub(r'[\x00-\x1f<>"&\x27]', ' ', name).strip()[:48]
    return {'ticker':t,'name':name or KNOWN.get(t,t),'market':market_of(t),'source':source}
def direct_symbol(query,market):
    q=query.strip().upper()
    if market=='hk' or q.endswith('.HK') or (market=='all' and re.fullmatch(r'\d{1,5}',q)):
        stem=q.removesuffix('.HK')
        return canonical(stem+'.HK') if stem.isdigit() and len(stem)<=5 and int(stem)>0 else None
    if market in ('sh','sz') or q.endswith(('.SS','.SZ')):
        suffix='.SS' if market=='sh' else '.SZ' if market=='sz' else q[-3:]
        stem=q.removesuffix('.SS').removesuffix('.SZ')
        return canonical(stem+suffix) if re.fullmatch(r'\d{6}',stem) else None
    return canonical(q)
def tencent_quote(t):
    market=market_of(t)
    if market=='us':return None
    code=t.split('.')[0]
    symbol=market+(code.zfill(5) if market=='hk' else code)
    try:
        r=requests.get('https://qt.gtimg.cn/q='+symbol,headers=HEADERS,timeout=6);r.raise_for_status()
        match=re.search(r'="([^"]+)"',r.content.decode('gb18030','replace'))
        fields=match.group(1).split('~') if match else []
        if len(fields)>3 and fields[1].strip() and fields[2].isdigit() and int(fields[2])==int(code):
            return candidate(t,fields[1],'腾讯证券')
    except Exception:pass
    return None
def tencent_search(q):
    try:
        r=requests.get('https://smartbox.gtimg.cn/s3/',params={'v':2,'q':q,'t':'all','c':1},headers=HEADERS,timeout=7);r.raise_for_status()
        match=re.search(r'v_hint\s*=\s*"([^"]*)"',r.content.decode('gb18030','replace'))
        if not match:return []
        payload=re.sub(r'\\u([0-9a-fA-F]{4})',lambda m:chr(int(m.group(1),16)),match.group(1))
        out=[]
        for row in payload.split('^'):
            fields=row.split('~')
            if len(fields)<3:continue
            m,code,name=fields[:3]
            if m=='hk':t=code+'.HK'
            elif m in ('sh','sz'):t=code+('.SS' if m=='sh' else '.SZ')
            elif m=='us':t=code.upper().removesuffix('.US')
            else:continue
            x=candidate(t,name,'腾讯证券')
            if x:out.append(x)
        return out
    except Exception:return []
def yahoo_search(q):
    try:
        quotes=yf.Search(q,max_results=12,news_count=0,lists_count=0,enable_fuzzy_query=True,timeout=7,raise_errors=False).quotes or []
        out=[]
        for x in quotes:
            if x.get('quoteType') not in ('EQUITY','ETF'):continue
            t=x.get('symbol','');item=candidate(t,x.get('longname') or x.get('shortname'),'Yahoo Finance')
            if item:out.append(item)
        return out
    except Exception:return []
def lookup(q,market):
    q=q.strip()
    direct=direct_symbol(q,market)
    known=[candidate(t,n,'已知标的') for t,n in KNOWN.items() if q.casefold() in (t.casefold(),n.casefold()) or (len(q)>1 and q.casefold() in n.casefold())]
    if direct and market!='all' and market_of(direct)!=market: direct=None
    if direct in KNOWN:
        item=candidate(direct,KNOWN[direct],'已知标的')
        return [item]
    if direct and market_of(direct)!='us':
        exact=tencent_quote(direct)
        if exact:return [exact]
    # Chinese company names are matched against Tencent; Yahoo supplies additional listings and English names.
    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(max_workers=2) as executor:
        tf=executor.submit(tencent_search,q);yf_result=executor.submit(yahoo_search,q)
        rows=known+tf.result()+yf_result.result()
    found={}
    for item in rows:
        if not item or (market!='all' and item['market']!=market):continue
        t=item['ticker']
        if t not in found or (found[t]['name']==t and item['name']!=t):
            found[t]=item
    if direct and direct in found:return [found[direct]]
    if direct and not found:
        # A ticker can still be validated against real price history; no invented name.
        return [candidate(direct,direct,'代码待行情验证')]
    return list(found.values())[:12]
