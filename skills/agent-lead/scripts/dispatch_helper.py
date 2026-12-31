"""Isolated Python entry points for dispatch.sh."""

import argparse
import glob
import json
import os
from pathlib import Path
import re
import sys

# The skill may be installed as a symlink into this checkout.
sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
from lib.rstack_shared.paths import latest_codex_model  # noqa: E402


def git_write_conflicts(brief):
    """Print brief lines asking for unauthorized git writes."""
    command = r"(?<![a-zA-Z0-9_/-])git[ \t]+(commit|push)(?![a-zA-Z0-9_/-])"
    negation = r"不要|不得|禁止|严禁|避免|无需|不(?:执行|运行|做|跑|进行|允许|提交|推送|能|要求)|无\s*$|\b(?:do not|don't|never|must not|should not|shall not)\b|(?<![-\w])no(?![-\w])"
    lead = r"(?:主会话|\bLead\b)[^，。；;,：:（）()]{0,30}$"
    instruction = r"(?:请|需(?:要)?|务必|必须|然后|再|执行|运行|做|进行|使用|直接|最后|验证通过后|测试通过后|通过后|完成后|\b(?:run|execute|then|must|please|perform|use)\b)\s*[:：]?\s*$"
    allow = re.compile(r"^(?:(?:本次)?(?:明确)?(?:放行(?:的写操作)?|允许|可执行)[：:]?|authorized writes?\s*:)\s*", re.I)
    illustration = r"\be\.g\.|\bfor example\b|\bsuch as\b|\blike\b"
    parenthetical_example = re.compile(rf"\(\s*(?:{illustration})[^()]*\)", re.I)
    inline_example = re.compile(rf"(?:\be\.g\.|\bfor example\b|\bsuch as\b|(?:^|(?<=[,;:]))\s*like\b)[^。；;！!？?]*?(?=\.(?:\s|$)|[。；;！!？?]|$)", re.I)
    conjunction = r"[/或和及、]|\band(?:/or)?\b|\bor\b"
    allowed = set()
    matches = []
    risk = False
    with open(brief, encoding="utf-8", errors="replace") as f:
        for number, raw in enumerate(f, 1):
            line = raw.rstrip()
            plain = re.sub(r"[`*]", "", line).strip()
            plain = re.sub(r"\bgit\s+commit/push\b", "git commit / git push", plain, flags=re.I)
            if plain.startswith("#"):
                heading = re.match(r"^(#{1,6})\s+(.+)$", plain)
                if heading and len(heading[1]) <= 2:
                    risk = heading[1] == "##" and heading[2].casefold() in {"业务风险", "business risk"}
                continue
            marker = re.fullmatch(r"\s*<!--\s*allow-git-write:\s*(.*?)\s*-->\s*", line)
            if marker and re.fullmatch(r"git (?:commit|push)(?:\s*[,/]\s*git (?:commit|push))*", marker[1]):
                allowed.update(re.findall(command, marker[1]))
                continue
            if plain.startswith((">", "<!--")):
                continue
            plain = inline_example.sub(" ", parenthetical_example.sub(" ", plain))
            for sentence in re.split(r"[。；;！!？?]|\.(?=\s|$)|\s+but\s+|(?:但是|但)(?=仍|需|要|请|必须|可以|执行)", plain, flags=re.I):
                authorization_list = False
                for clause in re.split(r"[，,]", sentence):
                    clause = re.sub(r"^\s*(?:[-+]\s+|\d+[.)]\s+)", "", clause).strip()
                    if authorization_list:
                        clause = re.sub(r"^(?:and|or)\s+", "", clause, flags=re.I)
                        if not re.match(command, clause, re.I):
                            authorization_list = False
                    authorization = allow.match(clause) if risk else None
                    active = False
                    in_list = authorization_list
                    authorization_list = False
                    for hit in re.finditer(command, clause, re.I):
                        prefix = clause[:hit.start()]
                        suffix = clause[hit.end():]
                        if (re.search(negation, prefix, re.I) or re.search(lead, prefix, re.I)
                                or re.search(r"(?:^|[:：])\s*当.+(?:brief|正文)", prefix, re.I)
                                or re.match(r"\s*[（(]?\s*(?:交|留)?由\s*(?:主会话|Lead\b)|\s*[（(]?\s*(?:is\s+)?(?:owned|handled|done|performed)\s+by\s+(?:the\s+)?Lead\b", suffix, re.I)):
                            continue
                        if in_list or (authorization and hit.start() >= authorization.end()):
                            allowed.add(hit[1].lower())
                            authorization_list = True
                        elif (not prefix or re.search(instruction, prefix, re.I)
                              or re.search(r"(?:&&|\|\|)\s*$", prefix)
                              or (active and re.search(rf"(?:{conjunction})\s*$", prefix, re.I))):
                            matches.append((hit[1].lower(), number, line))
                            active = True
                    if not re.search(negation, clause, re.I) and not re.search(lead, clause, re.I):
                        if re.search(r"(?:完成\s*merge\s+commit\b|只在本地\s*commit\s*合并提交)", clause, re.I):
                            matches.append(("commit", number, line))
    for number, line in sorted({(n, line) for action, n, line in matches if action not in allowed}):
        print(f"{number}:{line}")


