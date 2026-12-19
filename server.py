# -*- coding: utf-8 -*-
"""LaunchBloom 本地服务：静态页面 + 应用列表 + 启动 + 分组/用途/使用频次读写。

绑定 127.0.0.1，仅本机可访问。启动接口做白名单校验。

数据文件（都在本目录，全部本地 JSON）：
- appmeta.json   扫描生成的应用元数据（名称/分类/用途/初始常用度 lv）
- groups.json    分组与顺序（前端拖放写入）
- usage.json     真实启动记录：次数 + 加权分数，决定标记颜色（自动生成）
- overrides.json 用户手写的用途说明，重新扫描不会被覆盖（自动生成）

标记颜色算法：
- 初始分数来自 appmeta 的 lv（1 每天用 … 6 一次性），保证第一次打开时颜色不变。
- 每次从启动台启动应用，分数 +1；分数按 21 天半衰期随时间衰减。
- 也就是说：经常开的颜色会变热，长期不开的颜色会慢慢变冷。
"""
import copy
import hmac
import json
import os
import plistlib
import secrets
import subprocess
import sys
import threading
import time
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from urllib.parse import urlparse, unquote, quote

HERE = os.path.dirname(os.path.abspath(__file__))
# 用户数据目录：发布版由 App 传入 ~/Library/Application Support/LaunchBloom，
# 开发时未指定则用脚本目录（保持本机兼容）。
DATA = os.environ.get('LAUNCHPAD_DATA', HERE)
os.makedirs(DATA, exist_ok=True)
PORT = int(os.environ.get('LAUNCHPAD_PORT', '8778'))
APPMETA = os.path.join(DATA, 'appmeta.json')
GROUPS = os.path.join(DATA, 'groups.json')
USAGE = os.path.join(DATA, 'usage.json')
OVERRIDES = os.path.join(DATA, 'overrides.json')
SETTINGS = os.path.join(DATA, 'settings.json')

def _load_config():
    try:
        with open(os.path.join(HERE, 'config.json'), encoding='utf-8') as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}

CONFIG = _load_config()
def _version():
    if CONFIG.get('version'):
        return str(CONFIG['version'])
    try:
        with open(os.path.join(HERE, 'VERSION'), encoding='utf-8') as f:
            return f.read().strip() or '1.0.0'
    except Exception:
        return '1.0.0'

VERSION = _version()
# 发布者通过构建环境变量 LAUNCHBLOOM_REPO 写入 config.json；未配置时更新检查禁用。
REPO = os.environ.get('LAUNCHBLOOM_REPO') or os.environ.get('LAUNCHPAD_REPO') or str(CONFIG.get('repo') or '')
DONATE_URL = os.environ.get('LAUNCHBLOOM_DONATE') or os.environ.get('LAUNCHPAD_DONATE') or str(CONFIG.get('donate') or 'https://ifdian.net/a/infni')
# 每次服务启动生成随机令牌；Swift 壳也可通过环境变量传入。令牌只注入本地页面。
TOKEN = os.environ.get('LAUNCHBLOOM_TOKEN') or secrets.token_urlsafe(32)

DEFAULT_SETTINGS = {
    'version': 1,
    'theme': 'auto',          # auto / light / dark
    'accent': '#0071e3',     # 主题色（强调色）
    'fontColor': '',         # 空=跟随主题，或 #RRGGBB 自定义
    'fontSize': 14,
    'hotkeyModifiers': ['shift'],   # shift / control / option / command / function
    'hotkeyCorner': 'top-left',     # top-left / top-right / bottom-left / bottom-right
    'hotkeyEnabled': True,
    'globalHotkeyEnabled': True,    # 系统级全局快捷键开关
    'globalKey': 'l',               # 主键（字母/数字/F 键等）
    'globalModifiers': ['command', 'option'],  # 组合修饰键（可多选）
    'autoRescan': True,
    'marquee': True,
    'frequencyColor': True,
    'secretGroup': True,
    'searchPlaceholder': '搜应用名 / 用途 / 标签…',
    'btnIconsOnly': False,
    'enrichDescriptions': True,   # 完整刷新时是否联网补描述
    'splashEnabled': True,        # 启动时是否播放火箭升空动画
    'showSystemApps': False,      # 是否显示 /System/Applications 系统自带应用
    'showVersion': False,         # 是否在应用卡片上显示版本号
}

HALF_LIFE_DAYS = 21.0
# 初始 lv -> 起始分数（取在各档位中间，第一次打开时颜色与原来一致）
SEED_SCORE = {1: 18.0, 2: 10.0, 3: 5.0, 4: 2.0, 5: 0.7, 6: 0.15}
# 分数 -> 档位（从高到低判断）
LEVEL_THRESHOLDS = [(14.0, 1), (7.0, 2), (3.0, 3), (1.2, 4), (0.35, 5)]

_apps_cache = None
_apps_lock = threading.Lock()
_state_lock = threading.RLock()
_ready = threading.Event()
_startup_error = ''


# ---------- 通用 JSON 读写 ----------

