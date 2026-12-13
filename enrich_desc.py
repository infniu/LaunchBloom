# -*- coding: utf-8 -*-
"""新应用功能短描述自动补全（离线抓取 + 本地规则压缩）。

在 build_meta.py 之后运行：
  1. 找出 appmeta.json 里 hint 为空、或分类为「其他 / 新发现」的应用
  2. 按优先级抓取原始描述（全部带超时，失败静默跳过）：
       a. 本地规则（本机自产 App / 已知别名）
       b. Homebrew Cask API 的 desc 字段（最干净，本机已装 cask 优先）
       c. Mac App Store lookup API（只覆盖 MAS 上架应用）
       d. GitHub Search API 的 repo description
       e. 官网首页 <meta name="description">
  3. 压缩成几个字的中文短描述，写回 purpose_map.json + appmeta.json 的 hint
  4. 同时写 desc_candidates.json 记录来源与原文，便于人工复核

设计约束：
  - 只补空缺，绝不覆盖已有 hint / purpose_map 条目
  - 运行时面板不联网；只有「刷新应用」触发本脚本时才可能联网
  - 任何网络异常都不影响主流程，最差就是留空等下次

用法：
  python3 enrich_desc.py --dry-run     # 只看候选，不写文件
  python3 enrich_desc.py               # 实际补全并写回
"""
import os, sys, json, re, html, ipaddress, socket, urllib.request, urllib.parse

HERE = os.path.dirname(os.path.abspath(__file__))
DATA = os.environ.get('LAUNCHPAD_DATA', HERE)
APPMETA = os.path.join(DATA, 'appmeta.json')
PURPOSE = os.path.join(DATA, 'purpose_map.json')
CANDIDATES = os.path.join(DATA, 'desc_candidates.json')
BREW = '/opt/homebrew/bin/brew'
TIMEOUT = 6
UA = {'User-Agent': 'LaunchBloom/1.0 (local enrichment)'}

# ---- 本地规则：本机自产 App / 已知别名，零网络 ----
LOCAL = {
    '启动台': '应用启动台',
    '发射台': '应用启动台',
    'LaunchBloom': '应用启动台',
    'LaunchNext': '应用启动台',
}

# ---- 英文关键词 -> 中文短描述（按优先级从上到下，首个命中即用）----
KEYWORDS = [
    (r'browser|web client|浏览器', '浏览器'),
    (r'terminal|shell|命令行|终端', '终端'),
    (r'clipboard|剪贴板', '剪贴板同步'),
    (r'video player|media player|播放器|视频播放', '视频播放器'),
    (r'music player|音乐播放', '音乐播放器'),
    (r'password|vault|密码', '密码管理'),
    (r'vector graphic|矢量', '矢量图形编辑'),
    (r'image editor|photo editor|图像编辑|修图', '图像编辑'),
    (r'screen ?(recorder|capture)|screenshot|录屏|截图', '录屏截图'),
    (r'vpn|proxy|代理|网络加速', '网络代理'),
    (r'compress|archive|解压|压缩', '解压缩'),
    (r'download manager|下载工具|下载器', '下载工具'),
    (r'code editor|ide|编程|代码编辑', '代码编辑'),
    (r'note|笔记', '笔记'),
    (r'cleaner|clean up|清理', '系统清理'),
    (r'chat|messag|沟通|聊天|协作', '沟通协作'),
    (r'backup|同步|sync', '数据同步'),
    (r'ftp|sftp|ssh client', '远程连接'),
    (r'virtual machine|虚拟机', '虚拟机'),
    (r'pdf', 'PDF 工具'),
    (r'calendar|日历', '日历'),
    (r'weather|天气', '天气'),
    (r'timer|countdown|倒计时|计时', '计时工具'),
    (r'launcher|应用启动', '应用启动台'),
    (r'keyboard|键盘', '键盘工具'),
    (r'mouse|鼠标', '鼠标工具'),
    (r'audio|sound|音效|音频', '音频工具'),
    (r'ftp server|web server', '本地服务'),
]


def norm(s):
    return ''.join(ch for ch in str(s).lower() if ch.isalnum())


def _public_https(url):
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme != 'https' or not parsed.hostname:
        return False
    host = parsed.hostname.lower()
    if host in ('localhost',) or host.endswith('.local'):
        return False
    try:
        infos = socket.getaddrinfo(host, 443, proto=socket.IPPROTO_TCP)
    except Exception:
        return False
    for info in infos:
        try:
            ip = ipaddress.ip_address(info[4][0])
        except Exception:
            return False
        if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved:
            return False
    return True


def fetch(url):
    if not _public_https(url):
        raise ValueError('blocked non-public URL')
    req = urllib.request.Request(url, headers=UA)
    with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
        if not _public_https(r.geturl()):
            raise ValueError('blocked redirect')
        return r.read(1024 * 1024).decode('utf-8', 'ignore')


def fetch_json(url):
    return json.loads(fetch(url))


