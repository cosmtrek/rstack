#!/usr/bin/env python3
"""把用户已确认的 bot-retro 补丁直接发给目标 bot，不用用户再手动复制给 bot。

用法: python3 -I apply.py <patches.json> [--only B1,K1] [--apply]
  默认只预演：列出每条补丁会对哪些 bot 跑什么命令、Instructions 会怎么变，不改任何东西。
  --apply  真的执行；只执行 "confirmed": true 的补丁（用户在第 6 步逐条确认过的）。
  --only   只处理这些编号。

补丁文件放本期目录（私有，不进仓库），格式：
{"patches": [
  {"id": "B1", "kind": "instructions-add", "scope": "common", "targets": "all", "rule": "一句话规则", "why": "本期依据，一句话", "confirmed": true},
  {"id": "B2", "kind": "instructions-add", "scope": "single", "targets": ["某个 bot 的名字"], "rule": "…", "confirmed": true},
  {"id": "D1", "kind": "instructions-drop", "scope": "single", "targets": ["某个 bot"], "lines": ["要删的整行"], "why": "已下沉到全局规则", "confirmed": true},
  {"id": "S1", "kind": "shared-skill", "scope": "common", "name": "dispatch-template", "file": "skills/dispatch-template/SKILL.md", "confirmed": true},
  {"id": "K1", "kind": "bot-skill", "scope": "single", "targets": ["某个 bot"], "name": "…", "file": "…", "confirmed": true}
]}
- scope：common（共性，targets 写 "all" 或 ≥2 个 bot）/ single（单 bot，targets 恰好 1 个）。两者对不上就报错，避免把单 bot 的规则推给所有 bot。
- instructions-add（旧名 role-add 也认）：加一条规则。服务端 appendRule 总是追加到末尾；末尾是 `## …` 小节时改用整份替换，把规则插到第一个小节之前。
- instructions-drop：从 Instructions 里删掉这些整行（规则下沉到全局 / 项目规则后，删 bot 里重复的那份）；找不到就跳过该补丁，不静默放过。
  下沉本身（改全局 `$RSTACK_HOME/global/AGENTS.md` 或项目规则）不归本脚本：复盘会话按用户确认直接改规则文件（项目规则走项目的提交流程），改好再发 drop。
- workers（旧版 For workers 段）已不支持：T3 Code 0.1.14 起整份 Instructions 都带给子线程，子线程该守的研发规范下沉到全局 / 项目规则。
- 同一 bot 的多条 Instructions 补丁按顺序叠成一份，只跑一次命令：单条 add 且没有小节时用 `instructions add -`，否则 `instructions edit -`。
- **新版直接生效，没有审批卡片**（T3 Code 0.1.14 起 `instructions add|edit` 不再走 questions）。所以用户在第 6 步的逐条确认就是审批，
  没有 "confirmed": true 的一律不发。带 why 的补丁执行后用 `t3bot say` 在那个 bot 的聊天里说明改了什么、为什么，用户在聊天里能看到也能叫 bot 改回去。
  改之前的整份 Instructions 备份到补丁文件旁的 backup/，误改时用它 `instructions edit -` 恢复。
- shared-skill：写 <userdata>/bots/skills/<name>/SKILL.md，对所有 bot 生效；bot-skill：写那个 bot 的 workspace/skills/<name>/SKILL.md。
  覆盖前把旧文件备份到 backup/。file 是相对补丁文件的路径。
- 每次执行追加一行到补丁文件旁的 applied.jsonl（编号、bot、结果），台账据此记「已生效，待验证」。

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

KINDS = {'instructions-add', 'instructions-drop', 'shared-skill', 'bot-skill'}
ALIASES = {'role-add': 'instructions-add'}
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

    def instructions(self, bot_id):
        """读当前 Instructions：优先 CLI（和服务端看到的一致，memory 线程运行中也准），读不到再读 instructions.md / role.md。"""
        try:
            out = self.run(bot_id, ['instructions'])
            return '' if out == '(no instructions yet)' else out
        except (RuntimeError, OSError, subprocess.TimeoutExpired):
            for name in ('instructions.md', 'role.md'):
                try:
                    with open(os.path.join(self.userdata, 'bots', bot_id, name), encoding='utf-8') as f:
                        return f.read()
                except OSError:
                    continue
            return ''


def bots(userdata):
    conn = bd.connect(os.path.join(userdata, 'bots', 'bots.sqlite'))
    return {r['id']: r['name'] for r in conn.execute('SELECT id, name FROM bots')}


def resolve(p, all_bots):
    """补丁的目标 bot：[(id, name)]。顺带检查 scope 和 targets 是否一致。"""
    kind, scope, targets = p.get('kind'), p.get('scope'), p.get('targets')
    if kind == 'workers':
        raise ValueError('workers（For workers 段）已不支持：新版整份 Instructions 都带给子线程，研发规范下沉到全局 / 项目规则')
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
    """模拟服务端的 appendRule；有 ## 小节时把规则插到第一个小节前，返回 (新 Instructions, 是否要用 edit)。"""
    line = rule.strip() if re.match(r'^\s*(?:[-*+]|\d+[.)])\s', rule) else f'- {rule.strip()}'
    m = SECTION.search(role)
    if not m:
        return (line if not role.strip() else f'{role.rstrip()}\n{line}'), False
    head, tail = role[:m.start()].rstrip(), role[m.start():]
    return (f'{head}\n{line}\n\n{tail}' if head else f'{line}\n\n{tail}'), True