def _read_json(path, default):
    if not os.path.exists(path):
        return copy.deepcopy(default)
    try:
        with open(path, encoding='utf-8') as f:
            return json.load(f)
    except Exception:
        # 文件损坏时先备份再用默认值，避免直接丢数据
        try:
            os.replace(path, path + '.corrupt-%d' % int(time.time()))
        except Exception:
            pass
        return copy.deepcopy(default)


def _write_json(path, data):
    tmp = '%s.tmp-%d-%d' % (path, os.getpid(), threading.get_ident())
    with open(tmp, 'w', encoding='utf-8') as f:
        json.dump(data, f, ensure_ascii=False, indent=1)
    os.replace(tmp, path)


# ---------- 应用元数据 ----------

def load_apps():
    global _apps_cache
    with _apps_lock:
        if _apps_cache is None:
            with open(APPMETA, encoding='utf-8') as f:
                _apps_cache = json.load(f)
        return _apps_cache


def reload_apps(enrich=True):
    """重扫应用。

    enrich=True  : 完整刷新，扫描后联网补全新应用的功能短描述（手动按钮触发）。
    enrich=False : 轻量刷新，只更新应用清单，纯本地零联网（FSEvents 自动触发）。
    """
    global _apps_cache
    with _apps_lock:
        result = subprocess.run([sys.executable, os.path.join(HERE, 'build_meta.py')],
                                cwd=HERE, capture_output=True, text=True, timeout=300)
        if result.returncode != 0:
            raise RuntimeError((result.stderr or result.stdout or '应用扫描失败').strip()[-500:])
        if enrich:
            # 新装应用自动补功能短描述；网络异常由脚本内部吞掉，不影响刷新
            try:
                subprocess.run([sys.executable, os.path.join(HERE, 'enrich_desc.py')],
                               cwd=HERE, capture_output=True, timeout=120)
            except Exception:
                pass
        with open(APPMETA, encoding='utf-8') as f:
            _apps_cache = json.load(f)
    return _apps_cache


def app_by_path(path):
    for a in load_apps()['apps']:
        if a['path'] == path:
            return a
    return None


# ---------- 使用频次 ----------

def _decay(score, since_ts, now):
    if not since_ts or score <= 0:
        return max(score, 0.0)
    days = max((now - since_ts) / 86400.0, 0.0)
    return score * (0.5 ** (days / HALF_LIFE_DAYS))


def level_of(score):
    for threshold, lv in LEVEL_THRESHOLDS:
        if score >= threshold:
            return lv
    return 6


def load_usage():
    """读取 usage.json；不存在则创建（createdAt 是初始分数开始衰减的起点）。"""
    with _state_lock:
        data = _read_json(USAGE, None)
        if not isinstance(data, dict) or 'apps' not in data:
            data = {'version': 1, 'createdAt': time.time(), 'apps': {}}
            _write_json(USAGE, data)
        return data


def effective_usage(app, usage, now=None):
    """算出某个应用当前的加权分数/档位。没有启动记录时用初始 lv 的分数衰减。"""
    now = now or time.time()
    entry = usage['apps'].get(app['path'])
    seed_lv = app.get('lv', 5)
    if entry:
        score = _decay(float(entry.get('score', 0)), entry.get('updated'), now)
        count = int(entry.get('count', 0))
        last = entry.get('last')
    else:
        score = _decay(SEED_SCORE.get(seed_lv, 0.7), usage.get('createdAt'), now)
        count = 0
        last = None
    return {
        'count': count,
        'last': last,
        'score': round(score, 3),
        'level': level_of(score),
        'seedLevel': seed_lv,
    }


def record_launch(path):
    app = app_by_path(path)
    if app is None:
        return None
    now = time.time()
    with _state_lock:
        usage = load_usage()
        cur = effective_usage(app, usage, now)
        entry = usage['apps'].get(path, {})
        entry.update({
            'count': cur['count'] + 1,
            'last': now,
            'updated': now,
            'score': round(cur['score'] + 1.0, 4),
        })
        usage['apps'][path] = entry
        _write_json(USAGE, usage)
        return effective_usage(app, usage, now)


def mark_usage(path, level):
    """手动把某个应用标到某一档（右键菜单用），之后仍按真实启动继续变化。"""
    app = app_by_path(path)
    if app is None or level not in SEED_SCORE:
        return None
    now = time.time()
    with _state_lock:
        usage = load_usage()
        entry = usage['apps'].get(path, {})
        entry.update({'score': SEED_SCORE[level], 'updated': now, 'manual': True})
        entry.setdefault('count', 0)
        entry.setdefault('last', None)
        usage['apps'][path] = entry
        _write_json(USAGE, usage)
        return effective_usage(app, usage, now)


def reset_usage(path):
    app = app_by_path(path)
    if app is None:
        return None
    now = time.time()
    with _state_lock:
        usage = load_usage()
        usage['apps'][path] = {'count': 0, 'last': None, 'updated': now, 'score': 0.0}
        _write_json(USAGE, usage)
        return effective_usage(app, usage, now)


# ---------- 用途说明（用户手写覆盖） ----------

