#!/usr/bin/env python3
"""本机微信双开。只操作固定的应用路径，不读取聊天数据。"""
import argparse
import contextlib
import datetime
import fcntl
import json
import os
from pathlib import Path
import plistlib
import re
import shutil
import subprocess
import sys
import tempfile
import time
import uuid

MAIN = Path('/Applications/WeChat.app')
COPY = Path('/Applications/微信2.app')
ALT = Path.home() / 'Applications/微信2.app'
ORIG = 'com.tencent.xinWeChat'
DUAL = ORIG + '.dual2'
SITE = 'https://mac.weixin.qq.com/'
REQ = 'anchor apple generic and identifier "com.tencent.xinWeChat" and certificate leaf[subject.OU] = "5A4RE8SF68"'
STORE = Path.home() / 'Desktop/重要资料/客户交付资料/微信双开/应用备份'
TOKEN = r'[0-9]{8}-[0-9]{6}-[0-9a-f]{8}'
SIGN = '/usr/bin/codesign'
PLIST = '/usr/bin/plutil'


def check(ok, why):
    if not ok:
        raise ValueError(why)


def command(*args, timeout=120):
    result = subprocess.run(args, capture_output=True, timeout=timeout)
    if result.returncode:
        raise ValueError(Path(args[0]).name + ' 失败 ' +
                         result.stderr.decode(errors='replace').strip()[:450])
    return result.stdout


def official():
    try:
        data = command('/usr/bin/curl', '-qfsS', '--proto', '=https', '--max-time', '10',
                       '--max-filesize', '3145728', SITE, timeout=13).decode('utf-8')
        versions = set(re.findall(r'https://dldir[0-9a-z]*\.qq\.com/weixin/Universal/Mac/WeChatMac_(\d+\.\d+\.\d+)\.dmg', data))
        if len(versions) == 1:
            return versions.pop()
    except (OSError, ValueError, subprocess.TimeoutExpired):
        pass
    return None


def metadata(app, ident):
    check(app.is_dir() and app.resolve() == app, f'应用缺失或不是独立目录 {app}')
    path = app / 'Contents/Info.plist'
    exe = app / 'Contents/MacOS/WeChat'
    check(path.resolve() == path and exe.resolve() == exe and exe.is_file()
          and os.access(exe, os.X_OK), f'应用结构异常 {app}')
    d = plistlib.loads(path.read_bytes())
    check(d.get('CFBundleIdentifier') == ident and d.get('CFBundleExecutable') == 'WeChat'
          and d.get('CFBundlePackageType') == 'APPL', f'应用身份冲突，保留原件 {app}')
    v, n = d['CFBundleShortVersionString'], d['CFBundleVersion']
    check(re.fullmatch(r'\d+\.\d+\.\d+', v) and re.fullmatch(r'\d+', n), '版本格式变化，需复核')
    return (v, n)


def verify(app, original=False):
    version = metadata(app, ORIG if original else DUAL)
    req = REQ if original else 'identifier "' + DUAL + '"'
    command(SIGN, '--verify', '--deep', '--strict', '--all-architectures', '-R=' + req, app)
    if original:
        check(not (app/'Contents/_MASReceipt/receipt').exists(), '请使用微信 Mac 官网直装版，保留现有商店版。')
    return version


def running(app):
    target = str(app/'Contents/MacOS/WeChat')
    lines = command('/bin/ps', '-axo', 'comm=').decode(errors='replace').splitlines()
    return any(line.strip() == target for line in lines)


def current():
    check(not os.path.lexists(ALT), f'用户目录已有同名应用，请先确认来源 {ALT}')
    return verify(COPY) if os.path.lexists(COPY) else None


def number(ver):
    return tuple(map(int, ver[0].split('.'))) + (int(ver[1]),)


def inspect(online=False):
    info = {'原微信运行': running(MAIN), '微信2运行': running(COPY)}
    if online:
        info['官网版本'] = official() or '未核实'
    errors = []
    for name, fn in [('原微信', lambda: verify(MAIN, True)), ('微信2', current)]:
        try:
            info[name] = fn()
        except (OSError, ValueError, KeyError, plistlib.InvalidFileException) as e:
            errors.append(f'{name} {e}')
    if errors:
        info['请先处理'] = errors
    else:
        a, b = info['原微信'], info['微信2']
        info['状态'] = ('尚未创建' if not b else '版本与构建号一致' if a == b else
                      '副本较旧' if number(a) > number(b) else '副本较新，禁止自动降级')
    return info


def build(work, version):
    check(version[0].startswith('4.'), '微信主版本变化，请先重新评估兼容性')
    new = work / '微信2.app'
    check(not os.path.lexists(new), '临时目录冲突')
    command('/usr/bin/ditto', MAIN, new, timeout=300)
    check(verify(new, True) == version, '复制期间原版发生变化')
    info = new / 'Contents/Info.plist'
    command(PLIST, '-replace', 'CFBundleIdentifier', '-string', DUAL, info)
    strings = list((new/'Contents/Resources').glob('*.lproj/InfoPlist.strings'))
    for path in [info] + strings:
        check(path.resolve() == path and path.stat().st_nlink == 1, '资源不是独立文件')
        data = plistlib.loads(command(PLIST, '-convert', 'xml1', '-o', '-', path))
        for key in ['CFBundleName', 'CFBundleDisplayName']:
            if key in data or path == info:
                data[key] = '微信2'
        path.write_bytes(plistlib.dumps(data, fmt=plistlib.FMT_BINARY))
    # 仅重签主程序，保留内部组件原签名。沿用已有微信2的本地签名方式。
    command(SIGN, '--force', '--sign', '-', '--timestamp=none', new)
    check(verify(new) == version and verify(MAIN, True) == version, '副本或原版核验失败')
    return new


