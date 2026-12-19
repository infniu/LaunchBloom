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

# 系统自带应用：英文目录名 -> (简体中文名, 分类 key, 用途)
# 系统 App 在中文系统里 Info.plist 仍是英文名，这里统一本地化并给出合理分类，
# 避免刷新后全部堆在「其他 / 新发现」。原名写进 tags，英文搜索仍可用。
SYSTEM_ZH = {
    'Activity Monitor': ('活动监视器', 'sys', '查看 CPU / 内存 / 进程占用'),
    'AirPort Utility': ('AirPort 实用工具', 'net', '配置 AirPort 基站'),
    'App Store': ('App Store', 'net', '下载与更新应用'),
    'Apps': ('应用列表', 'find', '查看设备上安装的应用'),
    'Audio MIDI Setup': ('音频 MIDI 设置', 'music', '配置音频设备与 MIDI'),
    'Automator': ('自动操作', 'dev', '录制与编排自动化流程'),
    'Bluetooth File Exchange': ('蓝牙文件交换', 'file', '通过蓝牙收发文件'),
    'Books': ('图书', 'note', '阅读 EPUB / PDF 图书'),
    'Boot Camp Assistant': ('Boot Camp 助理', 'sys', '在 Mac 上安装 Windows'),
    'Calculator': ('计算器', 'life', '基础与科学计算'),
    'Calendar': ('日历', 'life', '日程与提醒'),
    'Chess': ('国际象棋', 'life', '内置棋类游戏'),
    'Clock': ('时钟', 'life', '世界时钟 / 闹钟 / 计时器'),
    'ColorSync Utility': ('颜色同步实用工具', 'pic', '管理色彩描述文件'),
    'Console': ('控制台', 'dev', '查看系统与应用日志'),
    'Contacts': ('通讯录', 'chat', '联系人管理'),
    'Dictionary': ('词典', 'input', '查词与翻译'),
    'Digital Color Meter': ('数字颜色计', 'pic', '取屏幕颜色值'),
    'Disk Utility': ('磁盘工具', 'file', '磁盘分区 / 修复 / 挂载'),
    'FaceTime': ('FaceTime 通话', 'chat', '视频与语音通话'),
    'FindMy': ('查找', 'life', '定位设备与朋友'),
    'Font Book': ('字体册', 'pic', '安装与管理字体'),
    'Freeform': ('无边记', 'note', '自由画布头脑风暴'),
    'Games': ('游戏', 'life', 'Apple 游戏入口'),
    'Grapher': ('图形计算器', 'life', '绘制函数图像'),
    'Home': ('家庭', 'life', '管理智能家居设备'),
    'Image Capture': ('图像捕捉', 'shot', '导入相机与扫描仪图片'),
    'Image Playground': ('图像乐园', 'aipic', '生成 AI 图像'),
    'Journal': ('日记', 'note', '记录每日小事'),
    'Magnifier': ('放大器', 'sys', '屏幕放大辅助'),
    'Mail': ('邮件', 'chat', '收发电子邮件'),
    'Maps': ('地图', 'life', '导航与地点查询'),
    'Messages': ('信息', 'chat', 'iMessage 与短信'),
    'Migration Assistant': ('迁移助理', 'sys', '从旧 Mac 迁移数据'),
    'Mission Control': ('调度中心', 'window', '管理窗口与桌面空间'),
    'Music': ('音乐', 'music', '播放与资料库管理'),
    'News': ('新闻', 'life', '阅读新闻杂志'),
    'Notes': ('备忘录', 'note', '速记与共享笔记'),
    'Passwords': ('密码', 'sys', '管理账号密码与通行密钥'),
    'Phone': ('电话', 'chat', '拨打与接听电话'),
    'Photo Booth': ('照片亭', 'pic', '摄像头自拍与特效'),
    'Photos': ('照片', 'pic', '整理与编辑照片'),
    'Podcasts': ('播客', 'music', '收听播客节目'),
    'Preview': ('预览', 'note', '查看与批注 PDF / 图片'),
    'Print Center': ('打印中心', 'file', '查看打印队列'),
    'QuickTime Player': ('QuickTime 播放器', 'video', '播放与录制音视频'),
    'Reminders': ('提醒事项', 'life', '待办清单与提醒'),
    'Screen Sharing': ('屏幕共享', 'remote', '远程查看与控制屏幕'),
    'Screenshot': ('截屏', 'shot', '截图与录屏'),
    'Script Editor': ('脚本编辑器', 'dev', '编写 AppleScript / JavaScript'),
    'Shortcuts': ('快捷指令', 'dev', '自动化快捷操作'),
    'Siri': ('Siri', 'ai', '语音助手'),
    'Stickies': ('便笺', 'note', '桌面便签'),
    'Stocks': ('股市', 'life', '查看行情与自选股'),
    'System Information': ('系统信息', 'sys', '查看硬件与系统详情'),
    'System Settings': ('系统设置', 'sys', '修改系统偏好设置'),
    'TV': ('电视', 'video', '观看影视节目'),
    'Terminal': ('终端', 'dev', '命令行终端'),
    'TextEdit': ('文本编辑', 'note', '纯文本 / 富文本编辑'),
    'Time Machine': ('时间机器', 'file', '备份与恢复'),
    'Tips': ('提示', 'find', 'Mac 使用技巧'),
    'VoiceMemos': ('语音备忘录', 'input', '录音与转写'),
    'VoiceOver Utility': ('旁白实用工具', 'sys', '配置屏幕朗读'),
    'Weather': ('天气', 'life', '查看天气预报'),
    'iPhone Mirroring': ('iPhone 镜像', 'remote', '在 Mac 上操作 iPhone'),
}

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
    zh = (SYSTEM_ZH.get(os.path.basename(path)[:-4])
          if any(path.startswith(r + '/') for r in SYSTEM_ROOTS) else None)
    if zh:
        cd = CATMAP.get(zh[1], {})
        return zh[1], cd.get('name', '其他'), cd.get('icon', '📦'), zh[2]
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
        is_system = any(app.startswith(r + '/') for r in SYSTEM_ROOTS)
        alias = ''
        zh = SYSTEM_ZH.get(base) if is_system else None
        if zh:
            alias = disp or bname or base   # 保留英文名供搜索
            disp = zh[0]
        scanned.append(dict(path=app, diskname=base, bid=bid, icon_file=icon_file,
                            display=disp or bname or base, wrapped=wrapped,
                            info_path=info_path, category=category,
                            version=str(version)[:24], system=is_system, alias=alias))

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
    if s.get('alias'):
        tags.append(s['alias'])   # 中文名生效后仍可按英文名搜索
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