def load_overrides():
    with _state_lock:
        data = _read_json(OVERRIDES, {})
        return data if isinstance(data, dict) else {}


def save_purpose(path, purpose):
    if app_by_path(path) is None:
        return False
    purpose = (purpose or '').strip()[:200]
    with _state_lock:
        data = load_overrides()
        if purpose:
            data[path] = purpose
        else:
            data.pop(path, None)
        _write_json(OVERRIDES, data)
    return True


def merged_apps():
    """appmeta + 手写用途 + 动态频次，合并后给前端。lv 替换为动态档位。"""
    meta = copy.deepcopy(load_apps())
    usage = load_usage()
    overrides = load_overrides()
    now = time.time()
    for a in meta['apps']:
        purpose = overrides.get(a['path'], '')
        a['purpose'] = purpose
        a['descOriginal'] = a.get('desc', '')
        if purpose:
            a['desc'] = purpose
        elif not a.get('desc'):
            a['desc'] = ' · '.join(a.get('tags') or []) or a.get('catName', '')
        u = effective_usage(a, usage, now)
        a['usage'] = u
        a['seedLv'] = a.get('lv', 5)
        a['seedWhy'] = a.get('why', '')
        a['lv'] = u['level']
    return meta


# ---------- 分组 ----------

def load_groups():
    with _state_lock:
        data = _read_json(GROUPS, {'groups': [], 'hidden': []})
    if not isinstance(data, dict):
        return {'groups': [], 'hidden': []}
    data.setdefault('groups', [])
    data.setdefault('hidden', [])
    return data


def validate_groups(data):
    if not isinstance(data, dict) or not isinstance(data.get('groups'), list):
        raise ValueError('groups must be a list')
    if len(data['groups']) > 200:
        raise ValueError('too many groups')
    groups, seen_ids = [], set()
    for group in data['groups']:
        if not isinstance(group, dict):
            raise ValueError('invalid group')
        gid = str(group.get('id') or '')[:80]
        name = str(group.get('name') or '')[:80]
        icon = str(group.get('icon') or '📁')[:16]
        apps = group.get('apps')
        if not gid or gid in seen_ids or not isinstance(apps, list) or len(apps) > 2000:
            raise ValueError('invalid group')
        if not all(isinstance(path, str) and len(path) <= 1024 for path in apps):
            raise ValueError('invalid app path')
        seen_ids.add(gid)
        groups.append({'id': gid, 'name': name, 'icon': icon, 'apps': list(dict.fromkeys(apps))})
    hidden = data.get('hidden') or []
    if not isinstance(hidden, list) or len(hidden) > 2000 or not all(isinstance(x, str) for x in hidden):
        raise ValueError('invalid hidden list')
    return {'groups': groups, 'hidden': list(dict.fromkeys(hidden))}


def save_groups(data):
    clean = validate_groups(data)
    with _state_lock:
        _write_json(GROUPS, clean)
    return clean


def auto_group_new_apps():
    """重扫后把尚未分组的系统自带应用按分类塞进对应的分类分组。

    只处理 system=true 且既不在任何分组、也不在隐藏列表里的应用；
    用户手动分过组的应用一律不碰。返回本次加入的应用名。"""
    groups = load_groups()
    by_cat = {g['id'][len('g_cat_'):]: g for g in groups['groups']
              if g['id'].startswith('g_cat_')}
    taken = {p for g in groups['groups'] for p in g['apps']}
    taken.update(groups['hidden'])
    added = []
    for a in load_apps()['apps']:
        if not a.get('system') or a['path'] in taken:
            continue
        target = by_cat.get(a.get('cat') or 'other')
        if not target:
            continue
        target['apps'].append(a['path'])
        taken.add(a['path'])
        added.append(a.get('name') or a.get('display') or '')
    if added:
        save_groups(groups)
    return added


# ---------- 设置 ----------

def load_settings():
    with _state_lock:
        data = _read_json(SETTINGS, None)
        if not isinstance(data, dict):
            data = dict(DEFAULT_SETTINGS)
            _write_json(SETTINGS, data)
            return data
        merged = dict(DEFAULT_SETTINGS)
        merged.update(data)   # 新版本新增的键用默认值补齐
        return merged


def _valid_settings(data):
    if not isinstance(data, dict):
        return {}
    out = {}
    enums = {
        'theme': {'auto', 'light', 'dark'},
        'hotkeyCorner': {'top-left', 'top-right', 'bottom-left', 'bottom-right'},
    }
    # 布尔开关从默认值自动推导，避免新增设置项（如 showSystemApps /
    # showVersion / splashEnabled）漏加白名单而被保存接口悄悄丢弃。
    bools = {key for key, value in DEFAULT_SETTINGS.items() if isinstance(value, bool)}
    for key, value in data.items():
        if key not in DEFAULT_SETTINGS:
            continue
        if key in enums:
            if value in enums[key]:
                out[key] = value
        elif key in bools:
            if isinstance(value, bool):
                out[key] = value
        elif key == 'fontSize':
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                out[key] = max(11, min(20, int(value)))
        elif key in ('accent', 'fontColor'):
            if isinstance(value, str) and (value == '' or
                    (len(value) == 7 and value[0] == '#' and
                     all(c in '0123456789abcdefABCDEF' for c in value[1:]))):
                out[key] = value
        elif key in ('hotkeyModifiers', 'globalModifiers'):
            allowed = {'shift', 'control', 'option', 'command', 'function'}
            if isinstance(value, list):
                out[key] = [v for v in value if v in allowed][:4]
        elif key == 'globalKey':
            if isinstance(value, str) and 1 <= len(value) <= 8:
                out[key] = value.lower()
        elif key == 'searchPlaceholder':
            if isinstance(value, str):
                out[key] = value[:80]
    return out


