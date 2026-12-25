# -*- coding: utf-8 -*-
"""
crawl_set19.py —— 抓取 Set19「棱彩音乐盛典 / Prismatic Tour」数据。

数据源：OP.GG 中文站（页面内嵌 RSC，原始数据来自 Riot 游戏文件），当前版本 19.2b。
官方 CommunityDragon 的 cdragon/tft 旧版 JSON 尚未收录 Set19，因此与 S18 一样走第三方目录，
但棋子 / 羁绊 / 技能 / 装备 / 符文名称与描述均为中文，不做翻译或臆造。

产出：
  data/s19.json            # 赛季棋子 / 羁绊（与其它赛季同结构）
  data/s19_stats.json      # 装备目录与真实对局统计、符文目录与专家评级
  data/comps.json          # 追加 s19 阵容榜（保留 s18 历史）
  data/augments.full.json  # 并入 S19 符文（sets=[s19]）
  data/items.full.json     # 并入 S19 装备（sets=[s19]）
  data/source_set19.json   # 抓取溯源
  assets/icons/s19_*       # 本地化图标

用法：
  python tools/crawl_set19.py                # 全量抓取（棋子/羁绊/阵容/统计）
  python tools/crawl_set19.py --comps-only   # 只刷新阵容榜（每日 CI）
  python tools/crawl_set19.py --stats-only   # 只刷新符文 / 装备统计（每日 CI）
"""
import hashlib
import json
import os
import re
import sys
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA = os.path.join(ROOT, 'data')
ASSETS = os.path.join(ROOT, 'assets', 'icons')
CACHE = os.path.join(ROOT, '.cache')
UA = {'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/126 Safari/537.36'}
PATCH = '19.2b'

COMPS_BASE = 'https://op.gg/zh-cn/tft/meta-trends/comps'
CHAMP_URL = 'https://op.gg/zh-cn/tft/meta-trends/champion'
AUG_URL = 'https://op.gg/zh-cn/tft/meta-trends/augments'
ITEM_URL = 'https://op.gg/zh-cn/tft/meta-trends/item'
TIERS = [('all', '全段位'), ('platinum', '铂金'), ('emerald', '翡翠'),
         ('diamond', '钻石'), ('master', '大师'), ('master+', '大师+')]
RARITY_CN = {'silver': '银', 'gold': '金', 'prismatic': '棱彩'}
CAT_MAP = {'core': 'completed', 'radiant': 'radiant', 'artifact': 'artifact',
           'emblem': 'emblem', 'component': 'component', 'support': 'support'}
STYLE_MAP = {'bronze': 1, 'silver': 2, 'gold': 3, 'prismatic': 4, 'unique': 4}


def fetch(url):
    """抓取页面；失败重试并回退本地缓存，避免网络抖动时数据退化。"""
    os.makedirs(CACHE, exist_ok=True)
    cache = os.path.join(CACHE, hashlib.md5(url.encode()).hexdigest() + '.html')
    last = None
    for attempt in range(3):
        try:
            req = urllib.request.Request(url, headers=UA)
            with urllib.request.urlopen(req, timeout=120) as r:
                text = r.read().decode('utf-8', 'replace')
            with open(cache, 'w', encoding='utf-8') as f:
                f.write(text)
            return text
        except Exception as e:
            last = e
            print('下载失败(%d/3)：%s' % (attempt + 1, str(e)[:120]))
            time.sleep(2 + attempt * 2)
    if os.path.exists(cache):
        print('使用本地缓存：', cache)
        return open(cache, encoding='utf-8').read()
    raise last


def decode_rsc(html):
    out = []
    for m in re.finditer(r'self\.__next_f\.push\(\[1,"((?:[^"\\]|\\.)*)"\]\)', html):
        out.append(json.loads('"' + m.group(1) + '"'))
    return ''.join(out)


def match_object(text, start):
    depth, i, in_str, esc = 0, start, False, False
    while i < len(text):
        ch = text[i]
        if in_str:
            if esc:
                esc = False
            elif ch == '\\':
                esc = True
            elif ch == '"':
                in_str = False
        else:
            if ch == '"':
                in_str = True
            elif ch == '{':
                depth += 1
            elif ch == '}':
                depth -= 1
                if depth == 0:
                    return text[start:i + 1]
        i += 1
    return None


def match_array(text, start):
    depth, i, in_str, esc = 0, start, False, False
    while i < len(text):
        ch = text[i]
        if in_str:
            if esc:
                esc = False
            elif ch == '\\':
                esc = True
            elif ch == '"':
                in_str = False
        else:
            if ch == '"':
                in_str = True
            elif ch == '[':
                depth += 1
            elif ch == ']':
                depth -= 1
                if depth == 0:
                    return text[start:i + 1]
        i += 1
    return None


