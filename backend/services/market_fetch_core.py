"""네이버 금융·KRX·WiseReport 수집 (원본 보존)"""
# 자동 생성 파일: backend/tools/gen_verbatim.py
# 원본 로직 보존(ADR-002/ADR-008). 헤더 이후 정의는 app.py(main)와 바이트 동일해야 합니다.
from __future__ import annotations

import json
import re
import sqlite3
import threading
from datetime import datetime, timedelta

from backend.core.config import get_settings

_settings = get_settings()
DB_PATH = _settings.db_path
CONFIG_PATH = _settings.config_path
import requests


# --- 이하 원본(app.py @ main) 바이트 동일 구간: 직접 수정 금지, gen_verbatim으로 재생성 ---

def fetch_consensus_data(symbol: str) -> dict | None:
    """
    네이버 금융(WiseReport)에서 컨센서스 영업이익(발표기준) 데이터를 수집합니다.
    Returns: {'name': 종목명, 'records': [{'year': '2026', 'value': 123456, 'is_estimate': 1}, ...]}
    """
    import urllib3
    urllib3.disable_warnings()
    
    _headers = {
        'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/125.0.0.0 Safari/537.36',
    }
    
    base = 'https://navercomp.wisereport.co.kr/v2/company'
    
    try:
        session = requests.Session()
        session.verify = False
        session.headers.update(_headers)
        
        # 프록시 설정 (웹쉐어)
        try:
            if CONFIG_PATH.exists():
                with open(CONFIG_PATH, 'r') as f:
                    config = json.load(f)
                proxy_cfg = config.get('WEBSHARE_PROXY', {})
                if proxy_cfg.get('enabled') and proxy_cfg.get('username') and proxy_cfg.get('password'):
                    proxy_url = f"http://{proxy_cfg['username']}:{proxy_cfg['password']}@p.webshare.io:80"
                    session.proxies.update({
                        'http': proxy_url,
                        'https': proxy_url
                    })
        except Exception as e:
            print(f"[CONSENSUS] 프록시 설정 로드 실패: {e}")
            
        # 1. 메인 페이지에서 encparam, id 추출
        page_url = f"{base}/c1010001.aspx?cmp_cd={symbol}"
        resp = session.get(page_url, timeout=15)
        text = resp.text
        
        enc_match = re.search(r"encparam\s*:\s*'([^']+)'", text)
        id_match = re.search(r"id\s*:\s*'([^']+)'\s*\?", text)
        
        encparam = enc_match.group(1) if enc_match else ''
        id_val = id_match.group(1) if id_match else ''
        
        if not encparam:
            print(f"[CONSENSUS] encparam 추출 실패: {symbol}")
            return None
        
        # 2. AJAX 호출 - 연간 재무 데이터
        ajax_url = f"{base}/ajax/cF1001.aspx"
        params = {
            'cmp_cd': symbol,
            'fin_typ': '0',
            'freq_typ': 'Y',
            'extY': '3',
            'extQ': '0',
            'encparam': encparam,
            'id': id_val,
        }
        
        ajax_resp = session.get(ajax_url, params=params, headers={
            'Referer': page_url,
            'X-Requested-With': 'XMLHttpRequest',
        }, timeout=15)
        
        if len(ajax_resp.text.strip()) < 10:
            print(f"[CONSENSUS] AJAX 빈 응답: {symbol}")
            return None
        
        # 3. pandas로 파싱
        dfs = pd.read_html(StringIO(ajax_resp.text), encoding='utf-8')
        
        if len(dfs) < 2:
            print(f"[CONSENSUS] 테이블 부족: {symbol}")
            return None
        
        df = dfs[1]  # 두번째 테이블이 재무데이터
        
        # 종목명 추출 (title 태그에서)
        name_match = re.search(r'<title>\s*(.+?)\s*:\s*(?:Npay|네이버)', resp.text)
        stock_name = name_match.group(1).strip() if name_match else symbol
        
        # 영업이익(발표기준) 행 (인덱스 2)
        row = df.iloc[2]
        
        # 컬럼에서 연도 추출 및 데이터 매핑
        records = []
        for col_idx in range(1, len(df.columns)):
            col_name = str(df.columns[col_idx])
            # 연도 추출 (예: "2026/12(E)" 또는 "('매출액', '2026/12(E)  (IFRS연)')")
            year_match = re.search(r'(\d{4})/\d{2}', col_name)
            if not year_match:
                continue
            
            year = year_match.group(1)
            is_estimate = 1 if '(E)' in col_name else 0
            value = row.iloc[col_idx]
            
            # NaN 체크
            if pd.isna(value):
                continue
            
            # 26~28년만 필터
            if year in ('2026', '2027', '2028'):
                records.append({
                    'year': year,
                    'value': float(value),
                    'is_estimate': is_estimate,
                })
        
        print(f"[CONSENSUS] {stock_name}({symbol}): {len(records)}건 수집")
        return {'name': stock_name, 'records': records}
    
    except Exception as e:
        print(f"[CONSENSUS ERROR] {symbol}: {e}")
        return None


_krx_stock_list: list[dict] | None = None