def save_settings(data):
    with _state_lock:
        cur = load_settings()
        cur.update(_valid_settings(data))
        _write_json(SETTINGS, cur)
        return cur


# ---------- 首次启动：自动生成分组 ----------

# ---- 首启联网补全描述：只自动跑一次（标记文件），之后不再联网 ----
FIRST_ENRICH_MARKER = os.path.join(DATA, 'first_enrich_done')
FIRST_ENRICH_DECLINED = os.path.join(DATA, 'first_enrich_declined')
_firstenrich = {'status': 'idle', 'needed': False, 'added': 0, 'error': ''}
_fe_lock = threading.Lock()


def _apps_without_desc():
    # 直接读 appmeta 文件，避免 _apps_cache 未刷新时计数不准
    try:
        with open(APPMETA, encoding='utf-8') as f:
            apps = json.load(f).get('apps', [])
        return sum(1 for a in apps if not a.get('desc'))
    except Exception:
        return 0


def first_enrich_status():
    with _fe_lock:
        st = dict(_firstenrich)
        st['needed'] = (not os.path.exists(FIRST_ENRICH_MARKER)
                        and not os.path.exists(FIRST_ENRICH_DECLINED)
                        and load_settings().get('enrichDescriptions', True)
                        and _apps_without_desc() > 0)
        return st


def start_first_enrich():
    with _fe_lock:
        if _firstenrich['status'] == 'running':
            return dict(_firstenrich)
        if os.path.exists(FIRST_ENRICH_MARKER) or os.path.exists(FIRST_ENRICH_DECLINED):
            _firstenrich.update(status='done', needed=False)
            return dict(_firstenrich)
        _firstenrich.update(status='running', needed=True, added=0, error='')

    def work():
        added = 0
        err = ''
        try:
            before = _apps_without_desc()
            reload_apps(enrich=True)
            after = _apps_without_desc()
            added = max(0, before - after)
        except Exception as e:
            err = str(e)[-200:]
        with _fe_lock:
            _firstenrich.update(status='done', needed=False, added=added, error=err)
        # 仅在确认成功（无异常且确实补到描述）时写标记；
        # 失败或离线不写，下次启动还可以再次询问/重试
        if not err and (added > 0 or _apps_without_desc() == 0):
            try:
                open(FIRST_ENRICH_MARKER, 'w').close()
            except Exception:
                pass

    threading.Thread(target=work, daemon=True).start()
    return dict(_firstenrich)


def ensure_first_run():
    """首次启动时扫描应用并按分类生成默认分组；已有数据不覆盖。"""
    if not os.path.exists(APPMETA):
        reload_apps(enrich=False)
    groups = _read_json(GROUPS, None)
    if isinstance(groups, dict) and groups.get('groups'):
        return
    meta = load_apps()
    buckets = {}
    for a in meta['apps']:
        buckets.setdefault(a.get('cat', 'other'), []).append(a['path'])
    order = [c['key'] for c in meta.get('cats', [])]
    built = []
    for key in order:
        paths = buckets.get(key, [])
        if not paths:
            continue
        cat = next((c for c in meta['cats'] if c['key'] == key), None)
        if not cat:
            continue
        built.append({'id': 'g_cat_' + key, 'name': cat['icon'] + ' ' + cat['name'],
                      'icon': cat['icon'], 'apps': paths})
    if buckets.get('other'):
        pass  # other 已在 order 里（cats.json 含 other? 若无则补）
    if not any(g['id'] == 'g_cat_other' for g in built) and buckets.get('other'):
        built.append({'id': 'g_cat_other', 'name': '📦 其他 / 新发现',
                      'icon': '📦', 'apps': buckets['other']})
    _write_json(GROUPS, {'groups': built, 'hidden': []})


# ---------- 检查更新（GitHub Releases） ----------

def _version_tuple(value):
    parts = []
    for part in str(value or '').strip().lstrip('vV').split('.'):
        digits = ''.join(c for c in part if c.isdigit())
        parts.append(int(digits) if digits else 0)
    return tuple((parts + [0, 0, 0])[:3])