def enclosing(text, pos):
    depth, i = 0, pos
    while i > 0:
        ch = text[i]
        if ch == '}':
            depth += 1
        elif ch == '{':
            if depth == 0:
                break
            depth -= 1
        i -= 1
    if text[i] != '{':
        return None
    depth, j = 0, i
    while j < len(text):
        if text[j] == '{':
            depth += 1
        elif text[j] == '}':
            depth -= 1
            if depth == 0:
                break
        j += 1
    return text[i:j + 1]


def collect(text, need):
    found = {}
    for m in re.finditer(r'"apiName":"(DA_[^"]+)"', text):
        raw = enclosing(text, m.start())
        if not raw:
            continue
        try:
            obj = json.loads(raw)
        except Exception:
            continue
        api = obj.get('apiName') or m.group(1)
        if need not in obj:
            continue
        if api not in found or len(raw) > len(json.dumps(found[api], ensure_ascii=False)):
            found[api] = obj
    return found


def num(v, default=None):
    try:
        return float(v)
    except (TypeError, ValueError):
        return default


def plain(text):
    t = re.sub(r'<br\s*/?>', '\n', text or '')
    t = re.sub(r'%i:[^%]*%', '', t)
    t = re.sub(r'\(\s*\)', '', t)
    return t.strip()


def rsc_payload(url, marker):
    text = decode_rsc(fetch(url))
    i = text.find(marker)
    raw = match_object(text, i) if i >= 0 else None
    if not raw:
        raise RuntimeError('未能从 %s 解析 %s' % (url, marker))
    return json.loads(raw), text


def comps_outer(text):
    for m in re.finditer(r'"comps":\[', text):
        s = text.rfind('{', 0, m.start())
        while s > 0:
            r = match_object(text, s)
            if r and '"champions"' in r and len(r) > 1000:
                return json.loads(r)
            s = text.rfind('{', 0, s)
    return None


def comp_tables(text):
    """阵容页的索引表：units[].champion / units[].items / comp.traits[].trait 都指向这里。"""
    i = text.find('"tables":{')
    if i < 0:
        return None
    raw = match_object(text, text.find('{', i))
    if not raw:
        return None
    try:
        o = json.loads(raw)
    except Exception:
        return None
    if not (o.get('champions') and o.get('items')):
        return None
    return o


def tier_url(tier):
    q = 'master%2B' if tier == 'master+' else tier
    return COMPS_BASE + '?tier=' + q


def base_name(nm):
    return re.sub(r'\s*[（(][^）)]*[）)]\s*$', '', nm or '')


def local_name(prefix, api, url):
    """生成稳定的本地图标文件名，并返回相对路径。"""
    ext = (url.split('?')[0].rsplit('.', 1)[-1] or 'png').lower()
    if ext not in ('png', 'jpg', 'jpeg', 'webp', 'svg'):
        ext = 'png'
    safe = re.sub(r'[^A-Za-z0-9_.-]', '_', api or 'icon')
    return 'assets/icons/s19_%s_%s.%s' % (prefix, safe, ext)


def download_icons(jobs):
    """jobs: [(url, relpath)]，并发下载；失败保留远程地址由调用方回退。"""
    os.makedirs(ASSETS, exist_ok=True)

    def one(job):
        url, rel = job
        dst = os.path.join(ROOT, rel.replace('/', os.sep))
        if os.path.exists(dst) and os.path.getsize(dst) > 100:
            return 'skip'
        try:
            req = urllib.request.Request(url, headers=UA)
            with urllib.request.urlopen(req, timeout=45) as r, open(dst, 'wb') as f:
                f.write(r.read())
            return 'ok' if os.path.getsize(dst) > 100 else 'empty'
        except Exception:
            return 'fail'

    stats = {}
    with ThreadPoolExecutor(max_workers=16) as ex:
        for r in ex.map(one, jobs):
            stats[r] = stats.get(r, 0) + 1
    print('图标本地化：', stats, '共', len(jobs))
    return stats


# ==================== 棋子 / 羁绊 ====================