def drop_lines(text, lines):
    """从 Instructions 里删掉这些整行（按去掉首尾空白比较）；找不到就报错，不静默放过。"""
    kept = text.splitlines()
    for line in lines:
        hit = [i for i, k in enumerate(kept) if k.strip() == line.strip()]
        if not hit:
            raise ValueError(f'drop 的行不在当前 Instructions 里：{line.strip()[:40]}…')
        del kept[hit[0]]
    return re.sub(r'\n{3,}', '\n\n', '\n'.join(kept)).strip('\n') + '\n'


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
    edits = {}  # bot id → 合成中的 Instructions（见下方循环）
    mode = '执行' if args.apply else '预演（加 --apply 才执行）'
    print(f'{mode}：{len(patches)} 条补丁，本机 bot {len(all_bots)} 个')

    for p in patches:
        pid = p.get('id', '?')
        if only and pid not in only:
            continue
        p = {**p, 'kind': ALIASES.get(p.get('kind'), p.get('kind'))}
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

        # Instructions 补丁先在内存里按顺序叠到同一个 bot 上，循环后每个 bot 只跑一次命令，
        # 用户看到的是一次完整的改动，backup/ 里也只有一份改前的版本。
        if args.apply and not go:
            continue
        for bid, bname in targets:
            st = edits.setdefault(bid, {'name': bname, 'base': None, 'after': None, 'ids': [], 'kinds': [], 'whys': []})
            if st['base'] is None:
                st['base'] = st['after'] = t3.instructions(bid)
            cur = st['after']
            if p['kind'] == 'instructions-add':
                rule = (p.get('rule') or '').strip()
                if not rule:
                    print('    跳过：rule 为空')
                    break
                plain = re.sub(r'^\s*(?:[-*+]|\d+[.)])\s+', '', rule)
                if plain in cur:
                    print(f'    {bname}：Instructions 里已有这条，跳过')
                    continue
                after, _ = add_rule(cur, rule)
            else:
                lines = p.get('lines') or []
                if not lines:
                    print('    跳过：lines 为空')
                    break
                try:
                    after = drop_lines(cur, lines)
                except ValueError as e:
                    print(f'    {bname}：跳过：{e}')
                    continue
            show_diff(cur, after, 'Instructions（相对前一条补丁）')
            if after.strip() == cur.strip():
                continue
            st['after'] = after
            st['ids'].append(pid)
            st['kinds'].append(p['kind'])
            if p.get('why'):
                why = re.sub(r'^' + re.escape(pid) + r'[：:]\s*', '', p['why'].strip())  # why 自带编号前缀时去重
                st['whys'].append(f'{pid}：{why}')

    for bid, st in edits.items():
        before, after, bname, ids = st['base'], st['after'], st['name'], st['ids']
        if not ids:
            continue
        single_add = st['kinds'] == ['instructions-add'] and not SECTION.search(before)
        argv, stdin = (['instructions', 'add', '-'], after[len(before.rstrip()):].strip()) if single_add \
            else (['instructions', 'edit', '-'], after)
        print(f"[{'+'.join(ids)}] {bname}：合成 1 次 → t3bot {' '.join(argv)}（直接生效，没有审批卡片）")
        show_diff(before, after, 'Instructions（合计）')
        if not args.apply:
            continue
        bk = os.path.join(base, 'backup', f"instructions-{bname}-{dt.datetime.now():%Y%m%d%H%M%S}.md")
        os.makedirs(os.path.dirname(bk), exist_ok=True)
        with open(bk, 'w', encoding='utf-8') as f:
            f.write(before)
        try:
            out = t3.run(bid, argv, stdin)
            print(f'      → {out.splitlines()[0] if out else ""}（改前备份：{bk}）')
            ok = not re.search(r'question \S+?\)', out)  # 万一服务端又改回走审批，记成 asked
            for pid in ids:
                log.append({'id': pid, 'kind': 'instructions', 'bot': bname, 'result': 'applied' if ok else 'asked',
                            'output': out[:120], 'backup': bk, 'batch': '+'.join(ids)})
            if st['whys']:
                t3.run(bid, ['say', '-'], f"（bot-retro 复盘按用户确认改了 Instructions：{'、'.join(ids)}）\n"
                       + '\n'.join(f'- {w}' for w in st['whys']) + '\n不对的话直接告诉我改回去。')
        except (RuntimeError, OSError, subprocess.TimeoutExpired) as e:
            print(f'      失败：{e}')
            for pid in ids:
                log.append({'id': pid, 'kind': 'instructions', 'bot': bname, 'result': f'failed: {str(e)[:120]}'})

    if log:
        now = dt.datetime.now().astimezone().isoformat(timespec='minutes')
        with open(os.path.join(base, 'applied.jsonl'), 'a', encoding='utf-8') as f:
            for r in log:
                f.write(json.dumps({'at': now, **r}, ensure_ascii=False) + '\n')
        print(f"记录：{os.path.join(base, 'applied.jsonl')}。Instructions 改动已直接生效，台账记「已生效，待验证」。")


if __name__ == '__main__':
    main()