def check_update():
    import urllib.request
    parsed = urlparse(REPO)
    path = [part for part in parsed.path.split('/') if part]
    if parsed.scheme != 'https' or parsed.netloc != 'github.com' or len(path) != 2:
        return {'ok': False, 'configured': False, 'error': '尚未配置 GitHub 仓库',
                'current': VERSION, 'latest': '', 'url': REPO, 'updateAvailable': False}
    api = 'https://api.github.com/repos/%s/%s/releases/latest' % (path[0], path[1])
    try:
        req = urllib.request.Request(api, headers={'User-Agent': 'LaunchBloom/' + VERSION,
                                                    'Accept': 'application/vnd.github+json'})
        with urllib.request.urlopen(req, timeout=6) as r:
            info = json.loads(r.read(1024 * 1024).decode('utf-8'))
        latest = str(info.get('tag_name') or '')
        asset_url, asset_name, asset_size, sha_url = '', '', 0, ''
        for a in (info.get('assets') or []):
            name = str(a.get('name') or '')
            url = str(a.get('browser_download_url') or '')
            if (name.startswith('LaunchBloom-') and name.endswith('.zip')
                    and not name.endswith('.zip.sha256') and not asset_url):
                asset_url, asset_name = url, name
                try:
                    asset_size = int(a.get('size') or 0)
                except Exception:
                    asset_size = 0
            elif name.startswith('LaunchBloom-') and name.endswith('.zip.sha256'):
                sha_url = url
        return {'ok': True, 'configured': True, 'latest': latest,
                'url': info.get('html_url') or REPO,
                'notes': (info.get('body') or '')[:1000],
                'current': VERSION,
                'asset': asset_name, 'assetUrl': asset_url,
                'assetSize': asset_size, 'shaUrl': sha_url,
                'updateState': dict(_update),
                'updateAvailable': _version_tuple(latest) > _version_tuple(VERSION)}
    except Exception as e:
        return {'ok': False, 'configured': True, 'error': str(e), 'current': VERSION,
                'latest': '', 'url': REPO, 'updateAvailable': False}


# ---------- 一键更新（下载 + 校验 + 覆盖安装 + 自动重启） ----------

# 状态机：idle -> running -> ok / error。UI 通过 /api/update 轮询 updateState。
_update = {'status': 'idle', 'error': '', 'message': '', 'progress': 0.0}
_up_lock = threading.Lock()

UPDATE_DIR = os.path.join(DATA, 'update')


def _resolve_app_path():
    """server.py 位于 <App>.app/Contents/Resources/ 下，向上三层得到 .app 路径。"""
    bundle = os.path.realpath(__file__)
    for _ in range(3):
        bundle = os.path.dirname(bundle)
    if bundle.endswith('.app') and os.path.isdir(bundle):
        return bundle
    return None


def _download(url, dest, expect_bytes=0):
    import urllib.request
    req = urllib.request.Request(url, headers={'User-Agent': 'LaunchBloom/' + VERSION})
    got = 0
    with urllib.request.urlopen(req, timeout=30) as r, open(dest, 'wb') as f:
        while True:
            chunk = r.read(256 * 1024)
            if not chunk:
                break
            f.write(chunk)
            got += len(chunk)
            if expect_bytes:
                with _up_lock:
                    _update['progress'] = min(1.0, got / float(expect_bytes))
    return got


def _spawn_update_script(cur_app, new_app, stage_dir, pkg_path):
    """写一个独立脚本：等应用退出后替换 .app 并重新启动。

    退出旧实例采用 SIGTERM 重试 + SIGKILL 兜底，确认进程消失后才替换，
    避免出现「磁盘已换新、内存还是旧版」的卡死状态。日志保留在 update/
    目录里便于排查。
    """
    import subprocess
    script = os.path.join(UPDATE_DIR, 'apply_update.sh')
    log = os.path.join(UPDATE_DIR, 'apply.log')
    body = '''#!/bin/bash
CUR="$1"; NEW="$2"; LOG="$3"; STAGE="$4"; PKG="$5"
{
  echo "===== $(date) 开始更新 ====="
  sleep 2
  # 礼貌退出：SIGTERM 最多重试 6 次
  for i in 1 2 3 4 5 6; do
    if pgrep -f "$CUR/Contents/MacOS/" >/dev/null 2>&1; then
      pkill -f "$CUR/Contents/MacOS/" 2>/dev/null
      sleep 0.5
    else
      break
    fi
  done
  # 仍存活则强杀
  for i in 1 2 3 4 5 6; do
    if pgrep -f "$CUR/Contents/MacOS/" >/dev/null 2>&1; then
      echo "SIGTERM 未生效，升级为 SIGKILL"
      pkill -9 -f "$CUR/Contents/MacOS/" 2>/dev/null
      sleep 0.5
    else
      break
    fi
  done
  # 仍然无法退出：放弃替换，避免半更新状态
  if pgrep -f "$CUR/Contents/MacOS/" >/dev/null 2>&1; then
    echo "ERROR: 旧实例无法退出，放弃替换"
    exit 1
  fi
  echo "旧实例已退出，开始替换"
  sleep 0.5
  rm -rf "$CUR"
  /usr/bin/ditto "$NEW" "$CUR"
  /usr/bin/open -n "$CUR"
  rm -rf "$STAGE" "$PKG"
  echo "===== $(date) 更新完成 ====="
} >> "$LOG" 2>&1
'''
    with open(script, 'w', encoding='utf-8') as f:
        f.write(body)
    os.chmod(script, 0o755)
    subprocess.Popen(['/bin/bash', script, cur_app, new_app, log, stage_dir, pkg_path],
                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                     stderr=subprocess.DEVNULL, start_new_session=True)


