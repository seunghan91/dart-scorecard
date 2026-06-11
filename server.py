#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
DART 재무 스코어카드 — 캐시 퍼스트 프록시 서버

구조:
  요청 → 로컬 캐시(cache/*.json) 조회
       ├─ HIT  → 즉시 반환 (DART 호출 0건)
       └─ MISS → DART OpenAPI 호출 → 캐시 저장 → 반환

실행:
  DART_API_KEY=발급키 python3 server.py
  → http://localhost:8765
"""
import json, os, sys, zipfile, io, pathlib, urllib.request, urllib.parse
import xml.etree.ElementTree as ET
from http.server import HTTPServer, BaseHTTPRequestHandler

HERE = pathlib.Path(__file__).parent
CACHE = HERE / 'cache'
CACHE.mkdir(exist_ok=True)
PORT = 8765
DART = 'https://opendart.fss.or.kr/api'

KEY = os.environ.get('DART_API_KEY') or sys.exit(
    'DART_API_KEY 없음 — https://opendart.fss.or.kr 에서 무료 발급 후 '
    'DART_API_KEY=발급키 python3 server.py 로 실행하세요')


def fetch(url):
    with urllib.request.urlopen(url, timeout=15) as r:
        return r.read()


# ---------- 기업코드: 벌크 1회 다운로드 → 로컬 검색 (캐시 퍼스트 원칙 #1) ----------
def corp_table():
    f = CACHE / 'corpcode.json'
    if f.exists():
        return json.loads(f.read_text()), True
    raw = fetch(f'{DART}/corpCode.xml?crtfc_key={KEY}')
    with zipfile.ZipFile(io.BytesIO(raw)) as z:
        xml = z.read(z.namelist()[0])
    rows = []
    for el in ET.fromstring(xml).iter('list'):
        stock = (el.findtext('stock_code') or '').strip()
        if stock:  # 상장사만
            rows.append({'corp_code': el.findtext('corp_code'),
                         'name': el.findtext('corp_name'), 'stock': stock})
    f.write_text(json.dumps(rows, ensure_ascii=False))
    return rows, False


# ---------- 재무제표: (corp, 연도, 보고서) 불변 → 영구 캐시 (원칙 #2) ----------
ACCOUNTS = {'부채총계': 'debt', '자본총계': 'equity', '유동자산': 'cur_assets',
            '유동부채': 'cur_liab', '매출액': 'revenue', '수익(매출액)': 'revenue',
            '영업이익': 'op_income', '영업이익(손실)': 'op_income'}


def num(s):
    try:
        return int(str(s).replace(',', ''))
    except (ValueError, TypeError):
        return None


def fin_data(corp_code, year, reprt='11011'):
    f = CACHE / f'{corp_code}_{year}_{reprt}.json'
    if f.exists():
        return json.loads(f.read_text()), True
    for fs_div in ('CFS', 'OFS'):  # 연결 우선, 없으면 별도
        q = urllib.parse.urlencode({'crtfc_key': KEY, 'corp_code': corp_code,
                                    'bsns_year': year, 'reprt_code': reprt, 'fs_div': fs_div})
        d = json.loads(fetch(f'{DART}/fnlttSinglAcntAll.json?{q}'))
        if d.get('status') == '000':
            vals = {}
            for row in d['list']:
                k = ACCOUNTS.get(row.get('account_nm', '').strip())
                if k and k not in vals:
                    v = num(row.get('thstrm_amount'))
                    if v is not None:
                        vals[k] = v
            out = {'year': year, 'fs_div': fs_div, 'vals': vals}
            f.write_text(json.dumps(out, ensure_ascii=False))
            return out, False
    return None, False


def scorecard(corp):
    for year in ('2025', '2024'):  # 최신 사업보고서부터
        d, hit = fin_data(corp['corp_code'], year)
        if d and d['vals']:
            v = d['vals']
            pct = lambda a, b: round(a / b * 100, 1) if a is not None and b else None
            return {'name': corp['name'], 'stock': corp['stock'], 'year': d['year'],
                    'fs_div': d['fs_div'], 'cache_hit': hit,
                    'metrics': {
                        '부채비율': {'value': pct(v.get('debt'), v.get('equity')), 'unit': '%',
                                  'desc': '부채총계 ÷ 자본총계', 'good_low': True},
                        '영업이익률': {'value': pct(v.get('op_income'), v.get('revenue')), 'unit': '%',
                                   'desc': '영업이익 ÷ 매출액', 'good_low': False},
                        '유동비율': {'value': pct(v.get('cur_assets'), v.get('cur_liab')), 'unit': '%',
                                  'desc': '유동자산 ÷ 유동부채', 'good_low': False}}}
    return None


# ---------- HTTP ----------
class H(BaseHTTPRequestHandler):
    def _json(self, obj, code=200):
        b = json.dumps(obj, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header('Content-Type', 'application/json; charset=utf-8')
        self.end_headers()
        self.wfile.write(b)

    def do_GET(self):
        u = urllib.parse.urlparse(self.path)
        q = urllib.parse.parse_qs(u.query)
        try:
            if u.path == '/':
                self.send_response(200)
                self.send_header('Content-Type', 'text/html; charset=utf-8')
                self.end_headers()
                self.wfile.write((HERE / 'index.html').read_bytes())
            elif u.path == '/api/score':
                name = q.get('q', [''])[0].strip()
                table, _ = corp_table()
                corp = next((c for c in table if c['name'] == name), None) or \
                       next((c for c in table if name and name in c['name']), None)
                if not corp:
                    return self._json({'error': f'"{name}" 상장사를 찾을 수 없습니다'}, 404)
                card = scorecard(corp)
                if not card:
                    return self._json({'error': f'{corp["name"]} 재무제표를 가져오지 못했습니다'}, 502)
                self._json(card)
            else:
                self._json({'error': 'not found'}, 404)
        except Exception as e:
            self._json({'error': str(e)}, 500)

    def log_message(self, fmt, *a):
        sys.stderr.write(f'  {getattr(self, "path", "?")}\n')


if __name__ == '__main__':
    print(f'▶ http://localhost:{PORT}  (캐시: {CACHE}/)')
    HTTPServer(('127.0.0.1', PORT), H).serve_forever()
