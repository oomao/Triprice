#!/usr/bin/env python3
"""Pre-market technical screener over the whole TW market (上市 + 上櫃).

Pulls the whole-market daily close quotes from TWSE and TPEx — one request per
exchange per trading day, instead of one FinMind call per stock (which would blow
the hourly quota at ~1,800 stocks) — keeps a rolling window of daily bars under
history/daily/, and writes data/premarket.json: every stock that hits at least one
of the signals below, with the indicators the /screener 盤前 tab shows.

Signals (daily bars, raw prices like most TW charting apps):
  A  權值百大 KD 金叉   market-cap top 100, KD(9) K crosses above D on the day
  B  低檔 KD 金叉       K crosses above D on the day with K < 30
  C  乖離率偏高         20-day bias (close vs MA20) >= +10%
  D  RSI ≤ 40           RSI(15), Wilder smoothing
  E  RSI ≤ 30

history/ sits outside data/ on purpose: the deploy copies data/ to Pages, and the
~80 KB/day bar files are only needed here, not by the browser.

Usage:
    python scripts/fetch_premarket.py                 # fetch recent missing days + compute
    python scripts/fetch_premarket.py --backfill 370  # fill missing days in the last 370 calendar days
    python scripts/fetch_premarket.py --no-fetch      # recompute from history only
"""
import argparse
import json
import math
import re
import sys
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parent.parent
HISTORY_DIR = ROOT / 'history' / 'daily'
META_FILE = ROOT / 'history' / 'meta.json'
OUTPUT_FILE = ROOT / 'data' / 'premarket.json'

TWSE_QUOTES = 'https://www.twse.com.tw/rwd/zh/afterTrading/MI_INDEX'
TPEX_QUOTES = 'https://www.tpex.org.tw/www/zh-tw/afterTrading/dailyQuotes'
TWSE_COMPANIES = 'https://openapi.twse.com.tw/v1/opendata/t187ap03_L'

TAIPEI = timezone(timedelta(hours=8))

# Common stocks only: 4 digits, not starting with 0 (ETFs are 00xx/00xxxA,
# warrants and preferred shares have 5–6 chars or a letter suffix).
STOCK_CODE = re.compile(r'^[1-9]\d{3}$')

KEEP_TRADING_DAYS = 300   # rolling window kept on disk (~14 months)
RECENT_LOOKBACK = 10      # calendar days re-checked on a normal run
MIN_BARS = 40             # fewer bars → indicators not settled yet, skip the stock
THROTTLE = 2.5            # seconds between requests (TWSE bans bursts)

KD_N = 9
KD_LOW = 30
RSI_N = 15
RSI_MID = 40
RSI_LOW = 30
BIAS_N = 20
BIAS_MIN = 10.0
CAP_TOP = 100

# A close-to-close move beyond this can't be a normal session (daily limit ±10%):
# it's a split / capital reduction, so older bars get rescaled onto the new basis.
SPLIT_LO, SPLIT_HI = 0.7, 1.43

SESSION = requests.Session()
SESSION.headers['User-Agent'] = 'Mozilla/5.0 (compatible; triprice-data-bot)'


def now_taipei() -> datetime:
    return datetime.now(TAIPEI)


def get_json(url: str, params: dict | None = None, retries: int = 3):
    for attempt in range(1, retries + 1):
        try:
            r = SESSION.get(url, params=params, timeout=40)
            r.raise_for_status()
            return r.json()
        except (requests.RequestException, ValueError) as e:
            if attempt == retries:
                raise
            print(f'  retry {attempt}/{retries} {url}: {e}')
            time.sleep(8 * attempt)


def num(s) -> float | None:
    """'1,234.50' / '+3.00' / '-0.35 ' → float; '--', '---', '' or text → None."""
    if s is None:
        return None
    t = str(s).replace(',', '').strip()
    try:
        v = float(t)
    except ValueError:
        return None
    return v if math.isfinite(v) else None


def r2(x):
    return None if x is None else round(x, 2)


# ── Exchange fetchers ────────────────────────────────────────────────────────
# Each returns {code: {'name', 'bar': [o, h, l, c, lots, value_m, chg], 'shares'?}}
# or None when the exchange has no quotes for that date (holiday / not published).