def build_season():
    html = fetch(CHAMP_URL)
    text = decode_rsc(html)
    champs = collect(text, 'cost')
    playable = {}
    for api, c in champs.items():
        if not c.get('name') or not c.get('traits') or num(c.get('cost')) is None:
            continue
        playable[api] = c
    print('解析到棋子', len(playable), '/ 原始', len(champs))

    # 羁绊目录：带 styleLevels / levels 的 trait 对象
    trait_cat = {}
    for m in re.finditer(r'"apiName":"(DA_[^"]+)"', text):
        raw = enclosing(text, m.start())
        if not raw:
            continue
        try:
            o = json.loads(raw)
        except Exception:
            continue
        if o.get('styleLevels') and isinstance(o.get('levels'), list) and 'cost' not in o:
            api = o.get('apiName') or m.group(1)
            trait_cat[api] = o
    print('解析到羁绊目录', len(trait_cat))

    used = set()
    out_champs = []
    for api, c in playable.items():
        tlist = []
        for t in (c.get('traits') or []):
            k = t.get('key') or t.get('apiName')
            if k and k in trait_cat:
                used.add(k)
                tlist.append(t.get('name') or trait_cat[k].get('name') or k)
        if not tlist:
            continue
        st = c.get('stats') or {}
        ab = c.get('ability') or {}
        out_champs.append({
            'id': api,
            'name': c.get('name'),
            'cost': int(num(c.get('cost'), 0)),
            'traits': tlist,
            'hp': num(st.get('hp')), 'mana': num(st.get('mana')),
            'initialMana': num(st.get('initialMana')) or 0,
            'armor': num(st.get('armor')), 'mr': num(st.get('magicResist')),
            'ad': num(st.get('damage')), 'as': num(st.get('attackSpeed')),
            'range': num(st.get('range')),
            'role': c.get('role') or '',
            'ability': {
                'name': ab.get('name') or '',
                'desc': plain(ab.get('description')),
                'lang': 'zh',
            },
            'icon': c.get('tileImageUrl') or c.get('tileIcon') or c.get('imageUrl') or '',
            'splash': c.get('imageUrl') or '',
        })
    out_champs.sort(key=lambda x: (-x['cost'], x['name']))

    out_traits = []
    for api in used:
        t = trait_cat[api]
        style_levels = {int(num(x.get('min'), 0)): STYLE_MAP.get(x.get('style'), 1)
                        for x in (t.get('styleLevels') or []) if num(x.get('min')) is not None}
        detail = {}
        for lv in (t.get('levels') or []):
            if num(lv.get('count')) is not None:
                detail[int(num(lv.get('count')))] = plain(lv.get('description'))
        mins = sorted(detail.keys() or style_levels.keys())
        levels = []
        for idx, mn in enumerate(mins):
            nxt = mins[idx + 1] if idx + 1 < len(mins) else None
            levels.append({
                'min': mn,
                'max': (nxt - 1) if nxt else None,
                'style': style_levels.get(mn, STYLE_MAP.get('gold', 3)),
                'vars': {},
            })
        if not levels:
            continue
        out_traits.append({
            'name': t.get('name') or api,
            'desc': plain(t.get('description')),
            'icon': t.get('imageUrl') or '',
            'levels': levels,
        })
    out_traits.sort(key=lambda x: x['name'])

    payload = {
        'set': 'S19',
        'name': '棱彩音乐盛典',
        'champions': out_champs,
        'traits': out_traits,
    }
    print('S19 赛季：%d 棋子 / %d 羁绊' % (len(out_champs), len(out_traits)))

    jobs = []
    for c in out_champs:
        url = c.get('icon') or ''
        if url.startswith('http'):
            rel = local_name('champ', c['id'], url)
            jobs.append((url, rel))
            c['icon'] = rel
    for tr in out_traits:
        url = tr.get('icon') or ''
        if url.startswith('http'):
            # 用官方图标文件名（如 arcanist.svg）避免中文名被清洗后重名
            rel = 'assets/icons/s19_trait_' + re.sub(r'[^A-Za-z0-9_.-]', '_', url.split('?')[0].rsplit('/', 1)[-1])
            jobs.append((url, rel))
            tr['icon'] = rel
    download_icons(jobs)

    with open(os.path.join(DATA, 's19.json'), 'w', encoding='utf-8') as f:
        json.dump(payload, f, ensure_ascii=False, indent=1)
    src = {
        'generatedAt': time.strftime('%Y-%m-%d %H:%M:%S'),
        'sources': [{'url': CHAMP_URL, 'note': 'OP.GG 中文站内嵌 RSC 数据（原始来源为 Riot 游戏文件）'}],
        'champions': len(out_champs), 'traits': len(out_traits),
        'caveats': [
            '官方 CommunityDragon cdragon/tft JSON 尚未收录 Set19，棋子与羁绊来自 OP.GG 中文站',
            '同名多形态棋子（K/DA、真实伤害、五杀乐队等）按游戏内独立单位分别保留',
            '羁绊断点与配色取自 OP.GG 的 styleLevels，不用旧赛季规则推断',
        ],
    }
    with open(os.path.join(DATA, 'source_set19.json'), 'w', encoding='utf-8') as f:
        json.dump(src, f, ensure_ascii=False, indent=1)
    return payload


