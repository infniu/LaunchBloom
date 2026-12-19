# -*- coding: utf-8 -*-
"""扫描 /Applications（根层 + 一层子目录）生成 appmeta.json + icons/。

通用版：不依赖任何本机私有清单。分类与用途来自内置 catalog.json（200 个主流应用），
未命中的应用用关键词规则推断，仍不中则归「其他 / 新发现」。

数据目录（appmeta.json、icons/、purpose_map.json、overrides.json 写入处）：
- 环境变量 LAUNCHPAD_DATA 指定（发布版 App 会指向 ~/Library/Application Support/LaunchBloom）
- 未指定时写脚本所在目录（开发/本机用法，保持兼容）
"""
import os, sys, glob, json, plistlib, subprocess, hashlib, datetime

HERE = os.path.dirname(os.path.abspath(__file__))
DATA = os.environ.get('LAUNCHPAD_DATA', HERE)
ICON_DIR = os.path.join(DATA, 'icons')
os.makedirs(ICON_DIR, exist_ok=True)

ROOTS = ['/Applications', '/Applications/Utilities', os.path.expanduser('~/Applications')]
SYSTEM_ROOTS = ['/System/Applications', '/System/Applications/Utilities']


def path_priority(path):
    """路径优先级：/Applications 根层 > Utilities > ~/Applications > 系统目录。
    数字越小越「真实」，去重时保留优先级最高的那个。"""
    p = os.path.normpath(path)
    home = os.path.expanduser('~/Applications')
    if p.startswith('/Applications/'):
        return (0, p.count('/'), p)
    if p == '/Applications':
        return (0, 0, p)
    if p.startswith(home):
        return (1, p.count('/'), p)
    if p.startswith('/System/Applications'):
        return (2, p.count('/'), p)
    return (3, p.count('/'), p)


def is_nested(path):
    """排除嵌套在其他 .app 包内部的应用（如 xx.app/Contents/yy.app）。"""
    parent = os.path.dirname(os.path.normpath(path))
    return any(part.endswith('.app') for part in parent.split(os.sep))

def norm(s):
    return ''.join(ch for ch in str(s).lower() if ch.isalnum())

# 通用分类与用途目录
with open(os.path.join(HERE, 'catalog.json'), encoding='utf-8') as f:
    CATALOG = json.load(f)
BY_NAME = CATALOG.get('byName', {})
KEYWORDS = CATALOG.get('keywords', [])
with open(os.path.join(HERE, 'cats.json'), encoding='utf-8') as f:
    CATS = json.load(f)
CATMAP = {c['key']: c for c in CATS}

# 用户手写用途覆盖（不随重扫丢失）
_purpose_path = os.path.join(DATA, 'purpose_map.json')
_purpose = {}
if os.path.exists(_purpose_path):
    try:
        _purpose = json.load(open(_purpose_path, encoding='utf-8'))
    except Exception:
        pass
_override_path = os.path.join(DATA, 'overrides.json')
_overrides = {}
if os.path.exists(_override_path):
    try:
        _overrides = json.load(open(_override_path, encoding='utf-8'))
    except Exception:
        pass


def classify(diskname, display, path):
    """返回 (cat, catName, catIcon, hint)。"""
    for key in (norm(diskname), norm(display)):
        if not key:
            continue
        for name, meta in BY_NAME.items():
            if norm(name) == key:
                c = meta.get('cat', 'other')
                cd = CATMAP.get(c, {})
                return c, cd.get('name', '其他'), cd.get('icon', '📦'), meta.get('hint', '')
    low = (diskname + ' ' + display + ' ' + os.path.basename(path)).lower()
    for rule in KEYWORDS:
        if any(k.lower() in low for k in rule.get('any', [])):
            c = rule.get('cat', 'other')
            cd = CATMAP.get(c, {})
            return c, cd.get('name', '其他'), cd.get('icon', '📦'), rule.get('hint', '')
    return 'other', '其他 / 新发现', '📦', ''


# ---- 1. 扫描磁盘 ----
scanned, seen = [], set()