def fetch_twse(day: date) -> dict | None:
    ymd = day.strftime('%Y%m%d')
    j = get_json(TWSE_QUOTES, {'date': ymd, 'type': 'ALLBUT0999', 'response': 'json'})
    if j.get('stat') != 'OK' or j.get('date') != ymd:
        return None
    table = next((t for t in j.get('tables', []) if '每日收盤行情' in (t.get('title') or '')), None)
    if not table or not table.get('data'):
        return None
    f = table['fields']
    ix = {k: f.index(k) for k in ('證券代號', '證券名稱', '成交股數', '成交金額', '開盤價',
                                   '最高價', '最低價', '收盤價', '漲跌(+/-)', '漲跌價差')}
    out = {}
    for row in table['data']:
        code = row[ix['證券代號']].strip()
        if not STOCK_CODE.match(code):
            continue
        o, h, l, c = (num(row[ix[k]]) for k in ('開盤價', '最高價', '最低價', '收盤價'))
        if None in (o, h, l, c):
            continue  # no trade that day
        # Sign comes as HTML: <p style= color:red>+</p>, …green>-</p>, or X (不比價).
        m = re.search(r'([+\-X])', re.sub(r'<[^>]+>', '', row[ix['漲跌(+/-)']]))
        sign = m.group(1) if m else ''
        diff = num(row[ix['漲跌價差']])
        chg = None if sign == 'X' or diff is None else (-diff if sign == '-' else diff)
        out[code] = {
            'name': row[ix['證券名稱']].strip(),
            'bar': [o, h, l, c,
                    round((num(row[ix['成交股數']]) or 0) / 1000),
                    round((num(row[ix['成交金額']]) or 0) / 1e6),
                    chg],
        }
    return out or None


def fetch_tpex(day: date) -> dict | None:
    j = get_json(TPEX_QUOTES, {'date': day.strftime('%Y/%m/%d'), 'id': '', 'response': 'json'})
    if str(j.get('stat', '')).lower() != 'ok' or j.get('date') != day.strftime('%Y%m%d'):
        return None
    table = next((t for t in j.get('tables', []) if (t.get('title') or '') == '上櫃股票行情'), None)
    if not table or not table.get('data'):
        return None
    f = table['fields']
    ix = {k: f.index(k) for k in ('代號', '名稱', '收盤', '漲跌', '開盤', '最高', '最低',
                                   '成交股數', '成交金額(元)', '發行股數')}
    out = {}
    for row in table['data']:
        code = row[ix['代號']].strip()
        if not STOCK_CODE.match(code):
            continue
        o, h, l, c = (num(row[ix[k]]) for k in ('開盤', '最高', '最低', '收盤'))
        if None in (o, h, l, c):
            continue
        out[code] = {
            'name': row[ix['名稱']].strip(),
            'shares': num(row[ix['發行股數']]),
            'bar': [o, h, l, c,
                    round((num(row[ix['成交股數']]) or 0) / 1000),
                    round((num(row[ix['成交金額(元)']]) or 0) / 1e6),
                    num(row[ix['漲跌']])],  # '除息' etc. → None
        }
    return out or None


def fetch_twse_shares() -> dict:
    """{code: issued common shares} for 上市 companies (TWSE open data)."""
    rows = get_json(TWSE_COMPANIES)
    out = {}
    for x in rows:
        code = str(x.get('公司代號', '')).strip()
        s = num(x.get('已發行普通股數或TDR原股發行股數'))
        if STOCK_CODE.match(code) and s:
            out[code] = s
    return out


# ── History store ────────────────────────────────────────────────────────────

def load_meta() -> dict:
    if META_FILE.exists():
        return json.loads(META_FILE.read_text(encoding='utf-8'))
    return {'no_trade': [], 'stocks': {}}


def save_meta(meta: dict):
    META_FILE.parent.mkdir(parents=True, exist_ok=True)
    meta['no_trade'] = sorted(set(meta['no_trade']))
    meta['stocks'] = dict(sorted(meta['stocks'].items()))
    META_FILE.write_text(json.dumps(meta, ensure_ascii=False, separators=(',', ':')) + '\n',
                         encoding='utf-8')


def stored_dates() -> set[str]:
    return {p.stem for p in HISTORY_DIR.glob('*.json')} if HISTORY_DIR.exists() else set()