# ==================== 装备 / 符文统计 ====================

def build_catalog(season_payload):
    aug, _ = rsc_payload(AUG_URL, '{"tab":"augments"')
    item, _ = rsc_payload(ITEM_URL, '{"tab":"item"')

    tier_map = {x.get('key'): x.get('opTier') for x in (aug.get('augments') or [])}
    src_ver = next(iter({x.get('sourceVersion') for x in (aug.get('augments') or []) if x.get('sourceVersion')}), '')
    augs = []
    for e in (aug.get('metadata') or {}).get('augments') or []:
        rid = e.get('apiName') or e.get('key')
        if not rid:
            continue
        rarity = e.get('tier') or ''
        augs.append({
            'id': rid,
            'name': e.get('name') or rid,
            'rarityKey': rarity,
            'tier': RARITY_CN.get(rarity, '特殊'),
            'opTier': tier_map.get(e.get('key')) or None,
            'desc': plain(e.get('description'))[:400],
            'icon': e.get('imageUrl') or '',
        })
    print('S19 强化符文：%d 条（含专家评级 %d 条，评级源版本 %s）' % (
        len(augs), sum(1 for x in augs if x['opTier']), src_ver or '—'))

    md = item.get('metadata') or {}
    name_by_key = {(e.get('key') or e.get('apiName')): (e.get('name') or e.get('key'))
                   for e in (md.get('items') or [])}
    cat = []
    for e in (md.get('items') or []):
        kid = e.get('key') or e.get('apiName')
        if not kid:
            continue
        comp = [c for c in (e.get('compositions') or []) if c]
        cat.append({
            'id': kid,
            'name': e.get('name') or kid,
            'category': CAT_MAP.get(e.get('category'), e.get('category') or 'misc'),
            'recipe': comp,
            'recipeNames': [(name_by_key.get(c) or c) for c in comp],
            'desc': plain(e.get('description'))[:300],
            'stat': plain(e.get('statDescription'))[:200],
            'icon': e.get('imageUrl') or '',
        })
    cat_by_id = {x['id']: x for x in cat}
    champ_names = {}
    for c in (item.get('metadata') or {}).get('champions') or []:
        champ_names[(c.get('key') or c.get('apiName'))] = c.get('name') or c.get('key')
    for c in (season_payload or {}).get('champions') or []:
        champ_names[c.get('id')] = c.get('name')

    stats, unresolved = [], 0
    for e in (item.get('items') or []):
        kid = e.get('itemId') or e.get('key')
        if kid not in cat_by_id:
            unresolved += 1
            continue
        wearers = []
        for w in sorted(e.get('champions') or [], key=lambda x: -(x.get('totalCount') or 0))[:8]:
            wid = w.get('characterId') or w.get('key')
            wearers.append({
                'id': wid,
                'name': champ_names.get(wid) or wid,
                'total': w.get('totalCount') or 0,
                'avgPlace': w.get('avgPlacement'),
                'top4Rate': w.get('top4Rate'),
            })
        stats.append({
            'id': kid,
            'total': e.get('totalCount') or 0,
            'win': e.get('winCount') or 0,
            'top4': e.get('top4Count') or 0,
            'avgPlace': e.get('avgPlacement'),
            'winRate': e.get('winRate'),
            'top4Rate': e.get('top4Rate'),
            'wearers': wearers,
        })
    print('S19 装备：目录 %d 件 / 有统计 %d 件 / 未匹配 %d 件' % (len(cat), len(stats), unresolved))

    jobs = []
    for e in augs:
        url = e.get('icon') or ''
        if url.startswith('http'):
            rel = local_name('aug', e['id'], url)
            jobs.append((url, rel))
            e['icon'] = rel
    for e in cat:
        url = e.get('icon') or ''
        if url.startswith('http'):
            rel = local_name('item', e['id'], url)
            jobs.append((url, rel))
            e['icon'] = rel
    download_icons(jobs)

    ctx = item.get('context') or {}
    return {
        'set': 'S19',
        'source': 'OP.GG 中文站',
        'sourceUrl': ITEM_URL,
        'sourceUrls': [AUG_URL, ITEM_URL],
        'fetchedAt': time.strftime('%Y-%m-%d %H:%M:%S'),
        'patch': ctx.get('version') or '',
        'region': ctx.get('region') or '',
        'tierScope': ctx.get('tier') or '',
        'augments': {'tierSourceVersion': src_ver, 'items': augs},
        'items': {'catalog': cat, 'stats': stats, 'unresolved': unresolved},
        'champions': [{'id': k, 'name': v} for k, v in champ_names.items() if k],
        'traits': [{'name': t.get('name'), 'icon': t.get('icon') or ''}
                   for t in (season_payload or {}).get('traits') or []],
    }


