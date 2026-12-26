"""Refreshes the ranked win-rate tables once a day.

Source of the numbers: BrawlZone (https://brawlzone.net), read politely: robots.txt is checked on every run,
about 45 pages a day, one at a time, with a pause between them. Portrait and pin art for new brawlers: BrawlAPI /
Brawlify CDN; only small colour prints (40x40 and 36x36 numbers) are stored, never the pictures.
Nothing is written unless every check passes, so a broken page can never replace good data.

  python collect.py            read the sites, rebuild app/
  python collect.py --local D  same, but read saved pages from folder D (tests)
"""
import csv, datetime as dt, hashlib, html.parser, io, json, os, re, sys, time, urllib.error, urllib.request, urllib.robotparser

HERE = os.path.dirname(os.path.abspath(__file__)); SITE = 'https://brawlzone.net'; API = 'https://api.brawlapi.com/v1/brawlers'; CDN = 'https://cdn.brawlify.com/brawlers/'
UA = 'piker-data/1.0 (small daily win-rate mirror)'; PAUSE = 4.0; MATCH_DAYS = 7
MODES = ['gem-grab', 'brawl-ball', 'heist', 'bounty', 'hot-zone', 'knockout']
CLASS = {'Tank': 'TA', 'Assassin': 'AS', 'Controller': 'CO', 'Damage Dealer': 'DD', 'Marksman': 'MA', 'Support': 'SU', 'Artillery': 'AR'}
MONTH = {m: i + 1 for i, m in enumerate('January February March April May June July August September October November December'.split())}


class Bad(Exception):
    pass


# ---- reading pages ----
class Page(html.parser.HTMLParser):
    """Flat list of ('a', href, text) and ('t', text) in reading order."""
    def __init__(self, src):
        super().__init__(convert_charrefs=True); self.out = []; self.href = None; self.buf = []; self.skip = 0; self.feed(src); self.close(); self.text = ' '.join(x[-1] for x in self.out)
    def handle_starttag(self, tag, attrs):
        if tag in ('script', 'style', 'template', 'noscript'): self.skip += 1
        if tag == 'a': self.href = dict(attrs).get('href') or ''; self.buf = []
    def handle_endtag(self, tag):
        if tag in ('script', 'style', 'template', 'noscript') and self.skip: self.skip -= 1
        if tag == 'a' and self.href is not None: self.out.append(('a', self.href, clean(' '.join(self.buf)))); self.href = None
    def handle_data(self, d):
        if self.skip or not d.strip(): return
        if self.href is not None: self.buf.append(d)
        else: self.out.append(('t', clean(d)))
    def links(self, pat):
        for x in self.out:
            if x[0] == 'a':
                m = re.search(pat, x[1].split('?')[0].split('#')[0])
                if m: yield m, x[2]
    def part(self, start, *stops):
        """Items after the heading `start` up to the first of `stops`."""
        a = next((i for i, x in enumerate(self.out) if x[0] == 't' and re.fullmatch(start, x[1], re.I)), None)
        if a is None: return []
        b = next((i for i in range(a + 1, len(self.out)) if self.out[i][0] == 't' and any(re.fullmatch(s, self.out[i][1], re.I) for s in stops)), len(self.out)); return self.out[a + 1:b]


def clean(s): return re.sub(r'\s+', ' ', s.replace('\u2212', '-').replace('\u00a0', ' ')).strip()
def num(s): return float(s.replace(',', ''))
def key(s): return re.sub(r'[^a-z0-9]', '', s.lower())


class Net:
    def __init__(self, local=None):
        self.local, self.n = local, 0; self.robots = urllib.robotparser.RobotFileParser(); self.robots.parse(self.raw(SITE + '/robots.txt').decode('utf-8', 'replace').splitlines())
    def raw(self, url, tries=3):
        if self.local:
            f = os.path.join(self.local, re.sub(r'[^A-Za-z0-9.-]+', '_', url.split('://')[1]))
            if not os.path.exists(f): raise Bad('no saved page ' + f)
            return open(f, 'rb').read()
        for i in range(tries):
            try:
                with urllib.request.urlopen(urllib.request.Request(url, headers={'User-Agent': UA}), timeout=40) as r:
                    if not r.geturl().startswith('https://'): raise Bad('not https ' + url)
                    return r.read(8_000_000)
            except urllib.error.HTTPError as e:
                # the site said no: take that as an answer, never look for another way in
                if e.code in (401, 403, 404, 410, 451) or i == tries - 1: raise Bad('%s %s' % (e.code, url))
            except OSError:
                if i == tries - 1: raise Bad('no answer ' + url)
            time.sleep(20 * (i + 1))
    def page(self, path):
        if not self.robots.can_fetch(UA, SITE + path): raise SystemExit('robots.txt does not allow ' + path + ', stopping')
        if self.n and not self.local: time.sleep(PAUSE)
        self.n += 1; return Page(self.raw(SITE + path).decode('utf-8', 'replace'))


