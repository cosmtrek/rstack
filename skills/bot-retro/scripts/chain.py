#!/usr/bin/env python3
"""看一个 bot 子线程的完整派活链路：用户原话 → bot 发出的命令 → 子线程收到的消息 → 子线程回复 → 之后用户在 bot 聊天里说了什么。

用法: python3 -I chain.py <线程短 id 或完整 id>... [--full] [--after 3]
  短 id 取自 chains.tsv / samples.md（线程 id 里第一个 uuid 的前 8 位）。
  --full   不截短（派活消息、命令、回复原文都打全）
  --after  子线程最后一次活动之后，再列出用户在 bot 聊天里的前 N 条消息（看用户是否纠正 / 推翻），默认 3
数据位置和 scan.py 相同（$T3_USERDATA，或私有配置的 t3_userdata）。输出含原始消息、命令和路径，只在本机终端看，不要贴进公开仓库。
"""
import argparse
import importlib.util
import json
import os
import re
import sys

HERE = os.path.dirname(os.path.realpath(__file__))


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


bd = _load('bot_data', os.path.join(HERE, 'bot_data.py'))
paths = _load('rstack_paths', os.path.join(HERE, '..', '..', 'weekly-retro', 'scripts', 'rstack_paths.py'))


def config():
    """和 scan.py 一样：BOT_RETRO_CONFIG 指定的文件不存在、或任一配置解析失败都报错退出。"""
    configured = os.environ.get('BOT_RETRO_CONFIG')
    try:
        return bd.load_config(configured or os.path.join(paths.CONFIG_DIR, 'bot-retro.json'), bool(configured))
    except bd.DataError as e:
        sys.exit(str(e))


def main():
    ap = argparse.ArgumentParser(description='查看 bot 子线程的完整派活链路')
    ap.add_argument('ids', nargs='+')
    ap.add_argument('--full', action='store_true')
    ap.add_argument('--after', type=int, default=3)
    args = ap.parse_args()
    W = 10 ** 9 if args.full else 600

    def cut(s, n=W):
        s = (s or '').strip()
        return s if len(s) <= n else s[:n] + f'…（共 {len(s)} 字，--full 看全文）'

    try:
        data = bd.Data(bd.userdata_dir(config()))
        index = {}
        for bid in data.bots:
            for t in data.threads(bid):
                index[t['thread_id']] = (bid, t)
        show(data, index, args, W, cut)
    except FileNotFoundError as e:
        sys.exit(f'找不到 T3 数据库：{e}')
    except bd.DataError as e:
        sys.exit(f'bot-retro：{e}')


def show(data, index, args, W, cut):
    for key in args.ids:
        hits = [k for k in index if k == key or bd.short(k).startswith(key) or k.startswith(key)]
        if len(hits) != 1:
            print(f'## {key}：匹配到 {len(hits)} 个子线程，换更长的前缀\n')
            continue
        bid, t = index[hits[0]]
        ch = data.chain(bid, t)
        bot = data.bots[bid]['name']
        print(f"## {bd.short(t['thread_id'])} · {ch['meta']['title']}")
        print(f"bot {bot} · 事项 #{t.get('item_id') or '-'} · follow={t.get('follow')} · 状态 {t.get('status')} · "
              f"模型 {ch['meta']['model']} · 运行 {len(ch['runs'])} 次 {[s for _, s in ch['runs']][-3:]} · 接管 {t.get('taken_over')}\n")
        last_ts = t['ts']
        msgs = [m for m in ch['messages'] if m['kind'] != 'notice']
        for i, m in enumerate(msgs):
            last_ts = max(last_ts or 0, m['ts'] or 0)
            # 连续的子线程回复只打最后一条（多是进度播报），前面的记个数
            if m['kind'] == 'assistant' and i + 1 < len(msgs) and msgs[i + 1]['kind'] == 'assistant':
                continue
            if m['kind'] == 'assistant':
                run = 0
                for x in msgs[:i][::-1]:
                    if x['kind'] != 'assistant':
                        break
                    run += 1
                if run:
                    print(f'  （省略 {run} 条进度回复）')
            tag = {'dispatch': '派活', 'followup': '追加', 'user_direct': '用户直接说', 'peer': '其他线程发来', 'assistant': '子线程回复'}.get(m['kind'], m['kind'])
            if m['kind'] in ('dispatch', 'followup'):
                src = m.get('source') or []
                if src and m.get('inferred'):
                    print('  （这一回合没有用户消息，下面是跨回合推断的原话）')
                if src:
                    for s in src:
                        print(f"[{bd.fmt_ts(s['ts'])}] 用户 → {bot}（图 {s['imgs']}）：{cut(s['text'], W // 2)}")
                else:
                    print(f"[{bd.fmt_ts(m['ts'])}] （这一回合没有用户消息：routine 或 bot 自发）")
                cmd = m.get('cmd')
                if cmd:
                    print(f"[{bd.fmt_ts(cmd['start'])}] {bot} 运行命令（exit {cmd['exit']}）：{cut(cmd['input'], W // 2)}")
                else:
                    print('  （没对上 t3bot 命令）')
            print(f"[{bd.fmt_ts(m['ts'])}] {tag}（图 {m['imgs']}）：{cut(m['text']) if m['kind'] != 'assistant' else cut(m['text'], W // 2)}\n")
        # 之后用户在 bot 聊天里说了什么
        later = [m for m in data.chat(bid) if m['role'] == 'user' and (m['ts'] or 0) > (last_ts or 0)][:args.after]
        if later:
            print('### 子线程最后活动之后，用户对 bot 说')
            for m in later:
                print(f"[{bd.fmt_ts(m['ts'])}]（图 {m['imgs']}）{cut(m['text'], 300)}")
        print('\n' + '-' * 60 + '\n')


if __name__ == '__main__':
    main()