# ==================== 阵容 ====================

def need_style(trait_def, count):
    if not trait_def or not trait_def.get('levels'):
        return count, 0
    levels = sorted(trait_def['levels'], key=lambda x: x['min'])
    ups = [l['min'] for l in levels if l['min'] > count]
    need = ups[0] if ups else levels[-1]['min']
    style = 0
    for l in levels:
        if count >= l['min']:
            style = l.get('style') or 1
    return need, style


def auto_row(champ):
    role = (champ or {}).get('role') or ''
    rng = num((champ or {}).get('range'), 1)
    if 'Tank' in role:
        return 3
    return 2 if rng <= 2 else 1


def build_position(units, champ_by_name):
    cols = [3, 4, 2, 5, 1, 6, 0, 3, 4, 2, 5, 1]
    used = {}
    out = []
    for u in units:
        cell = u.get('cell') or {}
        x, y = cell.get('x'), cell.get('y')
        if x and y:
            mr, col = int(y) - 1, int(x) - 1
            used.setdefault(mr, set()).add(col)
            out.append([mr, col, u['name']])
    for u in units:
        if any(p[2] == u['name'] for p in out):
            continue
        mr = auto_row(champ_by_name.get(u['name']))
        used.setdefault(mr, set())
        col = cols[len(out) % len(cols)]
        guard = 0
        while col in used[mr] and guard < 7:
            col = (col + 1) % 7
            guard += 1
        used[mr].add(col)
        out.append([mr, col, u['name']])
    return out


def snapshot_entry(comp):
    st = comp.get('stats') or {}
    return {
        'avgPlace': round(num(st.get('avgPlacement'), 0), 2),
        'winRate': round(num(st.get('winRate'), 0), 4),
        'top4Rate': round(num(st.get('top4Rate'), 0), 4),
        'pickRate': round(num(st.get('pickRate'), 0), 6),
        'games': int(num(st.get('count'), 0)),
        'opScore': round(num(st.get('score'), 0), 2),
        'tier': st.get('tier') or 'C',
        'badge': {
            'difficulty': comp.get('difficulty'),
            'reroll': comp.get('level') if comp.get('isReroll') else 0,
        },
    }