def _do_update_work():
    import hashlib
    import shutil
    with _up_lock:
        _update.update(message='正在检查新版本…', progress=0.0)
    chk = check_update()
    if not chk.get('ok'):
        raise RuntimeError(chk.get('error') or '检查更新失败')
    if not chk.get('updateAvailable'):
        raise RuntimeError('当前已是最新版本 %s' % VERSION)
    asset_url = chk.get('assetUrl') or ''
    if not asset_url:
        raise RuntimeError('Release 中没有可下载的安装包')
    cur_app = _resolve_app_path()
    if not cur_app:
        raise RuntimeError('无法定位当前应用安装位置（开发模式下请手动安装）')

    os.makedirs(UPDATE_DIR, exist_ok=True)
    with _up_lock:
        _update.update(message='正在下载 %s…' % (chk.get('asset') or '安装包'), progress=0.0)
    pkg = os.path.join(UPDATE_DIR, 'pkg.zip')
    got = _download(asset_url, pkg, chk.get('assetSize') or 0)
    if got <= 0:
        raise RuntimeError('下载失败（0 字节）')

    sha_url = chk.get('shaUrl') or ''
    if sha_url:
        try:
            sha_file = os.path.join(UPDATE_DIR, 'pkg.zip.sha256')
            _download(sha_url, sha_file)
            with open(sha_file, encoding='utf-8') as f:
                expect = f.read().strip().split()[0].lower()
            h = hashlib.sha256()
            with open(pkg, 'rb') as f:
                for chunk in iter(lambda: f.read(1024 * 1024), b''):
                    h.update(chunk)
            if expect and h.hexdigest() != expect:
                raise RuntimeError('SHA-256 校验不通过，已中止更新')
        except RuntimeError:
            raise
        except Exception:
            pass  # 校验文件下载失败不阻塞，zip 本身来自 GitHub Releases

    with _up_lock:
        _update.update(message='正在解压…', progress=1.0)
    stage = os.path.join(UPDATE_DIR, 'stage')
    shutil.rmtree(stage, ignore_errors=True)
    os.makedirs(stage)
    subprocess.run(['/usr/bin/ditto', '-x', '-k', pkg, stage], check=True)
    new_app = None
    for name in os.listdir(stage):
        if name.endswith('.app') and os.path.isdir(os.path.join(stage, name)):
            new_app = os.path.join(stage, name)
            break
    if not new_app:
        raise RuntimeError('安装包内未找到 .app，已中止')

    with _up_lock:
        _update.update(message='正在准备替换…应用将自动重启', progress=1.0)
    _spawn_update_script(cur_app, new_app, stage, pkg)
    with _up_lock:
        _update.update(status='ok', message='下载完成，应用即将自动重启并完成更新…')


def perform_update():
    with _up_lock:
        if _update['status'] == 'running':
            return dict(_update)
        _update.update(status='running', error='', message='准备下载…', progress=0.0)

    def work():
        try:
            _do_update_work()
        except Exception as e:
            with _up_lock:
                _update.update(status='error', error=str(e)[-300:], message='')

    threading.Thread(target=work, daemon=True).start()
    return dict(_update)


# ---------- HTTP ----------

