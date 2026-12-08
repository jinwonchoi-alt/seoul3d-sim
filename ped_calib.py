"""보행자 시뮬레이션 ↔ S-DoT 유동인구 센서 비교 (12/7)

센서 한 대 주변(기본 40m)을 10분 동안 지나간 시뮬레이션 보행자 수와, 같은 요일·같은 시간(생활인구 기준일)의
센서 10분 값 평균을 견줌. 센서 120여 대의 중앙값 비율로 '걷는 사람 비율(WALK_SHARE)'을 맞추는 근거로 씀.
  - 센서는 와이파이·CCTV 계수라 한 대 한 대는 부정확함 → 중앙값과 순위 상관(공간 분포가 맞는지)으로 판단
  - 결과: ped_calib.json {at, hh, spop_day, share, n, ratio_median, ratio_mean, spearman, by_region, sensors:[...]}

사용: python ped_calib.py --ped-dir sim/ped --sensors sdot_sensors.json --out ped_calib.json
      (시험) --sdot-file sdot_20261127.json.gz  (받아 둔 센서 자료)
"""
import os, sys, json, gzip, math, time, argparse, collections
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import sim_auto as A
import numpy as np

R_DEFAULT = 40.0


def fetch_day(api, ymd_dash, log=print):
    """그날 센서 자료를 여러 번 받아 합침 (서울시 API 는 페이지 순서가 바뀌어 같은 행이 반복·누락됨)"""
    from ped_fetch import page
    seen, total, still = {}, 0, 0
    for rnd in range(8):
        total, rows = page(api, 'IotVdata018', 1, {'REG_DTTM': ymd_dash})
        s, n0 = 1, len(seen)
        while True:
            for r in rows:
                seen[(r['SERIAL_NO'], r['SENSING_TIME'])] = r
            s += 1000
            if s > total:
                break
            _, rows = page(api, 'IotVdata018', s, {'REG_DTTM': ymd_dash})
        still = still + 1 if len(seen) == n0 else 0
        log('센서 자료 %s %d회째: 고유 %d / 전체 %d' % (ymd_dash, rnd + 1, len(seen), total))
        if len(seen) >= total or still >= 2:
            break
        time.sleep(2)
    return list(seen.values())


def decode(v, scale):
    """[t0, lon, lat, spd, (dlon, dlat, spd)*] → 위·경도 배열 (첫 점 다음은 변화량)"""
    a = np.asarray(v[1:], dtype=np.float64)
    return np.cumsum(a[0::3]) / scale, np.cumsum(a[1::3]) / scale