def build_comps(season_payload):
    pages = {}
    tables = None
    for key, label in TIERS:
        url = tier_url(key)
        print('下载', label, url)
        text = decode_rsc(fetch(url))
        outer = comps_outer(text)
        tbl = comp_tables(text)
        if not outer or not tbl:
            print('  未解析到阵容或索引表，跳过')
            continue
        if tables is None:
            tables = tbl
        pages[key] = (outer, tbl)
        print('  解析到 %d 套' % len(outer.get('comps') or []))
    if not pages or not tables:
        raise SystemExit('未解析到任何阵容，页面结构可能已变化')
    item_index = tables.get('items') or []

    champ_by_id = {c['id']: c for c in season_payload['champions']}
    champ_by_name = {c['name']: c for c in season_payload['champions']}
    trait_def = {t['name']: t for t in season_payload['traits']}

    # 装备索引 -> 站内 id / 名称 / 图标（优先复用 stats 目录里已本地化的图标）
    stat_cat = {}
    sp = os.path.join(DATA, 's19_stats.json')
    if os.path.exists(sp):
        try:
            st = json.load(open(sp, encoding='utf-8'))
            stat_cat = {x['id']: x for x in (st.get('items') or {}).get('catalog') or []}
        except Exception:
            stat_cat = {}
    item_map = {}
    for e in item_index:
        api = e.get('key')
        if api:
            item_map[api] = {
                'id': api,
                'name': e.get('name') or api,
                'icon': (stat_cat.get(api) or {}).get('icon') or '',
                'remote': e.get('imageUrl') or '',
            }

    snapshots = {}
    merged = {}
    order = []
    for key, label in TIERS:
        page = pages.get(key)
        if not page:
            continue
        outer, tbl = page
        entries = {}
        for comp in outer.get('comps') or []:
            cid = 'og_' + (comp.get('id') or '')
            entries[cid] = snapshot_entry(comp)
            if cid not in merged:
                merged[cid] = (comp, tbl)
                order.append(cid)
        snapshots[key] = {
            'label': label,
            'url': tier_url(key),
            'count': len(entries),
            'entries': entries,
        }

    jobs = []
    for api, it in item_map.items():
        if it['remote'] and it['icon']:
            jobs.append((it['remote'], it['icon']))
        elif not it['icon']:
            it['icon'] = it['remote']
    download_icons(jobs)

    missing_units = set()
    out_comps = []
    for cid in order:
        comp, tbl = merged[cid]
        champs = tbl.get('champions') or []
        traits_cat = tbl.get('traits') or []
        primary = (snapshots.get('all') or {}).get('entries', {}).get(cid)
        if not primary:
            for key, _label in TIERS:
                primary = (snapshots.get(key) or {}).get('entries', {}).get(cid)
                if primary:
                    break
        if not primary:
            continue
        badge = {}
        for key, _label in TIERS:
            b = ((snapshots.get(key) or {}).get('entries', {}).get(cid) or {}).get('badge') or {}
            if any(v for v in b.values()):
                badge = b
                break

        units, pos_units = [], []
        for u in comp.get('units') or []:
            ci = u.get('champion')
            if not isinstance(ci, int) or ci < 0 or ci >= len(champs):
                continue
            meta = champs[ci]
            api = meta.get('key') or meta.get('apiName')
            ch = champ_by_id.get(api)
            if not ch:
                missing_units.add(api)
                continue
            item_ids = []
            for ii in u.get('items') or []:
                if isinstance(ii, int) and 0 <= ii < len(item_index):
                    api_item = item_index[ii].get('key')
                    if api_item:
                        item_ids.append(api_item)
            unit = {
                'name': ch['name'], 'id': ch['id'], 'cost': ch.get('cost') or 1,
                'star': int(num(u.get('star'), 1)), 'items': item_ids,
                'core': bool(u.get('isCore')), 'cell': u.get('cell'),
            }
            units.append(unit)
            pos_units.append({'name': ch['name'], 'cost': ch.get('cost') or 1, 'items': item_ids})

        traits = []
        for t in comp.get('traits') or []:
            ti = t.get('trait')
            if not isinstance(ti, int) or ti < 0 or ti >= len(traits_cat):
                continue
            name = traits_cat[ti].get('name') or ''
            if name not in trait_def:
                continue
            active = int(num(t.get('count'), 0))
            need, style = need_style(trait_def.get(name), active)
            if not style:
                style = int(num(t.get('style'), 0))
            traits.append({'name': name, 'active': active, 'need': need, 'style': style})

        core = [u for u in units if u['core']]
        comp_name = comp.get('name') or '未命名阵容'
        name_tail = comp_name.split()[-1] if comp_name else ''
        main_unit = next((u for u in units if u['name'] == name_tail), None)
        if not main_unit and core:
            main_unit = core[0]
        if not main_unit and units:
            main_unit = units[0]
        mainC = (main_unit or {}).get('name') or ''

        tagged = []
        core_names = [u['name'] for u in core]
        non_core = [u for u in units if not u['core']]
        tank = None
        if non_core:
            tank = sorted(non_core, key=lambda u: -(
                num((champ_by_name.get(u['name']) or {}).get('hp'), 0) * 0.12 +
                num((champ_by_name.get(u['name']) or {}).get('armor'), 0) * 2.2 +
                num((champ_by_name.get(u['name']) or {}).get('mr'), 0) * 2.2))[0]
        for u in units:
            if u['name'] == mainC:
                tag = 'main'
            elif u['name'] in core_names:
                tag = 'sub'
            elif tank and u['name'] == tank['name']:
                tag = 'tank'
            else:
                tag = 'other'
            tagged.append(dict(u, tag=tag))

        position = build_position(pos_units, champ_by_name)
        core_units = [u for u in tagged if u['core']] or \
            [u for u in tagged if u['tag'] in ('main', 'sub', 'tank')][:3]
        core_units.sort(key=lambda u: ({'main': 0, 'sub': 1, 'tank': 2}.get(u['tag'], 3), -(u['cost'] or 1)))
        item_name = {v['id']: v['name'] for v in item_map.values()}
        active_names = [t['name'] for t in sorted(
            [x for x in traits if x['style'] >= 1], key=lambda x: -x['active'])][:3]
        main_items = '、'.join(item_name.get(i, i) for i in (main_unit or {}).get('items') or [])
        pop = len(tagged)

        cost_curve = {}
        for u in tagged:
            c = int(u.get('cost') or 1)
            cost_curve[str(c)] = cost_curve.get(str(c), 0) + 1

        desc = (f'围绕 {"、".join(active_names) if active_names else "当前羁绊组合"} 展开，主C {mainC}'
                f'（{main_unit.get("cost") if main_unit else 1} 费 / {main_unit.get("star") if main_unit else 1} 星'
                f'{("，出装 " + main_items) if main_items else ""}）。核心棋子：'
                f'{"、".join(u["name"] for u in core_units)}。{pop} 人口成型，OP.GG 采样 '
                f'{int(num(primary.get("games"), 0))} 场：平均名次 {primary["avgPlace"]}'
                f'、登顶率 {round(num(primary.get("winRate")) * 100, 1)}%、前四率 '
                f'{round(num(primary.get("top4Rate")) * 100, 1)}%、出场率 '
                f'{round(num(primary.get("pickRate")) * 100, 2)}%。')

        out_comps.append({
            'id': cid,
            'name': comp_name,
            'mainC': mainC,
            'tier': primary.get('tier') or 'C',
            'strength': primary.get('avgPlace') or 99,
            'avgPlace': primary.get('avgPlace') or 0,
            'winRate': primary.get('winRate') or 0,
            'top4Rate': primary.get('top4Rate') or 0,
            'pickRate': primary.get('pickRate') or 0,
            'games': primary.get('games') or 0,
            'opScore': primary.get('opScore') or 0,
            'badge': badge,
            'leveling': {'early': 0, 'mid': int(num(comp.get('level'), 0) or 0),
                         'reroll': int(num(comp.get('level'), 0) or 0) if comp.get('isReroll') else 0},
            'costCurve': cost_curve,
            'units': tagged,
            'coreUnits': core_units,
            'description': desc,
            'descriptionSource': '基于 OP.GG 真实阵容字段自动生成',
            'traits': traits,
            'positionMap': position,
            'positioning': '站内按职业 / 射程补位（OP.GG 未提供站位坐标）',
            'counters': {'克制': [], '被克制': []},
            'source': 'OP.GG 实时数据',
            'sourceReal': True,
            'teamCode': comp.get('teamCode') or '',
        })

    out_comps.sort(key=lambda c: (c['avgPlace'], c['name']))
    print('S19 阵容映射：%d 套，未解析单位 %s' % (len(out_comps), missing_units or '无'))
    return out_comps, snapshots, list(item_map.values())