def cask_map():
    """本机已装 cask -> {norm(name/token): (desc, homepage)}；批量查询，避免逐个请求。"""
    out = {}
    if not os.path.exists(BREW):
        return out
    try:
        import subprocess
        tokens = subprocess.run([BREW, 'list', '--cask', '-1'],
                                capture_output=True, text=True, timeout=15).stdout.split()
    except Exception:
        return out
    for i in range(0, len(tokens), 50):
        chunk = tokens[i:i + 50]
        try:
            import subprocess
            raw = subprocess.run([BREW, 'info', '--json=v2', '--cask'] + chunk,
                                 capture_output=True, text=True, timeout=30).stdout
            data = json.loads(raw)
        except Exception:
            continue
        for item in data.get('casks', []) or []:
            desc, home = item.get('desc', ''), item.get('homepage', '')
            token = item.get('token', '')
            if token:
                out[norm(token)] = (desc, home)
            for name in item.get('name', []) or []:
                out[norm(name)] = (desc, home)
    return out


def mas_lookup(name):
    try:
        u = 'https://itunes.apple.com/lookup?country=cn&entity=macSoftware&term=' + urllib.parse.quote(name)
        res = fetch_json(u).get('results') or []
        for r in res:
            if norm(r.get('trackName', '')) == norm(name) or norm(name) in norm(r.get('trackName', '')):
                return (r.get('description', ''), r.get('trackViewUrl', ''))
    except Exception:
        pass
    return None


def github_lookup(name):
    try:
        u = 'https://api.github.com/search/repositories?q=' + urllib.parse.quote(name) + '&per_page=5'
        items = fetch_json(u).get('items') or []
        for r in items:
            if norm(r.get('name', '')) == norm(name):
                return (r.get('description', ''), r.get('html_url', ''))
    except Exception:
        pass
    return None


def homepage_meta(url):
    if not url:
        return ''
    try:
        raw = fetch(url)
        m = re.search(r'<meta[^>]+name=["\']description["\'][^>]+content=["\']([^"\']+)', raw, re.I)
        if m:
            return html.unescape(m.group(1)).strip()
        m = re.search(r'<meta[^>]+property=["\']og:description["\'][^>]+content=["\']([^"\']+)', raw, re.I)
        return html.unescape(m.group(1)).strip() if m else ''
    except Exception:
        return ''


def compress(name, raw):
    """把原始描述压缩成几个字的中文短描述。"""
    if not raw:
        return ''
    low = raw.lower()
    # 已是短中文，直接用
    zh = re.sub(r'[^\u4e00-\u9fa5]', '', raw)
    if 2 <= len(zh) <= 8 and len(raw) <= 14:
        return zh
    for pat, short in KEYWORDS:
        if re.search(pat, low):
            return short
    # 兜底：英文保留前 4 个词，中文截断到 10 字
    if re.search(r'[\u4e00-\u9fa5]', raw):
        return raw[:10]
    return ' '.join(raw.split()[:4])


def collect(app, casks, use_net):
    """返回 (source, raw, homepage)；本地规则优先。"""
    name = app.get('display') or app.get('name', '')
    if name in LOCAL:
        return ('local', LOCAL[name], '')
    key = norm(name)
    if key in casks:
        return ('cask', casks[key][0], casks[key][1])
    if not use_net:
        return ('', '', '')
    r = mas_lookup(name)
    if r and r[0]:
        return ('mas', r[0], r[1])
    r = github_lookup(name)
    if r and r[0]:
        return ('github', r[0], r[1])
    meta = homepage_meta(r[1] if r else '')
    if meta:
        return ('website', meta, r[1] if r else '')
    return ('', '', '')


def main():
    dry = '--dry-run' in sys.argv
    # 允许 --offline 只跑本地规则与已装 cask（cask 仍需网络，可再加 --local-only）
    local_only = '--local-only' in sys.argv
    use_net = not local_only

    with open(APPMETA, encoding='utf-8') as f:
        meta = json.load(f)
    purpose = {}
    if os.path.exists(PURPOSE):
        try:
            with open(PURPOSE, encoding='utf-8') as f:
                loaded = json.load(f)
            if isinstance(loaded, dict):
                purpose = loaded
        except Exception:
            purpose = {}

    # 只补真正缺描述的；cat=other 但已有 hint 的不动，避免覆盖人工/规则结果
    targets = [a for a in meta['apps'] if not a.get('hint')]
    if not targets:
        print('没有需要补全描述的应用')
        return

    casks = cask_map() if use_net else {}
    found, candidates = [], []
    for a in targets:
        source, raw, home = collect(a, casks, use_net)
        short = compress(a.get('display') or a.get('name', ''), raw)
        candidates.append({'name': a.get('display') or a.get('name', ''),
                           'source': source, 'raw': raw, 'short': short,
                           'homepage': home})
        if short:
            found.append((a, short, source, raw))

    for c in candidates:
        print('%-22s %-8s %s' % (c['name'][:22], c['source'] or '-',
                                (c['short'] or '(无)') + ('  <- ' + c['raw'][:55] if c['raw'] else '')))

    if dry:
        print('\n[dry-run] 未写入任何文件')
        return

    for a, short, source, raw in found:
        name = a.get('name', '')
        purpose.setdefault(name, short)
        a['hint'] = purpose[name]

    for path, data in ((PURPOSE, purpose), (APPMETA, meta), (CANDIDATES, candidates)):
        tmp = path + '.tmp'
        with open(tmp, 'w', encoding='utf-8') as f:
            json.dump(data, f, ensure_ascii=False, indent=1)
        os.replace(tmp, path)

    print('\n已补全 %d/%d 个，跳过 %d 个（来源不可得，留空待手填）'
          % (len(found), len(targets), len(targets) - len(found)))


if __name__ == '__main__':
    main()
