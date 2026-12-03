#!/usr/bin/env python3
"""把用户已确认的 bot-retro 补丁直接发给目标 bot，不用用户再手动复制给 bot。

用法: python3 -I apply.py <patches.json> [--only B1,W1] [--apply]
  默认只预演：列出每条补丁会对哪些 bot 跑什么命令、role 会怎么变，不改任何东西。
  --apply  真的执行；只执行 "confirmed": true 的补丁（用户在第 6 步逐条确认过的）。
  --only   只处理这些编号。

补丁文件放本期目录（私有，不进仓库），格式：
{"patches": [
  {"id": "B1", "kind": "role-add", "scope": "common", "targets": "all", "rule": "一句话规则", "why": "本期依据，一句话", "confirmed": true},
  {"id": "B2", "kind": "role-add", "scope": "single", "targets": ["某个 bot 的名字"], "rule": "…", "confirmed": true},
  {"id": "W1", "kind": "workers", "scope": "common", "targets": "all", "text": "- For workers 段的完整正文", "confirmed": true},
  {"id": "S1", "kind": "shared-skill", "scope": "common", "name": "dispatch-template", "file": "skills/dispatch-template/SKILL.md", "confirmed": true},
  {"id": "K1", "kind": "bot-skill", "scope": "single", "targets": ["某个 bot"], "name": "…", "file": "…", "confirmed": true}
]}
- scope：common（共性，targets 写 "all" 或 ≥2 个 bot）/ single（单 bot，targets 恰好 1 个）。两者对不上就报错，避免把单 bot 的规则推给所有 bot。
- role-add：经 `t3bot --bot <id> role add -` 从 stdin 发规则；role 末尾是 `## …` 小节（例如 For workers）时，
  直接 add 会把规则追加进那一节，这时改用 `role edit -` 把规则插到第一个 `## ` 小节之前。
- workers：读出当前 role，整段替换 `## For workers`（没有就加在末尾）；可选 drop（行列表）把搬进去的规则从主规则里删掉，找不到就跳过该补丁。
- 同一 bot 的多条 role 补丁按顺序叠成一份 role，只发一张 `role edit -` 卡片：审批时服务端原样重跑命令，
  分开发的 role edit 会覆盖先批准的改动，role add 会落进后批准的 For workers 段。只有单条 role-add 且 role 无小节时才用 role add。
- 两种 role 改动都只会在目标 bot 的聊天里生成一张审批卡片（24 小时内有效），用户点批准才生效；本脚本不代批。
  带 why 的补丁会先用 `t3bot say` 在那个 bot 的聊天里说明来由，让用户看卡片时知道为什么。
- shared-skill：写 <userdata>/bots/skills/<name>/SKILL.md，对所有 bot 生效；bot-skill：写那个 bot 的 workspace/skills/<name>/SKILL.md。
  技能文件 T3 没有审批，用户确认补丁清单就是审批；覆盖前把旧文件备份到补丁文件旁的 backup/。file 是相对补丁文件的路径。
- 每次执行追加一行到补丁文件旁的 applied.jsonl（编号、bot、结果），台账据此记「已发起，待批准」。

t3bot 默认用 <userdata>/bots/bin/t3bot（T3 服务写的启动脚本），可用配置 t3bot 或环境变量 T3BOT 改。
命令按参数列表调用、文本走 stdin，不经 shell，反引号和 $( 不会被展开。
"""
import argparse
import datetime as dt
import difflib
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys

HERE = os.path.dirname(os.path.realpath(__file__))


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


bd = _load('bot_data', os.path.join(HERE, 'bot_data.py'))
paths = _load('rstack_paths', os.path.join(HERE, '..', '..', 'agent-retro', 'scripts', 'rstack_paths.py'))

KINDS = {'role-add', 'workers', 'shared-skill', 'bot-skill'}
WORKERS = re.compile(r'^##\s*For workers\b.*$', re.M | re.I)
SECTION = re.compile(r'^##\s', re.M)


def config():
    configured = os.environ.get('BOT_RETRO_CONFIG')
    try:
        return bd.load_config(configured or os.path.join(paths.CONFIG_DIR, 'bot-retro.json'), bool(configured))
    except bd.DataError as e:
        sys.exit(str(e))