class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        # 只记错误，避免刷屏
        if args and str(args[1]).startswith(('4', '5')):
            sys.stderr.write('%s - %s\n' % (self.address_string(), fmt % args))

    def _security_headers(self, frame_ancestors='none'):
        self.send_header('Cache-Control', 'no-store')
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.send_header('Referrer-Policy', 'no-referrer')
        self.send_header('Content-Security-Policy',
                         "default-src 'self'; script-src 'self' 'unsafe-inline'; "
                         "style-src 'self' 'unsafe-inline'; img-src 'self' data:; "
                         "connect-src 'self'; object-src 'none'; base-uri 'none'; "
                         "frame-ancestors %s" % frame_ancestors)

    def send_json(self, obj, code=200):
        body = json.dumps(obj, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header('Content-Type', 'application/json; charset=utf-8')
        self.send_header('Content-Length', str(len(body)))
        self._security_headers()
        self.end_headers()
        self.wfile.write(body)

    def _request_allowed(self, require_token=True):
        host = (self.headers.get('Host') or '').lower()
        if host not in ('127.0.0.1:%d' % PORT, 'localhost:%d' % PORT):
            return False
        origin = self.headers.get('Origin')
        if origin and origin not in ('http://127.0.0.1:%d' % PORT, 'http://localhost:%d' % PORT):
            return False
        if require_token:
            supplied = self.headers.get('X-LaunchBloom-Token') or ''
            if not supplied:
                for part in (self.headers.get('Cookie') or '').split(';'):
                    if '=' in part:
                        name, value = part.strip().split('=', 1)
                        if name == 'launchbloom_token':
                            supplied = value
            if not hmac.compare_digest(supplied, TOKEN):
                return False
        return True

    def _forbidden(self):
        self.send_json({'ok': False, 'error': 'forbidden'}, 403)

    def send_file(self, path, ctype, allow_frame=False):
        try:
            with open(path, 'rb') as f:
                body = f.read()
        except FileNotFoundError:
            self.send_error(404)
            return
        self.send_response(200)
        self.send_header('Content-Type', ctype)
        self.send_header('Content-Length', str(len(body)))
        self._security_headers(frame_ancestors="'self'" if allow_frame else 'none')
        self.end_headers()
        self.wfile.write(body)

    def send_index(self):
        try:
            with open(os.path.join(HERE, 'index.html'), encoding='utf-8') as f:
                body = f.read().replace('__LAUNCHBLOOM_TOKEN__', TOKEN).encode()
        except FileNotFoundError:
            self.send_error(404)
            return
        self.send_response(200)
        self.send_header('Content-Type', 'text/html; charset=utf-8')
        self.send_header('Content-Length', str(len(body)))
        self.send_header('Set-Cookie',
                         'launchbloom_token=%s; Path=/; HttpOnly; SameSite=Strict' % TOKEN)
        self._security_headers()
        self.end_headers()
        self.wfile.write(body)

    def body_json(self):
        if not (self.headers.get('Content-Type') or '').lower().startswith('application/json'):
            raise ValueError('content type must be application/json')
        n = int(self.headers.get('Content-Length', 0))
        if n < 0 or n > 2 * 1024 * 1024:
            raise ValueError('body too large')
        data = json.loads(self.rfile.read(n) or b'{}')
        if not isinstance(data, dict):
            raise ValueError('body must be an object')
        return data

    def do_GET(self):
        p = unquote(urlparse(self.path).path)
        if p in ('/', '/index.html'):
            if not self._request_allowed(require_token=False):
                self._forbidden(); return
            self.send_index()
            return
        if p == '/applogo.png':
            if not self._request_allowed(require_token=False):
                self._forbidden(); return
            self.send_file(os.path.join(HERE, 'applogo.png'), 'image/png')
            return
        if p == '/splash.html':
            if not self._request_allowed(require_token=False):
                self._forbidden(); return
            self.send_file(os.path.join(HERE, 'splash.html'), 'text/html; charset=utf-8',
                           allow_frame=True)
            return
        if not self._request_allowed(require_token=True):
            self._forbidden(); return
        if p == '/api/ping':
            self.send_json({'ok': True, 'app': 'LaunchBloom', 'version': VERSION,
                            'ready': _ready.is_set(), 'scanning': not _ready.is_set(),
                            'error': _startup_error})
        elif p in ('/api/apps', '/api/groups', '/api/usage') and not _ready.is_set():
            self.send_json({'ok': False, 'error': _startup_error or '正在扫描应用…',
                            'ready': False, 'scanning': True}, 503)
        elif p == '/api/apps':
            self.send_json(merged_apps())
        elif p == '/api/groups':
            self.send_json(load_groups())
        elif p == '/api/usage':
            self.send_json(load_usage())
        elif p == '/api/settings':
            self.send_json(load_settings())
        elif p == '/api/about':
            self.send_json({'version': VERSION, 'repo': REPO, 'donate': DONATE_URL})
        elif p == '/api/firstenrich':
            self.send_json({'ok': True, **first_enrich_status()})
        elif p == '/api/update':
            self.send_json(check_update())
        elif p.startswith('/icons/'):
            name = os.path.basename(p)
            stem = name[:-4] if name.endswith('.png') else ''
            if stem and all(c in '0123456789abcdefABCDEF' for c in stem):
                self.send_file(os.path.join(DATA, 'icons', name), 'image/png')
            else:
                self.send_error(403)
        else:
            self.send_error(404)

    def do_POST(self):
        p = unquote(urlparse(self.path).path)
        if not self._request_allowed(require_token=True):
            self._forbidden(); return
        if not _ready.is_set():
            self.send_json({'ok': False, 'error': _startup_error or '正在扫描应用…'}, 503); return
        try:
            data = self.body_json()
        except Exception:
            self.send_json({'ok': False, 'error': 'bad request'}, 400)
            return

        if p == '/api/doupdate':
            self.send_json({'ok': True, 'state': perform_update()})
        elif p == '/api/firstenrich':
            if data.get('decline'):
                try:
                    open(FIRST_ENRICH_DECLINED, 'w').close()
                except Exception:
                    pass
                with _fe_lock:
                    _firstenrich.update(status='done', needed=False)
            else:
                start_first_enrich()
            self.send_json({'ok': True, **first_enrich_status()})
        elif p == '/api/launch':
            target = data.get('path', '')
            # 白名单：只允许启动清单内已扫描到的应用
            if app_by_path(target) is None:
                self.send_json({'ok': False, 'error': 'not in whitelist'}, 403)
                return
            try:
                subprocess.Popen(['open', target],
                                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            except Exception as e:
                self.send_json({'ok': False, 'error': str(e)}, 500)
                return
            # 启动成功后才记一次使用，前端拿返回值立刻更新标记颜色
            self.send_json({'ok': True, 'usage': record_launch(target)})

        elif p == '/api/reveal':
            # 在 Finder 中显示 App 所在位置（同样走白名单，防目录穿越）
            target = data.get('path', '')
            if app_by_path(target) is None:
                self.send_json({'ok': False, 'error': 'not in whitelist'}, 403)
                return
            try:
                subprocess.Popen(['open', '-R', target],
                                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                self.send_json({'ok': True})
            except Exception as e:
                self.send_json({'ok': False, 'error': str(e)}, 500)

        elif p == '/api/adddock':
            # 把 App 固定到 Dock：defaults 追加完整 file-tile 后重启 Dock（不装第三方工具）
            target = data.get('path', '')
            a = app_by_path(target)
            if a is None:
                self.send_json({'ok': False, 'error': 'not in whitelist'}, 403)
                return
            try:
                # 已经固定过就别重复添加
                cur = subprocess.run(['defaults', 'export', 'com.apple.dock', '-'],
                                     capture_output=True, timeout=10)
                if cur.returncode == 0:
                    try:
                        dock = plistlib.loads(cur.stdout)
                        for t in dock.get('persistent-apps', []):
                            u = (((t.get('tile-data') or {}).get('file-data') or {})
                                 .get('_CFURLString') or '')
                            if unquote(u).rstrip('/') == target.rstrip('/'):
                                self.send_json({'ok': True, 'already': True})
                                return
                    except Exception:
                        pass
                label = a.get('name') or os.path.splitext(os.path.basename(target))[0]
                bid = a.get('bid', '') or ''
                tile = {
                    'tile-type': 'file-tile',
                    'GUID': int.from_bytes(os.urandom(4), 'big'),
                    'tile-data': {
                        'file-data': {
                            '_CFURLString': 'file://' + quote(target, safe='/') + '/',
                            '_CFURLStringType': 15,
                        },
                        'file-label': label,
                        'bundle-identifier': bid,
                    },
                }
                # -array-add 只接受单个 plist 值片段：完整 tile 的 <dict> 内容，
                # 不能只塞 tile-data，否则 Dock 会忽略这条畸形记录。
                xml = plistlib.dumps(tile).decode('utf-8')
                frag = xml.split('<dict>', 1)[1].rsplit('</dict>', 1)[0]
                frag = '<dict>' + frag + '</dict>'
                r1 = subprocess.run(['defaults', 'write', 'com.apple.dock',
                                     'persistent-apps', '-array-add', frag],
                                    capture_output=True, timeout=10)
                if r1.returncode != 0:
                    raise RuntimeError((r1.stderr or b'').decode('utf-8', 'ignore').strip()
                                       or '写入 Dock 失败')
                subprocess.Popen(['killall', 'Dock'],
                                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                self.send_json({'ok': True, 'already': False})
            except Exception as e:
                self.send_json({'ok': False, 'error': str(e)}, 500)

        elif p == '/api/purpose':
            if save_purpose(data.get('path', ''), data.get('purpose', '')):
                self.send_json({'ok': True})
            else:
                self.send_json({'ok': False, 'error': 'not in whitelist'}, 403)

        elif p == '/api/usage/mark':
            usage = mark_usage(data.get('path', ''), data.get('level'))
            if usage:
                self.send_json({'ok': True, 'usage': usage})
            else:
                self.send_json({'ok': False, 'error': 'bad path or level'}, 400)

        elif p == '/api/usage/reset':
            usage = reset_usage(data.get('path', ''))
            if usage:
                self.send_json({'ok': True, 'usage': usage})
            else:
                self.send_json({'ok': False, 'error': 'not in whitelist'}, 403)

        elif p == '/api/groups':
            try:
                clean = save_groups(data)
            except ValueError as e:
                self.send_json({'ok': False, 'error': str(e)}, 400); return
            self.send_json({'ok': True, 'groups': clean})

        elif p == '/api/settings':
            self.send_json({'ok': True, 'settings': save_settings(data)})

        elif p in ('/api/rescan', '/api/rescan/light'):
            try:
                # 完整刷新（手动按钮）才补描述；轻量刷新（FSEvents）纯本地
                reload_apps(enrich=(p == '/api/rescan' and load_settings().get('enrichDescriptions', True)))
                auto = auto_group_new_apps()
                self.send_json({'ok': True, 'count': merged_apps()['count'],
                                'autoGrouped': len(auto), 'autoNames': auto[:8]})
            except Exception as e:
                self.send_json({'ok': False, 'error': str(e)}, 500)
        else:
            self.send_error(404)


def _startup():
    global _startup_error
    try:
        ensure_first_run()
    except Exception as e:
        _startup_error = '首次扫描失败：%s' % e
        sys.stderr.write(_startup_error + '\n')
    finally:
        _ready.set()


if __name__ == '__main__':
    srv = ThreadingHTTPServer(('127.0.0.1', PORT), Handler)
    threading.Thread(target=_startup, daemon=True).start()
    print(f'LaunchBloom running at http://127.0.0.1:{PORT}', flush=True)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