def fetch_range(start: date, end: date, meta: dict) -> int:
    """Fetch every weekday in [start, end] not yet stored. Returns days added."""
    have = stored_dates()
    no_trade = set(meta['no_trade'])
    today = now_taipei().date()
    todo = [start + timedelta(days=i) for i in range((end - start).days + 1)]
    todo = [d for d in todo if d.weekday() < 5 and d.isoformat() not in have
            and d.isoformat() not in no_trade]
    if todo:
        print(f'Fetching {len(todo)} day(s): {todo[0]} … {todo[-1]}')
    added = 0
    HISTORY_DIR.mkdir(parents=True, exist_ok=True)
    for d in todo:
        iso = d.isoformat()
        twse = fetch_twse(d)
        time.sleep(THROTTLE)
        if twse is None:
            # Today's quotes may simply not be published yet — only past dates
            # are recorded as non-trading so they're never re-requested.
            if d < today:
                meta['no_trade'].append(iso)
                print(f'  {iso}: no trading')
            else:
                print(f'  {iso}: TWSE not published yet')
            continue
        tpex = fetch_tpex(d)
        time.sleep(THROTTLE)
        if tpex is None:
            # TWSE traded but TPEx has nothing: not published yet or an API hiccup.
            # Don't store a half day (OTC stocks would get a fake gap); retry next run.
            print(f'  {iso}: TWSE ok but TPEx empty — skipped, will retry')
            continue
        bars = {}
        for mkt, quotes in (('L', twse), ('O', tpex)):
            for code, q in quotes.items():
                bars[code] = q['bar']
                st = meta['stocks'].setdefault(code, {})
                if iso >= st.get('d', ''):   # names/market from the newest day seen
                    st.update({'n': q['name'], 'm': mkt, 'd': iso})
                    if q.get('shares'):
                        st['s'] = q['shares']
        (HISTORY_DIR / f'{iso}.json').write_text(
            json.dumps({'date': iso, 'bars': dict(sorted(bars.items()))},
                       separators=(',', ':'), allow_nan=False) + '\n',
            encoding='utf-8')
        added += 1
        print(f'  {iso}: {len(twse)} 上市 + {len(tpex)} 上櫃')
    return added


def prune_history():
    files = sorted(HISTORY_DIR.glob('*.json'))
    for p in files[:-KEEP_TRADING_DAYS]:
        p.unlink()


def load_series() -> tuple[list[str], dict]:
    """→ (sorted trading dates, {code: [(date, o, h, l, c, lots, value_m, chg), …]})."""
    dates, series = [], {}
    for p in sorted(HISTORY_DIR.glob('*.json')):
        day = json.loads(p.read_text(encoding='utf-8'))
        d = day['date']
        dates.append(d)
        for code, b in day['bars'].items():
            series.setdefault(code, []).append((d, *b))
    return dates, series


# ── Indicators ───────────────────────────────────────────────────────────────

def adjust_splits(bars: list) -> list:
    """Rescale bars before a split / capital-reduction gap onto the latest basis."""
    out = [list(b) for b in bars]
    for i in range(len(out) - 1, 0, -1):
        prev_c, o = out[i - 1][4], out[i][1]
        if prev_c and o:
            ratio = o / prev_c
            if ratio < SPLIT_LO or ratio > SPLIT_HI:
                for j in range(i):
                    for k in (1, 2, 3, 4):
                        out[j][k] *= ratio
    return out


def kd(highs, lows, closes, n=KD_N):
    """Taiwan-style KD: RSV over n bars, K = 2/3·K' + 1/3·RSV, D = 2/3·D' + 1/3·K, seeded at 50."""
    ks, ds = [], []
    k = d = 50.0
    for i in range(len(closes)):
        if i < n - 1:
            ks.append(None)
            ds.append(None)
            continue
        hi = max(highs[i - n + 1:i + 1])
        lo = min(lows[i - n + 1:i + 1])
        rsv = 50.0 if hi == lo else (closes[i] - lo) / (hi - lo) * 100
        k = k * 2 / 3 + rsv / 3
        d = d * 2 / 3 + k / 3
        ks.append(k)
        ds.append(d)
    return ks, ds


def rsi(closes, n=RSI_N):
    """Wilder RSI: first average = simple mean of n changes, then (prev·(n-1) + x) / n."""
    if len(closes) <= n:
        return None
    gains = [max(closes[i] - closes[i - 1], 0) for i in range(1, len(closes))]
    losses = [max(closes[i - 1] - closes[i], 0) for i in range(1, len(closes))]
    ag = sum(gains[:n]) / n
    al = sum(losses[:n]) / n
    for g, l in zip(gains[n:], losses[n:]):
        ag = (ag * (n - 1) + g) / n
        al = (al * (n - 1) + l) / n
    if al == 0:
        return 100.0 if ag > 0 else 50.0
    return 100 - 100 / (1 + ag / al)


def bias(closes, n=BIAS_N):
    if len(closes) < n:
        return None
    ma = sum(closes[-n:]) / n
    return (closes[-1] - ma) / ma * 100 if ma else None


# ── Screener ─────────────────────────────────────────────────────────────────