class T3bot:
    def __init__(self, exe, userdata):
        self.exe, self.userdata = exe, userdata

    def run(self, bot_id, argv, stdin=''):
        p = subprocess.run([self.exe, '--bot', bot_id, *argv], input=stdin, capture_output=True, text=True, timeout=60)
        out = (p.stdout + p.stderr).strip()
        if p.returncode != 0:
            raise RuntimeError(out or f't3bot 退出码 {p.returncode}')
        return out

    def role(self, bot_id):
        """读当前 role：优先 CLI（和服务端看到的一致），读不到再读 role.md。"""
        try:
            out = self.run(bot_id, ['role'])
            return '' if out == '(no role yet)' else out
        except (RuntimeError, OSError, subprocess.TimeoutExpired):
            try:
                with open(os.path.join(self.userdata, 'bots', bot_id, 'role.md'), encoding='utf-8') as f:
                    return f.read()
            except OSError:
                return ''


def bots(userdata):
    conn = bd.connect(os.path.join(userdata, 'bots', 'bots.sqlite'))
    return {r['id']: r['name'] for r in conn.execute('SELECT id, name FROM bots')}


def resolve(p, all_bots):
    """补丁的目标 bot：[(id, name)]。顺带检查 scope 和 targets 是否一致。"""
    kind, scope, targets = p.get('kind'), p.get('scope'), p.get('targets')
    if kind not in KINDS:
        raise ValueError(f'kind 应为 {"/".join(sorted(KINDS))}')
    if scope not in ('common', 'single'):
        raise ValueError('scope 应为 common（共性）或 single（单 bot）')
    if kind == 'shared-skill':
        if scope != 'common':
            raise ValueError('shared-skill 对所有 bot 生效，scope 只能是 common；单 bot 的技能用 bot-skill')
        return []
    if targets == 'all':
        out = sorted(all_bots.items(), key=lambda kv: kv[1])
    elif isinstance(targets, list) and targets:
        by_name = {n: i for i, n in all_bots.items()}
        out = []
        for t in targets:
            if t in all_bots:
                out.append((t, all_bots[t]))
            elif t in by_name:
                out.append((by_name[t], t))
            else:
                raise ValueError(f'找不到 bot：{t}')
    else:
        raise ValueError('targets 应为 "all" 或 bot 名字 / id 的列表')
    if scope == 'single' and len(out) != 1:
        raise ValueError('scope=single 的补丁只能有 1 个目标 bot；共性问题把 scope 改成 common')
    if scope == 'common' and len(out) < 2 and len(all_bots) > 1:
        raise ValueError('scope=common 的补丁要发给 "all" 或 ≥2 个 bot；只改一个就把 scope 改成 single')
    return out


def add_rule(role, rule):
    """模拟服务端的 appendRule；role 末尾是 ## 小节时把规则插到第一个小节前，返回 (新 role, 是否要用 role edit)。"""
    line = rule.strip() if re.match(r'^\s*(?:[-*+]|\d+[.)])\s', rule) else f'- {rule.strip()}'
    m = SECTION.search(role)
    if not m:
        return (line if not role.strip() else f'{role.rstrip()}\n{line}'), False
    head, tail = role[:m.start()].rstrip(), role[m.start():]
    return (f'{head}\n{line}\n\n{tail}' if head else f'{line}\n\n{tail}'), True


def drop_lines(role, lines):
    """从 role 的 For workers 段之外删掉这些整行（搬进 For workers 的规则不在主规则里重复）；找不到就报错，不静默放过。"""
    m = WORKERS.search(role)
    head, tail = (role[:m.start()], role[m.start():]) if m else (role, '')
    kept = head.splitlines()
    for line in lines:
        hit = [i for i, k in enumerate(kept) if k.strip() == line.strip()]
        if not hit:
            raise ValueError(f'drop 的行不在当前 role 主规则里：{line.strip()[:40]}…')
        del kept[hit[0]]
    head = re.sub(r'\n{3,}', '\n\n', '\n'.join(kept)).strip('\n')
    return f'{head}\n\n{tail}' if head and tail else (head + '\n' if head else tail)