def spearman(a, b):
    if len(a) < 4:
        return None
    ra = np.argsort(np.argsort(a)); rb = np.argsort(np.argsort(b))
    return float(np.corrcoef(ra, rb)[0, 1])


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--ped-dir', required=True)
    ap.add_argument('--sensors', required=True)
    ap.add_argument('--api', default=A.API_DEFAULT)
    ap.add_argument('--sdot-file', default=None)
    ap.add_argument('--radius', type=float, default=R_DEFAULT)
    ap.add_argument('--out', required=True)
    ap.add_argument('--hist-url', default=None, help='지난 기록 calib_hist.json 주소 (Pages) — 받아서 이번 결과를 덧붙임')
    ap.add_argument('--hist-out', default=None, help='시간대별 기록 calib_hist.json (12/8: calib.json 은 매시간 덮어써져 비교가 어려움)')
    a = ap.parse_args()
    from shapely.geometry import shape, Point
    gus = [(str(f['properties']['sig']), shape(f['geometry'])) for f in
           json.load(open(os.path.join(os.path.dirname(os.path.abspath(__file__)), 'seoul_gu.json'), encoding='utf-8'))['features']]
    sensors = json.load(open(a.sensors, encoding='utf-8'))
    for s in sensors:
        p = Point(s['lon'], s['lat'])
        s['gu'] = next((c for c, g in gus if g.contains(p)), None)
    # 시뮬레이션 파일: 시각·생활인구 기준일은 파일 meta 에서
    files = {}
    for fn in sorted(os.listdir(a.ped_dir)):
        if fn.endswith('.json.gz') and fn[:-8].isdigit():
            files[fn[:-8]] = os.path.join(a.ped_dir, fn)
    if not files:
        sys.exit('보행자 시뮬레이션 파일 없음')
    meta = {}
    sim_cnt = {}
    for gu, f in files.items():
        d = json.load(gzip.open(f, 'rt', encoding='utf-8'))
        meta = {k: d.get(k) for k in ('at', 'spop_day', 'share', 'gen', 'shop_beta', 'sub_scale', 'office_beta', 'office_n', 'shop_n', 'mk', 'sw')}
        sc = d.get('scale', 1e5)
        mine = [s for s in sensors if s['gu'] == gu]
        if not mine:
            continue
        cx = np.array([s['lon'] for s in mine]); cy = np.array([s['lat'] for s in mine])
        kx = 111320 * math.cos(math.radians(37.55)); ky = 110540
        cnt = np.zeros(len(mine), dtype=int)
        for v in d['v']:
            if len(v) < 7:
                continue
            lon, lat = decode(v, sc)
            dx = (lon[:, None] - cx[None, :]) * kx; dy = (lat[:, None] - cy[None, :]) * ky
            cnt += (np.sqrt(dx * dx + dy * dy).min(axis=0) < a.radius)
        for s, c in zip(mine, cnt):
            sim_cnt[s['c']] = int(c)
        print('%s: 센서 %d대, 보행자 경로 %d개' % (gu, len(mine), len(d['v'])))
    at = meta.get('at') or ''
    hh = at[11:13]
    sd = str(meta.get('spop_day') or '')
    ymd = '%s-%s-%s' % (sd[:4], sd[4:6], sd[6:8])
    # 센서 실측: 생활인구 기준일의 그 시간 10분 값 평균
    if a.sdot_file:
        rows = json.load(gzip.open(a.sdot_file, 'rt', encoding='utf-8'))
    else:
        rows = fetch_day(a.api, ymd)
    obs, region = collections.defaultdict(list), {}
    for r in rows:
        if r['SENSING_TIME'][11:13] != hh:
            continue
        try:
            code = int(r['SERIAL_NO'])
            obs[code].append(float(r['VISITOR_COUNT']))
            region[code] = r.get('REGION')
        except Exception:
            pass
    out_s = []
    for s in sensors:
        c = s['c']
        if c in sim_cnt and obs.get(c):
            o = float(np.mean(obs[c]))
            out_s.append({'c': c, 'gu': s['gu'], 'region': region.get(c), 'obs': round(o, 1), 'sim': sim_cnt[c], 'n': len(obs[c]),
                          'lon': s['lon'], 'lat': s['lat']})
    use = [x for x in out_s if x['obs'] > 0 and x['sim'] > 0]
    ratios = np.array([x['obs'] / x['sim'] for x in use]) if use else np.array([])
    by_reg = {}
    for reg in sorted(set(x['region'] for x in use if x['region'])):
        rr = np.array([x['obs'] / x['sim'] for x in use if x['region'] == reg])
        by_reg[reg] = {'n': len(rr), 'ratio_median': round(float(np.median(rr)), 2)}
    res = {'gen': meta.get('gen'), 'at': at, 'hh': hh, 'spop_day': sd, 'share': meta.get('share'), 'radius_m': a.radius,
           'sensors_total': len(sensors), 'n': len(out_s), 'n_used': len(use),
           'sum_obs': round(sum(x['obs'] for x in out_s), 1), 'sum_sim': sum(x['sim'] for x in out_s),
           'ratio_median': round(float(np.median(ratios)), 3) if len(ratios) else None,
           'ratio_mean': round(float(np.mean(ratios)), 3) if len(ratios) else None,
           'spearman': round(spearman([x['obs'] for x in out_s], [x['sim'] for x in out_s]) or 0, 3) if len(out_s) >= 4 else None,
           'by_region': by_reg, 'sensors': out_s}
    # 검증: 센서 번호 끝자리 0~2 는 보정(sdot_w.json)에 쓰지 않은 '검증용' 센서 — 보정이 진짜 분포를 맞추는지 여기서 봄
    def part(sel):
        u = [x for x in sel if x['obs'] > 0 and x['sim'] > 0]
        rr = np.array([x['obs'] / x['sim'] for x in u]) if u else np.array([])
        return {'n': len(sel), 'ratio_median': round(float(np.median(rr)), 3) if len(rr) else None,
                'spearman': round(spearman([x['obs'] for x in sel], [x['sim'] for x in sel]) or 0, 3) if len(sel) >= 4 else None}
    res['hold'] = part([x for x in out_s if x['c'] % 10 < 3]); res['fit'] = part([x for x in out_s if x['c'] % 10 >= 3])
    # 센서 두 계열(번호 4000 미만 A: 값 130~360 좁은 범위, 4000 이상 B: 1~190)은 세는 방식이 달라 섞으면 순위상관이 묻힘 → 계열별로 따로 (12/8)
    for nm, sel in (('A', lambda x: x['c'] < 4000), ('B', lambda x: x['c'] >= 4000)):
        res['all_' + nm] = part([x for x in out_s if sel(x)])
        res['hold_' + nm] = part([x for x in out_s if sel(x) and x['c'] % 10 < 3])
    with open(a.out, 'w', encoding='utf-8') as f:
        json.dump(res, f, ensure_ascii=False, separators=(',', ':'))
    # 시간대별 기록: 설정(가중치)과 계열별 결과만 한 줄씩 (최근 600개)
    if a.hist_out:
        hist = []
        if a.hist_url:
            try:
                import urllib.request
                hist = json.loads(urllib.request.urlopen(a.hist_url, timeout=30).read().decode('utf-8'))
            except Exception as e:
                print('지난 기록 못 받음 (새로 시작):', e)
        cfg = {k: meta.get(k) for k in ('shop_beta', 'sub_scale', 'office_beta', 'mk', 'sw') if meta.get(k) not in (None, 0)}
        row = {'gen': res['gen'], 'at': at, 'spop_day': sd, 'share': meta.get('share'), 'cfg': cfg,
               'run': os.environ.get('GITHUB_RUN_NUMBER'), 'sha': (os.environ.get('GITHUB_SHA') or '')[:7]}
        for k in ('all_B', 'hold_B', 'all_A', 'hold_A', 'hold'):
            row[k] = res.get(k)
        hist = [h for h in hist if h.get('gen') != row['gen']] + [row]
        with open(a.hist_out, 'w', encoding='utf-8') as f:
            json.dump(hist[-600:], f, ensure_ascii=False, separators=(',', ':'))
        print('기록 %d줄 → %s' % (len(hist[-600:]), a.hist_out))
    print('검증용 센서(보정에 안 씀):', res['hold'], '/ 보정에 쓴 센서:', res['fit'])
    print('계열별 — B(4000번~) 전체:', res['all_B'], 'hold:', res['hold_B'], '/ A(4000번 미만) 전체:', res['all_A'], 'hold:', res['hold_A'])
    print('센서 비교 %s시 (기준일 %s): 센서 %d대 중 %d대 · 실측 합 %.0f / 시뮬 합 %d · 비율 중앙값 %s · 순위상관 %s → %s' % (
        hh, sd, len(sensors), len(out_s), res['sum_obs'], res['sum_sim'], res['ratio_median'], res['spearman'], a.out))


if __name__ == '__main__':
    main()