def load_krx_stock_list() -> list[dict]:
    """KRX 상장법인 목록을 다운로드하여 캐시합니다."""
    global _krx_stock_list
    if _krx_stock_list is not None:
        return _krx_stock_list
    
    try:
        url = "http://kind.krx.co.kr/corpgeneral/corpList.do?method=download&searchType=13"
        headers = {'User-Agent': 'Mozilla/5.0'}
        resp = requests.get(url, headers=headers, timeout=15)
        resp.raise_for_status()
        resp.encoding = 'EUC-KR'  # 한글 깨짐 방지
        
        text = resp.text
        trs = re.findall(r'<tr[^>]*>(.*?)</tr>', text, re.DOTALL)
        
        stocks = []
        for tr in trs:
            tds = re.findall(r'<td[^>]*>(.*?)</td>', tr, re.DOTALL)
            cells = [re.sub(r'<[^>]+>', '', td).strip() for td in tds]
            if len(cells) >= 3 and re.match(r'^[0-9A-Z]{6}$', cells[2]):
                stocks.append({
                    'name': cells[0],
                    'market': cells[1],
                    'symbol': cells[2],
                })
        
        _krx_stock_list = stocks
        print(f"[KRX] 종목 목록 로드 완료: {len(stocks)}개")
        return stocks
    except Exception as e:
        print(f"[ERROR] KRX 종목 목록 로드 실패: {e}")
        return []


def search_stocks(query: str, limit: int = 0) -> list[dict]:
    """종목명 또는 종목코드로 검색합니다."""
    if not query or len(query) < 1:
        return []
    
    stocks = load_krx_stock_list()
    query_lower = query.lower()
    
    results = []
    for s in stocks:
        if query_lower in s['name'].lower() or query_lower in s['symbol']:
            results.append(s)
            if limit > 0 and len(results) >= limit:
                break
    
    return results


def fetch_naver_stock_name(symbol: str) -> str | None:
    """네이버 금융에서 종목명을 가져옵니다."""
    try:
        url = f"https://finance.naver.com/item/main.naver?code={symbol}"
        headers = {'User-Agent': 'Mozilla/5.0'}
        resp = requests.get(url, headers=headers, timeout=10)
        resp.raise_for_status()
        
        # title 형식: "삼성전자 : Npay 증권" 또는 "삼성전자 : 네이버 금융"
        match = re.search(r'<title>\s*(.+?)\s*:\s*(?:Npay|네이버)', resp.text)
        if match:
            return match.group(1).strip()
        return None
    except Exception:
        return None


def fetch_naver_daily_prices(symbol: str, page: int = 1) -> list:
    """
    네이버 금융 일별 시세 페이지에서 OHLCV 데이터를 가져옵니다.
    Returns: [{'date': 'YYYY-MM-DD', 'open': int, 'high': int, 'low': int, 'close': int, 'volume': int}, ...]
    """
    try:
        url = f"https://finance.naver.com/item/sise_day.naver?code={symbol}&page={page}"
        headers = {'User-Agent': 'Mozilla/5.0'}
        resp = requests.get(url, headers=headers, timeout=10)
        resp.raise_for_status()
        
        text = resp.text
        records = []
        
        # 날짜 위치를 기준으로 텍스트를 행 단위로 분할
        date_matches = list(re.finditer(r'\d{4}\.\d{2}\.\d{2}', text))
        
        for i, dm in enumerate(date_matches):
            date_str = dm.group()
            # 이 날짜부터 다음 날짜(또는 끝)까지의 텍스트를 한 행으로 취급
            start = dm.start()
            end = date_matches[i + 1].start() if i + 1 < len(date_matches) else start + 600
            chunk = text[start:end]
            
            # 이 행 내 태그 사이의 텍스트 중 순수 숫자(콤마 포함)만 필터
            all_between = re.findall(r'>([^<]+)<', chunk)
            nums = [s.strip() for s in all_between if s.strip() and re.match(r'^[\d,]+$', s.strip())]
            
            # 순서: [0]=종가, [1]=전일비(스킵), [2]=시가, [3]=고가, [4]=저가, [5]=거래량
            if len(nums) >= 6:
                records.append({
                    'date': date_str.replace('.', '-'),
                    'close': int(nums[0].replace(',', '')),
                    'open': int(nums[2].replace(',', '')),
                    'high': int(nums[3].replace(',', '')),
                    'low': int(nums[4].replace(',', '')),
                    'volume': int(nums[5].replace(',', '')),
                })
        
        return records
    except Exception as e:
        print(f"[ERROR] 네이버 시세 수집 실패 ({symbol}, page={page}): {e}")
        return []


def fetch_naver_market_cap(symbol: str) -> int | None:
    """네이버 금융에서 현재 시가총액을 가져옵니다."""
    try:
        url = f"https://finance.naver.com/item/main.naver?code={symbol}"
        headers = {'User-Agent': 'Mozilla/5.0'}
        resp = requests.get(url, headers=headers, timeout=10)
        resp.raise_for_status()
        
        # 시가총액 주변에서 숫자 추출 (억원 단위)
        idx = resp.text.find('시가총액')
        if idx >= 0:
            context = resp.text[idx:idx+300]
            # td 또는 em 내 콤마 포함 숫자 찾기
            nums = re.findall(r'([\d,]{4,})', context)
            if nums:
                cap_str = nums[0].replace(',', '')
                return int(cap_str) * 100_000_000  # 억원 -> 원
        return None
    except Exception:
        return None


def fetch_stock_data(symbol: str, pages: int = 25) -> tuple[str | None, list]:
    """
    종목의 일별 시세 데이터를 수집합니다.
    Returns: (종목명, [시세 레코드 리스트])
    """
    name = fetch_naver_stock_name(symbol)
    if not name:
        return None, []
    
    all_records = []
    for page in range(1, pages + 1):
        records = fetch_naver_daily_prices(symbol, page)
        if not records:
            break
        all_records.extend(records)
        import time
        time.sleep(0.3)  # 요청 간격
    
    # 시가총액은 최신일 데이터에만 추가 (네이버는 현재 시총만 제공)
    market_cap = fetch_naver_market_cap(symbol)
    if all_records and market_cap:
        all_records[0]['market_cap'] = market_cap
    
    return name, all_records