def set_workers(role, text):
    body = text.strip()
    if not WORKERS.search(body.splitlines()[0] if body else ''):
        body = f'## For workers\n\n{body}'
    m = WORKERS.search(role)
    if not m:
        return f'{role.rstrip()}\n\n{body}\n' if role.strip() else f'{body}\n'
    nxt = SECTION.search(role, m.end())
    end = nxt.start() if nxt else len(role)
    rest = role[end:]
    return role[:m.start()] + body + ('\n\n' + rest if rest else '\n')


def show_diff(before, after, label):
    d = list(difflib.unified_diff(before.splitlines(), after.splitlines(), 'before', 'after', lineterm='', n=1))
    print(f'    {label} 变化：' + ('无' if not d else ''))
    for line in d[2:]:
        print(f'      {line}')


def main():
    ap = argparse.ArgumentParser(description='把确认过的 bot-retro 补丁发给目标 bot')
    ap.add_argument('patches', help='补丁文件（JSON），放本期目录')
    ap.add_argument('--only', help='只处理这些编号，逗号分隔')
    ap.add_argument('--apply', action='store_true', help='真的执行（默认只预演）')
    args = ap.parse_args()

    cfg = config()
    userdata = bd.userdata_dir(cfg)
    exe = os.path.expanduser(os.environ.get('T3BOT') or cfg.get('t3bot') or os.path.join(userdata, 'bots', 'bin', 't3bot'))
    if not os.access(exe, os.X_OK):
        sys.exit(f'找不到可执行的 t3bot：{exe}。用配置 t3bot 或环境变量 T3BOT 指定。')
    t3 = T3bot(exe, userdata)
    pfile = os.path.abspath(os.path.expanduser(args.patches))
    paths.refuse_repo_out(os.path.dirname(pfile), '$BOT_RETRO_DIR 本期目录')
    try:
        with open(pfile, encoding='utf-8') as f:
            patches = json.load(f).get('patches') or []
    except (OSError, ValueError, AttributeError) as e:
        sys.exit(f'读补丁文件失败：{e}')
    try:
        all_bots = bots(userdata)
    except (OSError, bd.DataError) as e:
        sys.exit(f'读 bots.sqlite 失败：{e}')
    only = set(args.only.split(',')) if args.only else None
    base = os.path.dirname(pfile)
    log = []
    roles = {}  # bot id → 合成中的 role（见下方循环）
    mode = '执行' if args.apply else '预演（加 --apply 才执行）'
    print(f'{mode}：{len(patches)} 条补丁，本机 bot {len(all_bots)} 个')

    for p in patches:
        pid = p.get('id', '?')
        if only and pid not in only:
            continue
        try:
            targets = resolve(p, all_bots)
        except ValueError as e:
            print(f'[{pid}] 跳过：{e}')
            continue
        scope = '共性' if p['scope'] == 'common' else '单 bot'
        who = '所有 bot（共享技能目录）' if p['kind'] == 'shared-skill' else '、'.join(n for _, n in targets)
        print(f"[{pid}] {p['kind']} · {scope} → {who}")
        go = args.apply and p.get('confirmed') is True
        if args.apply and not go:
            print('    跳过：没有 "confirmed": true，先给用户确认')

        if p['kind'] in ('shared-skill', 'bot-skill'):
            src = os.path.join(base, os.path.expanduser(p.get('file') or ''))
            name = p.get('name') or ''
            if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._-]*', name) or not os.path.isfile(src):
                print('    跳过：name 要是单层目录名，file 要指向存在的 SKILL.md')
                continue
            with open(src, encoding='utf-8') as f:
                new = f.read()
            dests = ([('', os.path.join(userdata, 'bots', 'skills', name, 'SKILL.md'))] if p['kind'] == 'shared-skill'
                     else [(n, os.path.join(userdata, 'bots', i, 'workspace', 'skills', name, 'SKILL.md')) for i, n in targets])
            for bname, dest in dests:
                old = open(dest, encoding='utf-8').read() if os.path.exists(dest) else ''
                show_diff(old, new, f'技能 {name}' + (f'（{bname}）' if bname else ''))
                if not go or old == new:
                    continue
                if old:
                    bk = os.path.join(base, 'backup', f"{pid}-{bname or 'shared'}-{name}.md")
                    os.makedirs(os.path.dirname(bk), exist_ok=True)
                    shutil.copyfile(dest, bk)
                os.makedirs(os.path.dirname(dest), exist_ok=True)
                with open(dest, 'w', encoding='utf-8') as f:
                    f.write(new)
                print('    已写入，下一回合起生效')
                log.append({'id': pid, 'kind': p['kind'], 'bot': bname or '*', 'result': 'written'})
            continue

        # role 补丁先在内存里按顺序叠到同一个 bot 的 role 上，循环后每个 bot 只发一张卡片：
        # 审批时服务端原样重跑命令，分开发的 role edit 会覆盖先批准的改动，role add 会落进后批准的 For workers 段。
        if args.apply and not go:
            continue
        for bid, bname in targets:
            st = roles.setdefault(bid, {'name': bname, 'base': None, 'after': None, 'ids': [], 'kinds': [], 'whys': []})
            if st['base'] is None:
                st['base'] = st['after'] = t3.role(bid)
            role = st['after']
            if p['kind'] == 'role-add':
                rule = (p.get('rule') or '').strip()
                if not rule:
                    print('    跳过：rule 为空')
                    break
                plain = re.sub(r'^\s*(?:[-*+]|\d+[.)])\s+', '', rule)
                if plain in role:
                    print(f'    {bname}：role 里已有这条，跳过')
                    continue
                after, _ = add_rule(role, rule)
            else:
                text = p.get('text') or ''
                if not text.strip():
                    print('    跳过：text 为空')
                    break
                try:
                    after = set_workers(drop_lines(role, p.get('drop') or []), text)
                except ValueError as e:
                    print(f'    {bname}：跳过：{e}')
                    continue
            show_diff(role, after, 'role（相对前一条补丁）')
            if after.strip() == role.strip():
                continue
            st['after'] = after
            st['ids'].append(pid)
            st['kinds'].append(p['kind'])
            if p.get('why'):
                why = re.sub(r'^' + re.escape(pid) + r'[：:]\s*', '', p['why'].strip())  # why 自带编号前缀时去重
                st['whys'].append(f'{pid}：{why}')

    for bid, st in roles.items():
        role, after, bname, ids = st['base'], st['after'], st['name'], st['ids']
        if not ids:
            continue
        single_add = st['kinds'] == ['role-add'] and not SECTION.search(role)
        argv, stdin = (['role', 'add', '-'], after[len(role.rstrip()):].strip()) if single_add else (['role', 'edit', '-'], after)
        print(f"[{'+'.join(ids)}] {bname}：合成 1 张卡片 → t3bot role {' '.join(argv[1:])}")
        show_diff(role, after, 'role（合计）')
        if not args.apply:
            continue
        try:
            if st['whys']:
                t3.run(bid, ['say', '-'], f"（bot-retro 复盘发起 {'、'.join(ids)}）\n" + '\n'.join(f'- {w}' for w in st['whys'])
                       + '\n稍后会出现一张修改 role 的审批卡片（合并了以上几条），批准后生效。')
            out = t3.run(bid, argv, stdin)
            print(f'      → {out.splitlines()[0] if out else ""}')
            m = re.search(r'question (\S+?)\)', out)
            for pid in ids:
                log.append({'id': pid, 'kind': 'role', 'bot': bname, 'result': 'asked' if m else out[:120],
                            'question': m.group(1) if m else None, 'card': '+'.join(ids)})
        except (RuntimeError, OSError, subprocess.TimeoutExpired) as e:
            print(f'      失败：{e}')
            for pid in ids:
                log.append({'id': pid, 'kind': 'role', 'bot': bname, 'result': f'failed: {str(e)[:120]}'})

    if log:
        now = dt.datetime.now().astimezone().isoformat(timespec='minutes')
        with open(os.path.join(base, 'applied.jsonl'), 'a', encoding='utf-8') as f:
            for r in log:
                f.write(json.dumps({'at': now, **r}, ensure_ascii=False) + '\n')
        print(f"记录：{os.path.join(base, 'applied.jsonl')}。role 改动要到对应 bot 的聊天里点批准才生效。")


if __name__ == '__main__':
    main()