def idle():
    check(not running(COPY), '请先正常退出微信2，原微信可以继续使用。')


@contextlib.contextmanager
def locked():
    check(COPY.parent.resolve() == COPY.parent, '应用程序目录路径异常')
    fd = os.open(COPY.parent, os.O_RDONLY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield
    finally:
        os.close(fd)


def backup_path(key):
    check(re.fullmatch(TOKEN, key) and STORE.resolve() == STORE, '备份编号或目录异常')
    path = STORE / key / '微信2.app.bak'
    check(path.resolve() == path, '备份路径包含链接')
    return path


def backups():
    check(STORE.resolve() == STORE, '备份目录包含链接')
    result = {'可用备份': {}, '异常备份': []}
    for p in sorted(STORE.glob('*')):
        if not re.fullmatch(TOKEN, p.name):
            continue
        try:
            path = backup_path(p.name)
            if os.path.lexists(path):
                result['可用备份'][p.name] = verify(path)
        except (OSError, ValueError, KeyError, TypeError, plistlib.InvalidFileException):
            result['异常备份'].append(p.name)
    return result


def reserve():
    key = datetime.datetime.now().strftime('%Y%m%d-%H%M%S-') + uuid.uuid4().hex[:8]
    backup = backup_path(key)
    backup.parent.mkdir(mode=0o700, parents=True, exist_ok=False)
    check(backup.parent.stat().st_dev == COPY.parent.stat().st_dev,
          '备份目录与应用不在同一磁盘，已停止。')
    return key, backup


def install(new, old, version):
    idle()
    check(current() == old and verify(new) == version, '替换前状态发生变化')
    key = backup = None
    if old:
        key, backup = reserve()
        idle()
        COPY.rename(backup)
    try:
        check(not os.path.lexists(COPY), '有其他程序占用微信2路径')
        new.rename(COPY)
        try:
            check(verify(COPY) == version, '安装后校验失败')
        except BaseException:
            COPY.rename(new)
            raise
    except BaseException:
        if backup:
            if not os.path.lexists(COPY):
                backup.rename(COPY)
            else:
                raise ValueError(f'路径已被占用，旧程序保留在 {backup}')
        raise
    return {'微信2': version, '原副本备份编号': key, '结果': '已放置并通过签名检查，尚未登录验证'}


def prepare(action):
    version = verify(MAIN, True)
    if action == 'trial':
        with tempfile.TemporaryDirectory(prefix='wechat-dual-') as tmp:
            app = build(Path(tmp).resolve(), version)
            return {'临时试制': verify(app), '结果': '未安装、未启动，临时文件自动清理'}
    with locked():
        old = current()
        if old == version and action != 'rebuild':
            return {'微信2': old, '结果': '复用现有副本'}
        if old:
            check(action == 'rebuild', '版本不同，请按需使用 rebuild')
            check(number(old) <= number(version), '禁止降级微信2')
        idle()
        check(os.access(COPY.parent, os.W_OK), '应用程序目录不可写，未自动提权。')
        with tempfile.TemporaryDirectory(prefix='.wechat-dual-', dir=COPY.parent) as tmp:
            new = build(Path(tmp), version)
            return install(new, old, version)


def restore(key):
    with locked():
        old = current()
        idle()
        src = backup_path(key)
        version = verify(src)
        with tempfile.TemporaryDirectory(prefix='.wechat-restore-', dir=COPY.parent) as tmp:
            new = Path(tmp)/COPY.name
            command('/usr/bin/ditto', src, new, timeout=300)
            return install(new, old, version)


def launch():
    with locked():
        a, b = verify(MAIN, True), current()
        check(b and a == b, '请先创建副本或处理版本差异')
        for app in (MAIN, COPY):
            if not running(app):
                command('/usr/bin/open', app)
                for _ in range(20):
                    if running(app):
                        break
                    time.sleep(0.5)
                check(running(app), f'{app.name} 未正常启动，请查看系统提示')
        time.sleep(5)
        check(running(MAIN) and running(COPY), '未观察到两个主程序持续运行，请查看微信提示')
        return {'结果': '两个主程序同时运行，需另外核实窗口、扫码登录和消息收发'}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=['status', 'latest', 'trial', 'ensure', 'rebuild', 'open', 'backups', 'restore'])
    parser.add_argument('key', nargs='?')
    args = parser.parse_args()
    check(sys.platform == 'darwin' and os.geteuid() != 0, '请在 Mac 普通用户会话内运行')
    check((args.action == 'restore') == bool(args.key), '仅 restore 需要一个备份编号')
    if args.action in ('status', 'latest'):
        result = inspect(args.action == 'latest')
    elif args.action in ('ensure', 'rebuild', 'trial'):
        result = prepare(args.action)
    elif args.action == 'open':
        result = launch()
    elif args.action == 'restore':
        result = restore(args.key)
    else:
        result = backups()
    print(json.dumps(result, ensure_ascii=False))
    return 1 if '请先处理' in result else 0


if __name__ == '__main__':
    try:
        sys.exit(main())
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError,
            plistlib.InvalidFileException) as exc:
        print(json.dumps({'已停止': str(exc)}, ensure_ascii=False), file=sys.stderr)
        sys.exit(1)