def detect_live_lead():
    cid = os.environ.get("ANTIGRAVITY_CONVERSATION_ID") or ""
    app = os.environ.get("ANTIGRAVITY_APP_DATA_DIR") or ""
    if cid:
        model = ""
        if app:
            logs = os.path.join(app, "brain", cid, ".system_generated", "logs")
            for fn in ("transcript.jsonl", "transcript_full.jsonl"):
                p = os.path.join(logs, fn)
                if os.path.isfile(p):
                    try:
                        for line in reversed(open(p, encoding="utf-8", errors="replace").readlines()):
                            if '"PLANNER_RESPONSE"' not in line:
                                continue
                            m = json.loads(line).get("model")
                            if isinstance(m, str) and m:
                                model = m
                                break
                    except Exception:
                        pass
                    if model:
                        break
        return "agy", model
    tid = os.environ.get("CODEX_THREAD_ID") or ""
    if tid:
        model = ""
        ch = os.path.expanduser(os.environ.get("CODEX_HOME") or "~/.codex")
        for p in glob.glob(os.path.join(glob.escape(ch), "sessions", "**", f"*{tid}*.jsonl"), recursive=True):
            try:
                for line in reversed(open(p, encoding="utf-8", errors="replace").readlines()):
                    if '"turn_context"' not in line:
                        continue
                    m = (json.loads(line).get("payload") or {}).get("model")
                    if isinstance(m, str) and m:
                        model = m
                        break
            except Exception:
                pass
            if model:
                break
        return "codex", model
    if os.environ.get("CLAUDECODE") or os.environ.get("CLAUDE_CODE_ENTRYPOINT"):
        return "claude", ""
    return "", ""


def resolve_config(stage, prev_backend, prev_model, prev_src):
    """Print routing fields separated by US, then one writable directory per line."""
    rh = os.path.expanduser(os.environ.get("RSTACK_HOME") or "~/.rstack")
    cfg_env = os.environ.get("AGENT_LEAD_CONFIG")
    cfg_path = os.path.expanduser(cfg_env) if cfg_env else os.path.join(rh, "config", "agent-lead.json")
    cfg = {}
    if os.path.exists(cfg_path):
        try:
            with open(cfg_path, encoding="utf-8") as source:
                cfg = json.load(source)
        except Exception as e:
            sys.exit(f"读取配置失败：{cfg_path}：{e}")
        if not isinstance(cfg, dict):
            sys.exit(f"配置应为 JSON 对象：{cfg_path}")
    elif cfg_env:
        sys.exit(f"AGENT_LEAD_CONFIG 指定的配置文件不存在：{cfg_path}")

    live_cli, live_model = detect_live_lead()
    lead_cfg = cfg.get("lead") if isinstance(cfg.get("lead"), dict) else {}
    cfg_lead_cli = (lead_cfg.get("cli") or "").strip()
    cfg_lead_model = (lead_cfg.get("model") or "").strip()
    lead_cli = (os.environ.get("LEAD_CLI") or live_cli or cfg_lead_cli).strip()
    if os.environ.get("LEAD_MODEL"):
        lead_model = os.environ["LEAD_MODEL"].strip()
    elif live_model:
        lead_model = live_model
    elif cfg_lead_model and (not lead_cli or not cfg_lead_cli or lead_cli == cfg_lead_cli):
        lead_model = cfg_lead_model
    else:
        lead_model = ""

    stage_key = {"侦察": "recon", "施工": "exec", "审查": "review", "评审": "design", "评估": "eval"}[stage]
    builtins = {
        "recon": {"cli": "codex", "model": "sol", "effort": "medium"},
        "exec": {"cli": "codex", "model": "sol", "effort": "medium"},
        "review": {"cli": "codex", "model": "astra", "effort": "high"},
        "design": {
            "cli": "agy",
            "model": "gemini-4-carbon-medium",
            "effort": "",
            "alt_when_same_cli_as_lead": {"cli": "codex", "model": "astra", "effort": "high"},
        },
        # 独立评估：和方案评审一样默认换模型族，避免同族自评。
        "eval": {
            "cli": "agy",
            "model": "gemini-4-carbon-medium",
            "effort": "",
            "alt_when_same_cli_as_lead": {"cli": "codex", "model": "astra", "effort": "high"},
        },
    }
    sc = dict(builtins[stage_key])
    user_stages = cfg.get("stages") if isinstance(cfg.get("stages"), dict) else {}
    if isinstance(user_stages.get(stage_key), dict):
        sc.update(user_stages[stage_key])

    alt = sc.get("alt_when_same_cli_as_lead")
    if isinstance(alt, dict) and lead_cli and lead_cli == sc.get("cli"):
        for k in ("cli", "model", "effort"):
            if k in alt:
                sc[k] = alt[k]

    def infer_cli(m, fallback):
        if not m or m == "default":
            return fallback
        if latest_codex_model(m) or m.startswith(("gpt-", "o1-", "o3-", "o4-")):
            return "codex"
        if m.startswith("gemini-"):
            return "agy"
        if m.startswith("claude-") or m in ("opus", "sonnet", "haiku"):
            return "claude"
        return fallback

    def resolve_model(cli, m):
        if not m or m == "default":
            return "default"
        if cli == "codex":
            return latest_codex_model(m) or m
        return m

    default_cli = (sc.get("cli") or "codex").strip()
    default_model = resolve_model(default_cli, (sc.get("model") or "default").strip())
    default_effort = (sc.get("effort") or "").strip()

    env_cli = (os.environ.get("CLI") or "").strip()
    env_model = (os.environ.get("MODEL") or "").strip()
    if env_cli and env_cli not in ("codex", "agy", "claude"):
        sys.exit(f"CLI 只能是 codex / agy / claude，收到「{env_cli}」")

    if prev_model and not env_cli and not env_model:
        backend = prev_backend or "codex"
        model = prev_model
        model_src = prev_src or "default"
    else:
        backend = env_cli or (infer_cli(env_model, default_cli) if env_model else default_cli)
        model = resolve_model(backend, env_model if env_model else default_model)
        if prev_src and not env_cli and not env_model:
            model_src = prev_src
        else:
            model_src = "default" if (backend == default_cli and model == default_model) else "override"

    if os.environ.get("EFFORT"):
        effort = os.environ["EFFORT"].strip()
    elif default_effort and backend == default_cli:
        effort = default_effort
    else:
        effort = "model" if backend == "agy" else "medium"

    timeout = str(os.environ.get("TIMEOUT") or cfg.get("timeout") or 1800)
    if not timeout.isdigit() or int(timeout) <= 0:
        sys.exit(f"TIMEOUT 应为正整数秒，收到「{timeout}」")

    out_model = "" if model == "default" else model
    print("\x1f".join([backend, out_model, model_src, effort, timeout, lead_cli, lead_model]))
    wdirs = cfg.get("writable_dirs") or []
    if isinstance(wdirs, list):
        for d in wdirs:
            if isinstance(d, str) and d.strip():
                print(os.path.expanduser(os.path.expandvars(d.strip())))