# 一次扫描：用户目录优先，系统目录次之（后续统一按 bid + 真实路径去重）
for root in ROOTS + SYSTEM_ROOTS:
    if not os.path.isdir(root):
        continue
    candidates = glob.glob(os.path.join(root, '*.app'))
    for sub in glob.glob(os.path.join(root, '*')):
        if os.path.isdir(sub) and not sub.endswith('.app'):
            candidates += glob.glob(os.path.join(sub, '*.app'))
    for app in candidates:
        if is_nested(app):          # 编号3：排除 .app 包内部的嵌套应用
            continue
        base = os.path.basename(app)[:-4]
        real = os.path.realpath(app)
        if real in seen:
            continue
        seen.add(real)
        info_path = os.path.join(app, 'Contents', 'Info.plist')
        wrapped = False
        if not os.path.exists(info_path):
            c = glob.glob(os.path.join(app, 'Wrapper', '*.app', 'Contents', 'Info.plist'))
            if c:
                info_path, wrapped = c[0], True
        bid = icon_file = disp = bname = category = version = ''
        if os.path.exists(info_path):
            try:
                with open(info_path, 'rb') as f:
                    d = plistlib.load(f)
                bid = d.get('CFBundleIdentifier', '') or ''
                icon_file = d.get('CFBundleIconFile', '') or ''
                disp = d.get('CFBundleDisplayName', '') or ''
                bname = d.get('CFBundleName', '') or ''
                category = d.get('LSApplicationCategoryType', '') or ''
                version = (d.get('CFBundleShortVersionString') or d.get('CFBundleVersion') or '')
            except Exception:
                pass
        scanned.append(dict(path=app, diskname=base, bid=bid, icon_file=icon_file,
                            display=disp or bname or base, wrapped=wrapped,
                            info_path=info_path, category=category,
                            version=str(version)[:24],
                            system=any(app.startswith(r + '/') for r in SYSTEM_ROOTS)))

# 编号4：重复 bundle 只保留一个，按路径优先级（/Applications 根层优先）；
# 同一路径的符号链接副本已由 realpath 去重。无 bundle id 的用 (路径, 名称) 兜底。
dedup = {}
for s in scanned:
    key = ('bid', s['bid']) if s['bid'] else ('path', s['diskname'].lower())
    cur = dedup.get(key)
    if cur is None or path_priority(s['path']) < path_priority(cur['path']):
        dedup[key] = s
scanned = sorted(dedup.values(), key=lambda s: (path_priority(s['path']), s['display']))

print('磁盘扫描到 %d 个 .app（去重后，含系统应用）' % len(scanned))


# ---- 2. 图标 PNG ----
def extract_icon(s):
    if not s['icon_file'] or not s['info_path']:
        return ''
    res = os.path.join(os.path.dirname(s['info_path']), 'Resources')
    icon = os.path.basename(s['icon_file'])
    if not icon.lower().endswith('.icns'):
        icon += '.icns'
    src = os.path.join(res, icon)
    if not os.path.exists(src):
        return ''
    digest = hashlib.md5(s['path'].encode()).hexdigest()[:10]
    out = os.path.join(ICON_DIR, digest + '.png')
    if (not os.path.exists(out) or
            os.path.getmtime(out) < os.path.getmtime(src)):
        try:
            subprocess.run(['sips', '-s', 'format', 'png', '-Z', '128', src, '--out', out],
                           capture_output=True, timeout=20)
        except Exception:
            return ''
    return ('icons/' + digest + '.png') if os.path.exists(out) else ''


# ---- 3. 生成 appmeta ----
apps = []
for s in scanned:
    cat, catname, caticon, hint = classify(s['diskname'], s['display'], s['path'])
    cd = CATMAP.get(cat, {})
    tags = [hint] if hint else []
    desc = hint or cd.get('desc', '')
    name = s['display']
    apps.append(dict(name=name, display=s['display'], path=s['path'], bid=s['bid'],
                     cat=cat, catName=catname, catIcon=caticon,
                     tags=tags, desc=desc, note='', lv=4, why='新扫描应用',
                     icon=extract_icon(s), hint=hint,
                     version=s.get('version', ''), system=bool(s.get('system'))))

apps.sort(key=lambda a: (-a['lv'], a['name']))
for a in apps:
    override = _overrides.get(a['path'], '')
    purpose = override or _purpose.get(a['name'], '')
    a['hint'] = purpose or a.get('hint', '')
    if purpose:
        a['desc'] = purpose  # 手写用途/备注同样作为描述展示，避免扫描后丢失
out = dict(generated=datetime.datetime.now().isoformat(timespec='seconds'),
           count=len(apps),
           cats=[dict(key=c['key'], name=c['name'], icon=c['icon'], desc=c['desc']) for c in CATS],
           apps=apps)
_appmeta_path = os.path.join(DATA, 'appmeta.json')
with open(_appmeta_path + '.tmp', 'w', encoding='utf-8') as f:
    json.dump(out, f, ensure_ascii=False, indent=1)
os.replace(_appmeta_path + '.tmp', _appmeta_path)

matched = sum(1 for a in apps if a['cat'] != 'other')
print('appmeta.json: %d 个应用，分类匹配 %d，图标 %d' %
      (len(apps), matched, sum(bool(a['icon']) for a in apps)))
print('新发现:', [a['display'] for a in apps if a['cat'] == 'other'][:20])