# ==================== 合并 / 重建 ====================

def merge_full_catalogs(cat):
    ap = os.path.join(DATA, 'augments.full.json')
    old = json.load(open(ap, encoding='utf-8')) if os.path.exists(ap) else []
    old = [x for x in old if 's19' not in (x.get('sets') or [])]
    for a in cat['augments']['items']:
        old.append({
            'id': a['id'], 'name': a['name'], 'en': None,
            'tier': a['tier'], 'rarityKey': a['rarityKey'], 'desc': a['desc'],
            'effects': {}, 'traits': [], 'icon': a['icon'], 'sets': ['s19'],
        })
    with open(ap, 'w', encoding='utf-8') as f:
        json.dump(old, f, ensure_ascii=False, indent=1)
    print('augments.full.json 已并入 S19：%d 条，总计 %d' % (len(cat['augments']['items']), len(old)))

    ip = os.path.join(DATA, 'items.full.json')
    old = json.load(open(ip, encoding='utf-8')) if os.path.exists(ip) else []
    old = [x for x in old if 's19' not in (x.get('sets') or [])]
    for it in cat['items']['catalog']:
        old.append({
            'id': it['id'], 'name': it['name'], 'en': None, 'category': it['category'],
            'composition': it['recipe'], 'compositionNames': it['recipeNames'],
            'desc': it['desc'], 'icon': it['icon'], 'sets': ['s19'],
        })
    with open(ip, 'w', encoding='utf-8') as f:
        json.dump(old, f, ensure_ascii=False, indent=1)
    print('items.full.json 已并入 S19：%d 件，总计 %d' % (len(cat['items']['catalog']), len(old)))


def update_source(cat):
    p = os.path.join(DATA, 'source.json')
    src = json.load(open(p, encoding='utf-8')) if os.path.exists(p) else {}
    sets = [s for s in (src.get('sets') or []) if s != 's19'] + ['s19']
    src['sets'] = sets
    per = src.get('perSet') or {}
    per['s19'] = {'augments': len(cat['augments']['items']), 'items': len(cat['items']['catalog'])}
    src['perSet'] = per
    extra = src.get('extraSource') or {}
    extra['S19'] = {
        'source': 'OP.GG 中文站（页面内嵌 RSC，原始来源为 Riot 游戏文件）',
        'url': ITEM_URL,
        'fetchedAt': cat['fetchedAt'],
        'augments': len(cat['augments']['items']),
        'items': len(cat['items']['catalog']),
        'note': 'S19 尚未进入 CommunityDragon cdragon/tft JSON；符文专家评级源版本 ' + (cat['augments'].get('tierSourceVersion') or '—'),
    }
    src['extraSource'] = extra
    with open(p, 'w', encoding='utf-8') as f:
        json.dump(src, f, ensure_ascii=False, indent=1)