def headless_extract(backend, src, dst):
    """Write the report and print the session ID and warning, separated by US."""
    text = src.read_text(encoding="utf-8", errors="replace").strip()
    key = "response" if backend == "agy" else "result"
    d = None
    try:
        cand = json.loads(text)
        if isinstance(cand, dict):
            d = cand
        elif isinstance(cand, list):
            for item in reversed(cand):
                if isinstance(item, dict) and (d is None or key in item):
                    d = item
                    if key in item:
                        break
    except ValueError:
        for line in reversed(text.splitlines()):
            try:
                o = json.loads(line)
            except ValueError:
                continue
            if isinstance(o, dict) and (d is None or key in o):
                d = o
                if key in o:
                    break
    if d is None:
        dst.write_text("", encoding="utf-8")
        print(f"\x1f{backend} 输出不是合法 JSON（见 events.jsonl / stderr.log）")
        return
    resp = d.get(key) or ""
    if not isinstance(resp, str):
        resp = json.dumps(resp, ensure_ascii=False)
    dst.write_text(resp, encoding="utf-8")
    warn = []
    if backend == "agy":
        if d.get("status") != "SUCCESS":
            warn.append(f"agy 状态 {d.get('status')}")
        if d.get("denied_actions"):
            warn.append("被拒的工具调用：" + "、".join(a.get("display_name") or a.get("action") or "?" for a in d["denied_actions"]))
        sid = d.get("conversation_id") or ""
    else:
        if d.get("is_error") or (d.get("subtype") and d.get("subtype") != "success"):
            warn.append(f"claude 状态 {d.get('subtype') or 'error'}")
        sid = d.get("session_id") or ""
    if not resp.strip():
        warn.append(f"{backend} 没有产出回复正文")
    print(f"{sid}\x1f{'；'.join(warn)}")

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    git_guard = sub.add_parser("git-write-conflicts")
    git_guard.add_argument("brief")
    config = sub.add_parser("resolve-config")
    config.add_argument("stage", choices=("侦察", "施工", "审查", "评审", "评估"))
    config.add_argument("prev_backend", nargs="?", default="")
    config.add_argument("prev_model", nargs="?", default="")
    config.add_argument("prev_src", nargs="?", default="")
    extract = sub.add_parser("headless-extract")
    extract.add_argument("backend", choices=("agy", "claude"))
    extract.add_argument("src", type=Path)
    extract.add_argument("dst", type=Path)
    args = parser.parse_args()
    if args.command == "git-write-conflicts":
        git_write_conflicts(args.brief)
    elif args.command == "resolve-config":
        resolve_config(args.stage, args.prev_backend, args.prev_model, args.prev_src)
    else:
        headless_extract(args.backend, args.src, args.dst)


if __name__ == "__main__":
    main()