# ---- parsing, each function checks what it returns ----
def tier(p, need):
    rows = {}
    for m, t in p.links(r'^(?:https://brawlzone\.net)?/brawlers/([a-z0-9-]+)$'):
        q = re.search(r'W ([\d.]+) ?% P ([\d.]+) ?% B ([\d.]+) ?%', t)
        if q: rows[m[1]] = [float(q[1]), float(q[2]), float(q[3])]
    n = re.search(r'Based on ([\d,]+) sampled', p.text); d = re.search(r'as of (\d{1,2}) ([A-Z][a-z]+) (20\d\d)', p.text)
    if len(rows) < need or not n: raise Bad('tier list: %d brawlers' % len(rows))
    if any(not 20 < r[0] < 80 or not 0 <= r[1] <= 100 or not 0 <= r[2] <= 100 for r in rows.values()): raise Bad('tier list: odd rates')
    return rows, int(num(n[1])), dt.date(int(d[3]), MONTH[d[2]], int(d[1])) if d and d[2] in MONTH else None


def pool(p):
    o = []
    for m, t in p.links(r'^(?:https://brawlzone\.net)?/maps/([a-z-]+)/([a-z0-9-]+)$'):
        if m[1] in MODES and (m[2], m[1]) not in o: o.append((m[2], m[1]))
    if not 12 <= len(o) <= 60: raise Bad('map pool: %d' % len(o))
    return o


def map_page(p, names):
    top = []
    for m, t in p.links(r'^(?:https://brawlzone\.net)?/brawlers/([a-z0-9-]+)$'):
        q = re.search(r'([\d,]+) ?decided battles', t); w = re.findall(r'([\d.]+) ?%', t)
        if q and w and m[1] not in [x[0] for x in top]: top.append([m[1], float(w[-1]), int(num(q[1]))])
    trios, last = [], []
    sec = p.part(r'Best Ranked trios on .*', r'Matchups on this map', r'Layout')
    for i, x in enumerate(sec):
        if x[0] == 'a':
            m = re.search(r'/brawlers/([a-z0-9-]+)$', x[1])
            if m: last.append(m[1])
        else:
            g = re.search(r'([\d,]+) games', x[1]) or (re.fullmatch(r'[\d,]+', x[1]) and i + 1 < len(sec) and sec[i + 1][-1].startswith('games') and re.match(r'([\d,]+)', x[1]))
            if g and len(last) >= 3:
                w = re.search(r'([\d.]+) ?%', ' '.join(y[-1] for y in sec[i + 1:i + 8]))
                if w and len(set(last[-3:])) == 3: trios.append([last[-3:], float(w[1]), int(num(g[1]))])
                last = []
    duels = []; txt = ' '.join(x[-1] for x in p.part(r'Matchups on this map', r'Layout', r'.* FAQ', r'Other .* maps'))
    for a, how, b, v in re.findall(r"([A-Za-z0-9.&' -]+?) (beats|loses to) ([A-Za-z0-9.&' -]+?) [\d,]+ battles here ([+-] ?[\d.]+)", txt):
        a = a.split('than usual.')[-1]; x, y, z = names.get(key(a)), names.get(key(b)), abs(float(v.replace(' ', '')))
        if x and y and x != y: duels.append([x, y, z] if how == 'beats' else [y, x, z])
    h = re.search(r'The brawlers with the best records on (.+?), an? ', p.text)
    if len(top) < 5 or any(not 25 < t[1] < 85 for t in top): raise Bad('map page: top %d' % len(top))
    return {'en': clean(h[1]) if h else '', 'top': top[:10], 'trios': trios[:5], 'duels': duels[:10]}


def brawler_page(p, slug, names):
    r = {}
    for k, a, b in (('strong', 'Strong against', 'Weak against'), ('weak', 'Weak against', 'Best team-mates'), ('mates', 'Best team-mates', '.*Percentage points above.*')):
        o = []
        for x in p.part(a, b, r'How to counter .*', r'Top players', r'Skins'):
            m = x[0] == 'a' and '/compare/' in x[1] and re.match(r'(.+?) ([\d,]+) ?battles ([+-] ?[\d.]+)', x[2])
            if m and names.get(key(m[1])): o.append([names[key(m[1])], abs(float(m[3].replace(' ', '')))])
        r[k] = o[:5]
    if min(len(r['strong']), len(r['weak'])) < 3: raise Bad('matchups of %s: %s' % (slug, {k: len(v) for k, v in r.items()}))
    return r


def class_of(p): return next((CLASS[x[-1]] for x in p.out[:250] if x[-1] in CLASS), None)