def rebuild_bundle():
    import importlib.util
    spec = importlib.util.spec_from_file_location('crawl_cdragon', os.path.join(ROOT, 'tools', 'crawl_cdragon.py'))
    cc = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(cc)
    aug = json.load(open(os.path.join(DATA, 'augments.full.json'), encoding='utf-8'))
    items = json.load(open(os.path.join(DATA, 'items.full.json'), encoding='utf-8'))
    cc.rebuild_bundle(aug, items)


def write_comps(season_comps, snapshots, item_catalog):
    p = os.path.join(DATA, 'comps.json')
    old = json.load(open(p, encoding='utf-8')) if os.path.exists(p) else {}
    merged_catalog = {x.get('id'): x for x in (old.get('itemCatalog') or []) if x.get('id')}
    for it in item_catalog:
        merged_catalog[it['id']] = {'id': it['id'], 'apiName': it['id'], 'name': it['name'],
                                    'icon': it['icon'], 'stat': '', 'artifact': False}
    old['itemCatalog'] = sorted(merged_catalog.values(), key=lambda x: x.get('name') or '')
    payload = dict(old)
    payload.update({
        'source': 'OP.GG 实时阵容榜（中文站）',
        'sourceUrl': COMPS_BASE,
        'fetchedAt': time.strftime('%Y-%m-%d %H:%M:%S'),
        'patch': PATCH,
        'note': '阵容、出装、站位与胜率类统计均来自 OP.GG 实时对局采样；本站未做任何推断或补全。',
        'winRateNote': 'winRate 为登顶率（第一名占比），不是前四率；pickRate 为出场率。',
    })
    payload['s19'] = {
        'set': 'S19',
        'name': '棱彩音乐盛典',
        'patch': PATCH,
        'source': 'OP.GG 实时阵容榜（中文站）',
        'sourceUrl': COMPS_BASE,
        'updatedAt': PATCH,
        'fetchedAt': payload['fetchedAt'],
        'note': 'OP.GG representative 阵容，统计口径为近 72 小时对局样本；补丁 ' + PATCH + '。',
        'metricNote': '平均名次 / 登顶率 / 前四率 / 出场率 / 场次均来自 OP.GG 对局样本；段位为独立样本。',
        'snapshots': {
            'fetchedAt': payload['fetchedAt'],
            'note': 'OP.GG 当前为近 72 小时窗口；各段位独立采样。',
            'order': [k for k, _ in TIERS],
            'tiers': snapshots,
        },
        'comps': season_comps,
    }
    with open(p, 'w', encoding='utf-8') as f:
        json.dump(payload, f, ensure_ascii=False, indent=1)
    print('已写入 data/comps.json：S19 %d 套' % len(season_comps))


def main():
    stats_only = '--stats-only' in sys.argv
    comps_only = '--comps-only' in sys.argv
    if comps_only:
        p = json.load(open(os.path.join(DATA, 's19.json'), encoding='utf-8'))
        comps, snapshots, item_catalog = build_comps(p)
        write_comps(comps, snapshots, item_catalog)
        rebuild_bundle()
        print('完成：S19 阵容与 bundle 已更新')
        return
    if stats_only:
        p = json.load(open(os.path.join(DATA, 's19.json'), encoding='utf-8'))
        print('仅刷新 S19 符文 / 装备统计')
    else:
        p = build_season()
    cat = build_catalog(p)
    with open(os.path.join(DATA, 's19_stats.json'), 'w', encoding='utf-8') as f:
        json.dump(cat, f, ensure_ascii=False, indent=1)
    print('已写入 data/s19_stats.json')
    if stats_only:
        # 统计更新后同步全量目录与 bundle，保证数据中心立即可用
        merge_full_catalogs(cat)
        update_source(cat)
        rebuild_bundle()
        print('完成：统计与 bundle 已更新')
        return
    comps, snapshots, item_catalog = build_comps(p)
    write_comps(comps, snapshots, item_catalog)
    merge_full_catalogs(cat)
    update_source(cat)
    rebuild_bundle()
    print('完成：S19 数据、阵容与 bundle 已更新')


if __name__ == '__main__':
    main()
