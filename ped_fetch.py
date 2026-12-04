"""보행자 시뮬레이션 자료 받기 (GitHub Actions 용, 12/4) — 중계 서버 /api/seoul-raw 를 통해 받음

  python ped_fetch.py net <구코드> --out raw/walknet_<구>.json.gz
      서울시 도보 네트워크(TbTraficWlkNet). 서울시 API 는 페이지 순서가 고정되지 않아 같은 행이 반복·누락되므로
      여러 번 받아 합침 (12/4 영등포: 1회 15,735 → 6회째 22,800 전부)
  python ped_fetch.py spop --at "YYYY-MM-DD HH:00" --out-dir spop
      그 시각과 같은 요일·같은 시간의 가장 최근 행정동별 생활인구(Spop250mLocalResdDong, 약 5일 늦게 올라옴)
      → spop/spop_<날짜>.json.gz (그 시간 427개 동만)
"""
import os, sys, json, gzip, time, argparse, datetime, urllib.parse
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import sim_auto as A

GU = {'11110': '종로구', '11140': '중구', '11170': '용산구', '11200': '성동구', '11215': '광진구', '11230': '동대문구', '11260': '중랑구',
      '11290': '성북구', '11305': '강북구', '11320': '도봉구', '11350': '노원구', '11380': '은평구', '11410': '서대문구', '11440': '마포구',
      '11470': '양천구', '11500': '강서구', '11530': '구로구', '11545': '금천구', '11560': '영등포구', '11590': '동작구', '11620': '관악구',
      '11650': '서초구', '11680': '강남구', '11710': '송파구', '11740': '강동구'}


def page(api, svc, s, params):
    q = urllib.parse.urlencode(dict(svc=svc, s=s, e=s + 999, **params))
    err = None
    for k in range(4):
        try:
            j = A.get_json('%s/api/seoul-raw?%s' % (api, q))
            body = j.get(svc)
            if body and body.get('row') is not None:
                return body.get('list_total_count', 0), body['row']
            code = ((body or {}).get('RESULT') or j.get('RESULT') or {}).get('CODE', '')
            if code == 'INFO-200':
                return 0, []
            err = str(j)[:150]
        except Exception as e:
            err = e
        time.sleep(2 * (k + 1))
    raise RuntimeError('받기 실패 %s %d %s: %s' % (svc, s, params, err))


def all_rows(api, svc, params):
    total, rows = page(api, svc, 1, params)
    for s in range(1001, total + 1, 1000):
        rows += page(api, svc, s, params)[1]
    return total, rows


def cmd_net(a):
    gu = GU.get(a.gu, a.gu)
    key = lambda x: '%s:%s' % (x['NODE_TYPE'], x['LNKG_ID'] if x['NODE_TYPE'] == 'LINK' else x['NODE_ID'])
    seen, still, total = {}, 0, 0
    for r in range(1, a.rounds + 1):
        before = len(seen)
        total, rows = all_rows(a.api, 'TbTraficWlkNet', {'SGG_NM': gu})
        for x in rows:
            seen.setdefault(key(x), x)
        print('%s %d회째: 고유 %d / 전체 %d' % (gu, r, len(seen), total), flush=True)
        if len(seen) >= total:
            break
        if len(seen) == before:
            still += 1
            if still >= 2:
                break
        else:
            still = 0
        time.sleep(2)
    if len(seen) < total:
        print('[주의] %s 고유 행이 전체보다 적음 %d < %d' % (gu, len(seen), total))
    os.makedirs(os.path.dirname(os.path.abspath(a.out)), exist_ok=True)
    with gzip.open(a.out, 'wt', encoding='utf-8') as f:
        json.dump(list(seen.values()), f, ensure_ascii=False)


def cmd_spop(a):
    at = datetime.datetime.strptime(a.at, '%Y-%m-%d %H:%M') if a.at else datetime.datetime.utcnow() + datetime.timedelta(hours=9)
    hh = '%02d' % at.hour
    os.makedirs(a.out_dir, exist_ok=True)
    for wk in range(1, 5):   # 1~4주 전 같은 요일 (보통 1주 전 자료가 있음)
        d = (at - datetime.timedelta(days=7 * wk)).strftime('%Y%m%d')
        total, rows = all_rows(a.api, 'Spop250mLocalResdDong', {'YMD': d, 'TT': hh})
        if rows:
            out = os.path.join(a.out_dir, 'spop_%s.json.gz' % d)
            with gzip.open(out, 'wt', encoding='utf-8') as f:
                json.dump([{'d': r['YMD'], 'h': r['TT'], 'dong': r['H_DNG_CD'].strip(), 'p': float(r['SPOP'])} for r in rows], f)
            print('생활인구 %s %s시 %d개 동 → %s' % (d, hh, len(rows), out))
            return
        print('생활인구 %s %s시 자료 없음' % (d, hh))
    sys.exit('생활인구를 못 받음')


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('what', choices=['net', 'spop'])
    ap.add_argument('gu', nargs='?')
    ap.add_argument('--api', default=A.API_DEFAULT)
    ap.add_argument('--out', default=None)
    ap.add_argument('--out-dir', default='spop')
    ap.add_argument('--at', default=None)
    ap.add_argument('--rounds', type=int, default=8)
    a = ap.parse_args()
    if a.what == 'net':
        a.out = a.out or 'raw/walknet_%s.json.gz' % a.gu
        cmd_net(a)
    else:
        cmd_spop(a)


if __name__ == '__main__':
    main()