def patch(p, today):
    d = [dt.date(int(y), MONTH[m], int(a)) for a, m, y in re.findall(r'(\d{1,2}) ([A-Z][a-z]+) (20\d\d)', p.text) if m in MONTH]; d = [x for x in d if x <= today]; return max(d) if d else None


# ---- prints of new brawlers ----
def square(im, n, pad):
    from PIL import Image
    im = im.convert('RGBA'); w, h = im.size; s = min(w, h) if not pad else max(w, h)
    if pad: q = Image.new('RGBA', (s, s), (255, 255, 255, 0)); q.paste(im, ((s - w) // 2, (s - h) // 2)); im = q
    else: im = im.crop(((w - s) // 2, (h - s) // 2, (w - s) // 2 + s, (h - s) // 2 + s))
    # resize premultiplied, so that the transparent background does not bleed into the edge
    im = im.convert('RGBa').resize((n, n), Image.BOX).convert('RGBA'); o = bytearray()
    for r, g, b, a in im.getdata(): o += bytes((r, g, b, 1 if a > 247 else 0))
    if sum(o[3::4]) < n * n * 0.25: raise Bad('portrait is almost empty')
    return bytes(o)


def picture(net, kind, bid):
    from PIL import Image
    return Image.open(io.BytesIO(net.raw(CDN + kind + '/' + str(bid) + '.png')))


# ---- files ----
def path(*a): return os.path.join(HERE, *a)
def load(f): return json.load(open(path('state', f), encoding='utf-8'))
def save(f, x):
    with open(path('state', f), 'w', encoding='utf-8') as h: json.dump(x, h, ensure_ascii=False, indent=0, sort_keys=True)
def rows(f): return list(csv.reader(open(path(f), encoding='utf-8'), delimiter='|'))
def put(f, l):
    with open(path(f), 'w', encoding='utf-8', newline='') as h: csv.writer(h, delimiter='|', lineterminator='\n').writerows(l)


def build(st, roster, maps, today):
    ix = {r[0]: i for i, r in enumerate(roster)}; day = dt.date.fromisoformat(st['date'])
    out = ['V|BrawlZone|%s|%s|%s|%s' % (day.strftime('%d.%m.%Y'), ('%.1f млн' % (st['battles'] / 1e6)).replace('.', ','), st['date'], st.get('patch') or '')]
    for r in roster: x = st['all'].get(r[0]); out.append('B|%s|%s|%s|%s|%s' % (r[0], r[1], r[2], x[0] if x else '-', x[2] if x else 0))
    for m in MODES:
        t = st['modes'][m]; n = t['n']; out.append('M|%s|%s' % (m, ';'.join('%d,%s,%d' % (ix[k], v[0], max(1, round(n * max(v[1], .03) / 100))) for k, v in t['rows'].items() if k in ix)))
    info = {r[0]: r for r in maps}
    for s, m in st['pool']:
        d = st['maps'].get(s); i = info.get(s)
        if not d or not i: continue
        j = lambda t: '+'.join(str(ix[k]) for k in t)
        out.append('P|%s|%s|%s|%s|%s|%s|%s|%s' % (s, m, i[2], i[3], ';'.join('%d,%s,%d' % (ix[t[0]], t[1], t[2]) for t in d['top'] if t[0] in ix), ';'.join('%s,%s,%d' % (j(t[0]), t[1], t[2]) for t in d['trios'] if all(k in ix for k in t[0])), ';'.join('%d,%d,%s' % (ix[x], ix[y], v) for x, y, v in d['duels'] if x in ix and y in ix), i[4]))
    for r in roster:
        d = st['match'].get(r[0])
        if d: out.append('X|%d|%s' % (ix[r[0]], '|'.join(';'.join('%d,%s' % (ix[k], v) for k, v in d[c] if k in ix) for c in ('strong', 'weak', 'mates'))))
    return '\n'.join(out) + '\n'


def main():
    local = sys.argv[sys.argv.index('--local') + 1] if '--local' in sys.argv else None; today = dt.datetime.now(dt.timezone.utc).date()
    st = load('last.json')
    # GitHub may skip or delay a scheduled start, so the job is planned a few times a day; the site is still read once
    if os.environ.get('GITHUB_EVENT_NAME') == 'schedule' and st.get('ran') == today.isoformat(): print('already read today'); return
    net = Net(local); roster = rows('roster.csv'); maps = rows('maps.csv'); known = {r[0] for r in roster}; notes = []
    allr, n, day = tier(net.page('/tier-list/ranked'), len([r for r in roster if r[0] in st['all']]) * 9 // 10)
    if not day or not dt.timedelta(0) <= today - day + dt.timedelta(1) <= dt.timedelta(10): raise Bad('date of the table: %s' % day)
    if day < dt.date.fromisoformat(st['date']): raise Bad('table is older than ours')
    # new brawlers: print of the portrait and of the pin, added at the end so that old numbers keep their meaning
    fresh = [s for s in allr if s not in known]; prints = bytearray(open(path('app', 'prints.bin'), 'rb').read()); pins = bytearray(open(path('app', 'pins.bin'), 'rb').read())
    if len(fresh) > 6: raise Bad('too many new brawlers at once: %s' % fresh)
    names = {key(s): s for s in list(known) + fresh}
    if fresh:
        got = json.loads(net.raw(API)); got = {key(b['name']): b for b in (got['list'] if isinstance(got, dict) else got)}
        for s in fresh:
            b = got.get(key(s)); c = b and CLASS.get(b.get('class', {}).get('name')) or class_of(net.page('/brawlers/' + s))
            if not b or not c: notes.append('no art yet for ' + s); allr.pop(s); names.pop(key(s)); continue
            try: a = square(picture(net, 'portraits', b['id']), prints[0], False)
            except Bad as e: notes.append('%s: %s' % (s, e)); allr.pop(s); names.pop(key(s)); continue
            i = len(roster); prints += a; prints[1:3] = (i + 1).to_bytes(2, 'big'); roster.append([s, clean(b['name']), c]); notes.append('new brawler ' + s)
            try: q = square(picture(net, 'emoji', b['id']), pins[0], True); pins += i.to_bytes(2, 'big') + q; pins[1:3] = (int.from_bytes(pins[1:3], 'big') + 1).to_bytes(2, 'big')
            except Bad as e: notes.append('pin of %s: %s' % (s, e))
        known = {r[0] for r in roster}
    st.update(ran=today.isoformat(), all=allr, battles=max(n, 1), date=day.isoformat())
    for m in MODES:
        r, k, _ = tier(net.page('/tier-list/ranked/' + m), len(allr) * 7 // 10); st['modes'][m] = {'n': k, 'rows': {a: b for a, b in r.items() if a in known}}
    st['pool'] = [list(x) for x in pool(net.page('/ranked'))]; info = {r[0]: r for r in maps}; miss = 0
    for s, m in st['pool']:
        try: d = map_page(net.page('/maps/%s/%s' % (m, s)), names)
        except Bad as e: miss += 1; notes.append('%s: %s' % (s, e)); continue
        st['maps'][s] = d
        if s not in info: info[s] = [s, m, d['en'] or s.replace('-', ' ').title(), d['en'] or s.replace('-', ' ').title(), '']; maps.append(info[s]); notes.append('new map %s: Russian name is missing in maps.csv' % s)
    if miss > len(st['pool']) // 4: raise Bad('%d map pages did not read' % miss)
    if sum(len(st['maps'][s]['trios']) for s, _ in st['pool'] if s in st['maps']) < len(st['pool']): notes.append('few trios were read')
    # matchups move slowly: each brawler once a week
    seen = st.setdefault('match_day', {}); order = sorted((s for s in allr), key=lambda s: seen.get(s, '')); miss = 0; part = order[:len(order) // MATCH_DAYS + 1]
    for s in part:
        try: st['match'][s] = brawler_page(net.page('/brawlers/' + s), s, names); seen[s] = today.isoformat()
        except Bad as e: miss += 1; notes.append(str(e))
    if miss > len(part) // 2: raise Bad('matchup pages did not read: ' + '; '.join(notes[-3:]))
    try: d = patch(net.page('/patches'), today); st['patch'] = d.isoformat() if d else st.get('patch')
    except Bad as e: notes.append(str(e))
    write(st, roster, maps, prints, pins, today); print('pages %d, date %s, battles %s, brawlers %d, maps %d, patch %s' % (net.n, st['date'], st['battles'], len(roster), len(st['pool']), st.get('patch'))); print('\n'.join(notes) or 'no remarks')


def write(st, roster, maps, prints, pins, today):
    meta = build(st, roster, maps, today).encode('utf-8'); files = {'meta.txt': meta, 'prints.bin': bytes(prints), 'pins.bin': bytes(pins)}
    if int.from_bytes(prints[1:3], 'big') != len(roster) or len(prints) != 3 + len(roster) * prints[0] ** 2 * 4: raise Bad('prints do not match the roster')
    if not 20_000 < len(meta) < 200_000: raise Bad('meta.txt has %d bytes' % len(meta))
    save('last.json', st); put('roster.csv', roster); put('maps.csv', maps)
    for f, b in files.items(): open(path('app', f), 'wb').write(b)
    open(path('app', 'index.txt'), 'w', encoding='utf-8').write('piker 1\ndate %s\n%s' % (st['date'], ''.join('%s %d %s\n' % (f, len(b), hashlib.sha256(b).hexdigest()) for f, b in files.items())))


if __name__ == '__main__':
    try: main()
    except Bad as e: sys.exit('stopped, nothing changed: %s' % e)