def compute(meta: dict) -> dict | None:
    dates, series = load_series()
    if not dates:
        print('No history yet — run with --backfill first.', file=sys.stderr)
        return None
    latest = dates[-1]
    stocks = []
    for code, bars in series.items():
        if bars[-1][0] != latest or len(bars) < MIN_BARS:
            continue  # didn't trade on the latest day, or too new to judge
        adj = adjust_splits(bars)
        highs = [b[2] for b in adj]
        lows = [b[3] for b in adj]
        closes = [b[4] for b in adj]
        ks, ds = kd(highs, lows, closes)
        k, d, k0, d0 = ks[-1], ds[-1], ks[-2], ds[-2]
        cross = k0 is not None and k0 <= d0 and k > d
        _, o, h, l, c, lots, value_m, chg = bars[-1]
        if chg is None:  # 不比價 / 除權息 day: fall back to the (adjusted) previous close
            chg = c - adj[-2][4]
        prev = c - chg
        info = meta['stocks'].get(code, {})
        shares = info.get('s')
        stocks.append({
            'code': code,
            'name': info.get('n', code),
            'mkt': '上櫃' if info.get('m') == 'O' else '上市',
            'close': c,
            'chg': r2(chg),
            'chg_pct': r2(chg / prev * 100) if prev else None,
            'vol': lots,
            'value': value_m,
            'k': round(k, 1),
            'd': round(d, 1),
            'cross': cross,
            'rsi': None if (x := rsi(closes)) is None else round(x, 1),
            'bias': None if (x := bias(closes)) is None else round(x, 1),
            'mcap': c * shares if shares else None,
        })

    by_cap = sorted((s for s in stocks if s['mcap']), key=lambda s: -s['mcap'])
    for i, s in enumerate(by_cap, 1):
        s['cap_rank'] = i

    counts = dict.fromkeys('ABCDE', 0)
    rows = []
    for s in stocks:
        hits = ''
        if s['cross'] and s.get('cap_rank', 10 ** 9) <= CAP_TOP:
            hits += 'A'
        if s['cross'] and s['k'] < KD_LOW:
            hits += 'B'
        if s['bias'] is not None and s['bias'] >= BIAS_MIN:
            hits += 'C'
        if s['rsi'] is not None and s['rsi'] <= RSI_MID:
            hits += 'D'
        if s['rsi'] is not None and s['rsi'] <= RSI_LOW:
            hits += 'E'
        if not hits:
            continue
        for h in hits:
            counts[h] += 1
        s['hits'] = hits
        s.setdefault('cap_rank', None)
        del s['mcap']
        rows.append(s)
    rows.sort(key=lambda s: -s['vol'])

    return {
        'date': latest,
        'generated': now_taipei().isoformat(timespec='seconds').replace('T', ' '),
        'universe': len(stocks),
        'history_days': len(dates),
        'params': {'kd_n': KD_N, 'kd_low': KD_LOW, 'rsi_n': RSI_N, 'rsi_mid': RSI_MID,
                   'rsi_low': RSI_LOW, 'bias_n': BIAS_N, 'bias_min': BIAS_MIN, 'cap_top': CAP_TOP},
        'counts': counts,
        'rows': rows,
    }


def write_output(out: dict) -> bool:
    """Write only when something besides the timestamp changed (no churn commits)."""
    if OUTPUT_FILE.exists():
        old = json.loads(OUTPUT_FILE.read_text(encoding='utf-8'))
        if {k: v for k, v in old.items() if k != 'generated'} == \
           {k: v for k, v in out.items() if k != 'generated'}:
            print('premarket.json unchanged')
            return False
    OUTPUT_FILE.write_text(json.dumps(out, ensure_ascii=False, separators=(',', ':'),
                                      allow_nan=False) + '\n', encoding='utf-8')
    print(f"Wrote {OUTPUT_FILE.relative_to(ROOT)}: {out['date']} · {len(out['rows'])} rows · {out['counts']}")
    return True


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--backfill', type=int, metavar='DAYS',
                    help='fill missing trading days within the last DAYS calendar days')
    ap.add_argument('--no-fetch', action='store_true', help='recompute from stored history only')
    args = ap.parse_args()

    meta = load_meta()
    if not args.no_fetch:
        today = now_taipei().date()
        start = today - timedelta(days=args.backfill or RECENT_LOOKBACK)
        try:
            fetch_range(start, today, meta)
        finally:
            save_meta(meta)  # keep no_trade / names even if a request blew up midway
        try:
            shares = fetch_twse_shares()
            for code, s in shares.items():
                if code in meta['stocks']:
                    meta['stocks'][code]['s'] = s
            save_meta(meta)
        except Exception as e:  # market-cap rank just uses the last known share counts
            print(f'  TWSE share counts unavailable ({e}); keeping previous')
        prune_history()

    out = compute(meta)
    if out:
        write_output(out)


if __name__ == '__main__':
    main()
