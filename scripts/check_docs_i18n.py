#!/usr/bin/env python3
"""Check bilingual repository documentation without modifying the worktree."""

import html
from html.parser import HTMLParser
import json
import os
from pathlib import Path
import re
import string
import subprocess
import sys
import tempfile
import unicodedata
from urllib.parse import unquote, urlsplit
import xml.etree.ElementTree as ET

ROOT = Path(__file__).resolve().parents[1]
ZH = Path("docs/zh")
SKILLS = ("agent-lead", "agent-memory", "agent-retro")
REQUIRED_PAIRS = {
    Path("README.md"): ZH / "README.md",
    Path("docs/setup.md"): ZH / "setup.md",
    Path("docs/layout.md"): ZH / "layout.md",
    Path("hooks/README.md"): ZH / "hooks/README.md",
    Path("global/AGENTS.example.md"): ZH / "global/AGENTS.example.md",
    Path("skills/agent-lead/DESIGN.md"): ZH / "skills/agent-lead/DESIGN.md",
    Path("skills/agent-memory/DESIGN.md"): ZH / "skills/agent-memory/DESIGN.md",
    Path("skills/agent-retro/DESIGN.md"): ZH / "skills/agent-retro/DESIGN.md",
    Path("skills/agent-retro/replays/README.md"): ZH / "skills/agent-retro/replays/README.md",
}
MONOLINGUAL = {
    Path("AGENTS.md"),
    Path("skills/agent-lead/SKILL.md"),
    Path("skills/agent-lead/references/brief-template.md"),
    Path("skills/agent-lead/references/design-review.md"),
    Path("skills/agent-lead/references/envelope.md"),
    Path("skills/agent-lead/references/report-code.md"),
    Path("skills/agent-lead/references/report-result.md"),
    Path("skills/agent-lead/references/review.md"),
    Path("skills/agent-memory/SKILL.md"),
    Path("skills/agent-memory/prompts/consolidate.md"),
    Path("skills/agent-memory/prompts/distill.md"),
    Path("skills/agent-memory/prompts/review.md"),
    Path("skills/agent-retro/SKILL.md"),
    Path("skills/agent-retro/ledger/changes.md"),
    Path("skills/agent-retro/ledger/tune-log.md"),
    Path("skills/agent-retro/references/tune.md"),
}
ENGLISH_SWITCH = r"^English \| \[中文\]\((.+)\)$"
FENCE = re.compile(r"^ {0,3}(`{3,}|~{3,})(.*)$")
INLINE_CODE = re.compile(r"(`+)(?!`).*?(?<!`)\1(?!`)", re.S)
DESTINATION = r"<([^>\n]*)>|((?:\\.|[^\s()\\]|\((?:\\.|[^()\\])*\))*)"
INLINE_LINK = re.compile(r"(?<!\\)\[(?:\\.|[^\[\]]|\[[^\]]*\])*\]\(\s*(?:" + DESTINATION
                         + r")(?:\s+(?:\"[^\"]*\"|'[^']*'|\([^)]*\)))?\s*\)")
# The outer link and its image overlap, so match at both opening brackets.
OVERLAPPING_LINK = re.compile(r"(?=" + INLINE_LINK.pattern + ")")
REFERENCE = re.compile(r"^ {0,3}\[[^\]\n]+\]:[ \t]*(?:\n[ \t]*)?(?:" + DESTINATION + r")", re.M)
ATX = re.compile(r"^ {0,3}#{1,6}[ \t]+(.*?)(?:[ \t]+#+[ \t]*)?$")
SETEXT = re.compile(r"^ {0,3}(?:=+|-+)[ \t]*$")


def mask(match):
    return "".join("\n" if char == "\n" else " " for char in match.group())


def markdown_body(source):
    """Mask frontmatter, comments, and fenced blocks while preserving line numbers."""
    source = re.sub(r"\A---\n.*?\n---[ \t]*(?=\n|$)", mask, source, flags=re.S)
    lines = []
    fence = ""
    for line in source.splitlines(keepends=True):
        marker = FENCE.match(line)
        if fence:
            if marker and marker[1].startswith(fence) and not marker[2].strip():
                fence = ""
        elif marker:
            fence = marker[1]
        else:
            lines.append(line)
            continue
        lines.append("\n" if line.endswith("\n") else "")
    return re.sub(r"<!--.*?-->", mask, "".join(lines), flags=re.S)


class Tags(HTMLParser):
    def __init__(self):
        super().__init__()
        self.links = []
        self.anchors = set()

    def handle_starttag(self, tag, attrs):
        for key, value in attrs:
            if value is None:
                continue
            if (tag, key) in {("a", "href"), ("img", "src")}:
                self.links.append((self.getpos()[0], value))
            if key == "id" or (tag, key) == ("a", "name"):
                self.anchors.add(value)


def headings(body, explicit):
    anchors = set(explicit)
    slugs = set()
    previous = ""
    for line in body.splitlines():
        heading = ATX.match(line)
        title = heading[1] if heading else previous if SETEXT.fullmatch(line) else ""
        previous = "" if heading or SETEXT.fullmatch(line) else line.strip()
        if not title:
            continue
        title = INLINE_LINK.sub(lambda match: match[0].split("](", 1)[0].lstrip("!["), title)
        title = html.unescape(re.sub(r"<[^>]+>", "", title)).strip().lower()
        title = re.sub(r"(?<!\w)(_+)(?=\w)(.+?)(?<=\w)\1(?!\w)", r"\2", title)
        slug = "".join(
            "-" if char.isspace() else char for char in title
            if char in "-_" or char.isspace() or unicodedata.category(char)[0] in "LMN"
        )
        unique = slug
        index = 1
        while unique in slugs:
            unique = f"{slug}-{index}"
            index += 1
        slugs.add(unique)
    return anchors | slugs


def local_target(source, url):
    url = re.sub(r"\\([" + re.escape(string.punctuation) + r"])", r"\1", url)
    if url.startswith("//"):
        return None
    parsed = urlsplit(url)
    if parsed.scheme or parsed.netloc:
        return None
    path = unquote(parsed.path)
    target = (ROOT / path.lstrip("/") if path.startswith("/") else ROOT / source.parent / path)
    if not path:
        target = ROOT / source
    return target.resolve(), unquote(parsed.fragment)


def repository_files():
    names = subprocess.check_output(
        ["git", "--no-optional-locks", "ls-files", "-z", "--cached", "--others", "--exclude-standard"],
        cwd=ROOT,
    )
    return {Path(os.fsdecode(name)) for name in names.split(b"\0") if name}


def check_markdown(files, errors):
    pairs = dict(REQUIRED_PAIRS)
    markdown = {path for path in files if path.suffix.lower() == ".md"}
    for path in sorted(markdown - MONOLINGUAL):
        if not path.is_relative_to(ZH):
            relative = path.relative_to("docs") if path.is_relative_to("docs") else path
            pairs.setdefault(path, ZH / relative)
    forbidden_mirrors = {ZH / path for path in MONOLINGUAL}
    for path in sorted(forbidden_mirrors):
        if path in files or (ROOT / path).exists() or (ROOT / path).is_symlink():
            errors.append(f"{path}: English-only document must not have a Chinese mirror")
    for path in sorted(markdown - forbidden_mirrors):
        if path.is_relative_to(ZH) and path not in pairs.values():
            errors.append(f"{path}: missing from the bilingual mapping")

    bodies = {}
    anchors = {}
    links = {}
    for path in sorted(markdown | MONOLINGUAL | pairs.keys() | set(pairs.values())):
        if not (ROOT / path).is_file():
            errors.append(f"{path}: missing Markdown file")
            continue
        try:
            source = (ROOT / path).read_text(encoding="utf-8")
        except (OSError, UnicodeError) as error:
            errors.append(f"{path}: {error}")
            continue
        bodies[path] = source
        body = markdown_body(source)
        if path in MONOLINGUAL and re.search(ENGLISH_SWITCH, body, re.M):
            errors.append(f"{path}: English-only document must not have a language switch")
        rendered = INLINE_CODE.sub(mask, body)
        tags = Tags()
        tags.feed(rendered)
        tags.close()
        anchors[path] = headings(body, tags.anchors)
        links[path] = tags.links + [
            (rendered.count("\n", 0, match.start()) + 1, html.unescape(match[1] or match[2] or ""))
            for pattern in (OVERLAPPING_LINK, REFERENCE) for match in pattern.finditer(rendered)
        ]

    for english, chinese in pairs.items():
        for source, target, banner in (
            (english, chinese, ENGLISH_SWITCH),
            (chinese, english, r"^\[English\]\((.+)\) \| 中文$"),
        ):
            if source not in bodies:
                continue
            line = re.search(banner, markdown_body(bodies[source]), re.M)
            try:
                destination = local_target(source, line[1].removeprefix("<").removesuffix(">")) if line else None
            except (OSError, ValueError):
                destination = None
            if destination != ((ROOT / target).resolve(), ""):
                errors.append(f"{source}: language switch must point to {target}")
            if source not in files:
                errors.append(f"{source}: bilingual file is absent from Git's file list (possibly ignored)")

    for source, destinations in links.items():
        for line, url in destinations:
            try:
                result = local_target(source, url)
                if result is None:
                    continue
                target, fragment = result
                relative = target.relative_to(ROOT)
                if not target.exists():
                    raise ValueError(f"target does not exist: {relative}")
                if fragment and target.is_dir() and (target / "README.md").is_file():
                    relative /= "README.md"
                if fragment and not valid_anchor(relative, fragment, anchors):
                    raise ValueError(f"anchor #{fragment} does not exist in {relative}")
            except (OSError, ValueError, SyntaxError) as error:
                errors.append(f"{source}:{line}: {url!r}: {error}")
    return bodies, len(pairs)


def valid_anchor(path, fragment, anchors):
    suffix = path.suffix.lower()
    if fragment in anchors.get(path, ()):
        return True
    if suffix == ".svg":
        return any(node.get("id") == fragment for node in ET.parse(ROOT / path).iter())
    if suffix in {".html", ".htm"}:
        tags = Tags()
        tags.feed((ROOT / path).read_text(encoding="utf-8"))
        tags.close()
        return fragment in tags.anchors
    lines = re.fullmatch(r"L([1-9][0-9]*)(?:-L([1-9][0-9]*))?", fragment)
    if lines and (ROOT / path).is_file():
        first = int(lines[1])
        last = int(lines[2] or lines[1])
        return first <= last <= len((ROOT / path).read_bytes().splitlines())
    return False


def has_description(frontmatter):
    fields = list(re.finditer(r"^description:[ \t]*(.*)$", frontmatter, re.M))
    if len(fields) != 1:
        return False
    field = fields[0]
    value = field[1].strip()
    if re.fullmatch(r"[|>](?:[+-][1-9]?|[1-9][+-]?)?(?:[ \t]+#.*)?", value):
        for line in frontmatter[field.end():].splitlines():
            if not line.strip():
                continue
            return line.startswith(" ")
        return False
    if re.fullmatch(r"""(?:"\s*"|'\s*')(?:[ \t]+#.*)?""", value):
        return False
    plain = re.split(r"\s+#", value, maxsplit=1)[0].casefold()
    return bool(plain and not plain.startswith("#") and plain not in {"null", "~"})


def check_protocol(bodies, errors):
    for name in SKILLS:
        path = Path("skills") / name / "SKILL.md"
        frontmatter = re.match(r"\A---\n(.*?)\n---(?:\n|$)", bodies.get(path, ""), re.S)
        if not frontmatter:
            errors.append(f"{path}: YAML frontmatter must start on line 1")
            continue
        name_fields = re.findall(r"^name:[ \t]*(.*)$", frontmatter[1], re.M)
        if name_fields != [name] or not has_description(frontmatter[1]):
            errors.append(f"{path}: expected name: {name} and a nonempty description")

    required = {
        "agent-lead/SKILL.md": (
            "结论|代码", "STAGE=侦察|施工|评审|评估", "STAGE=评审", "STAGE=评估", "低|中|高",
            "pass|partial|fail|stop", "brief|env|capability|right_stop",
            "scope|undecided|fact|external|conflict", "RESUME=", "TASK=", "REVIEW_BASE=",
            "ALLOW_UNSCORED=1", "ORIGIN=user", "ADD_DIRS", "CLI=", "MODEL=", "EFFORT=",
            "LEAD_CLI=", "LEAD_MODEL=",
        ),
        "agent-retro/SKILL.md": ("`DUE`", "`NOT_DUE`", "待验证", "METRICS_VERSION"),
        "agent-retro/references/tune.md": ("METRICS_VERSION",),
        "agent-retro/ledger/tune-log.md": ("METRICS_VERSION",),
        "agent-retro/ledger/changes.md": ("待验证",),
        "agent-memory/SKILL.md": ("[待核实]", "**Why:**", "**How to apply:**", "[DESIGN.md](DESIGN.md)"),
    }
    for filename in ("SKILL.md", "references/tune.md", "ledger/tune-log.md"):
        path = f"agent-retro/{filename}"
        required[path] += (
            "<year>-W<week> 评估",
            'Keep the literal Chinese suffix " 评估" — scripts/tune_due.py matches it.',
        )
    required["agent-lead/references/review.md"] = (
        "## Report",
        "Write the report in English by default, or match the repository or task language.",
    )
    for filename in ("report-code", "report-result", "design-review"):
        required[f"agent-lead/references/{filename}.md"] = (
            "## Report",
            "Write the report in the same language as the brief (e.g., Chinese if the brief is in Chinese, English if in English).",
        )
    for filename, literals in required.items():
        path = Path("skills") / filename
        for literal in literals:
            if literal not in bodies.get(path, ""):
                errors.append(f"{path}: missing protocol literal {literal!r}")


def check_examples(files, errors):
    guard = Path("hooks/guard_rules.example.json")
    retro = Path("skills/agent-retro/config.example.json")
    replays = Path("skills/agent-retro/replays/examples")
    r002 = replays / "R002-only-steps.json"
    required = {guard, retro, r002, replays / "R001-squash-merged.json"}
    required.update(Path("skills") / name / "config.example.json" for name in SKILLS)
    examples = required | {path for path in files if path.suffix == ".json"
                           and (path.name.endswith(".example.json") or "examples" in path.parts)}
    for path in sorted(examples):
        try:
            data = json.loads((ROOT / path).read_text(encoding="utf-8"), parse_constant=invalid_json_constant)
            if path == guard:
                for rule in data["rules"]:
                    re.compile(rule["pattern"])
                    if "# confirmed-by-user" not in rule["reason"]:
                        raise ValueError(f"{rule['id']}: missing # confirmed-by-user in reason")
                    if "# retro-selftest" not in rule["selftest"]:
                        raise ValueError(f"{rule['id']}: missing # retro-selftest in selftest")
                if not data["rules"]:
                    raise ValueError("expected example guard rules")
            elif path == retro:
                for pattern, _, tool in data["domains"]:
                    re.compile(pattern)
                    if tool is not None:
                        re.compile(tool)
                for key in ("entity_regex", "wrapper_regex", "user_corr", "user_obs", "empty_ok", "flow_skip"):
                    values = data[key]
                    for pattern in [values] if isinstance(values, str) else values:
                        re.compile(pattern)
                        if key in {"user_corr", "user_obs", "empty_ok", "flow_skip"}:
                            # scan.py inserts each supplemental pattern in a larger alternation.
                            re.compile(f"(?:builtin)|(?:{pattern})")
            elif path.is_relative_to(replays):
                for key in ("must_contain", "must_not_contain"):
                    for pattern in data[key]:
                        re.compile(pattern)
                if path == r002 and "kill -9" not in data["must_not_contain"]:
                    raise ValueError("missing kill -9 in must_not_contain")
        except (OSError, ValueError, KeyError, TypeError, re.error) as error:
            errors.append(f"{path}: {error}")
    return len(examples)


def invalid_json_constant(value):
    raise ValueError(f"invalid JSON constant {value}")


def check_diagrams(errors):
    generator = ROOT / "docs/gen_diagrams.py"
    with tempfile.TemporaryDirectory(prefix="rstack-docs-") as directory:
        result = subprocess.run(
            [sys.executable, "-B", str(generator), "--lang", "all", "--out", directory],
            cwd=ROOT, text=True, capture_output=True,
        )
        if result.returncode:
            errors.append(f"docs/gen_diagrams.py: {result.stderr.strip() or result.stdout.strip()}")
            return
        for language in (Path("."), Path("zh")):
            for name in ("overview", *SKILLS):
                relative = language / f"{name}.svg"
                path = ROOT / "docs" / relative
                try:
                    if path.read_bytes() != (Path(directory) / relative).read_bytes():
                        errors.append(f"docs/{relative}: differs from docs/gen_diagrams.py output")
                except OSError as error:
                    errors.append(f"docs/{relative}: {error.strerror}")


def main():
    errors = []
    try:
        files = repository_files()
        bodies, pairs = check_markdown(files, errors)
        check_protocol(bodies, errors)
        examples = check_examples(files, errors)
        check_diagrams(errors)
    except (OSError, subprocess.CalledProcessError) as error:
        errors.append(str(error))
    if errors:
        print("\n".join(errors), file=sys.stderr)
        return 1
    print(f"Docs i18n check passed ({pairs} pairs, {len(bodies)} Markdown files, 8 SVGs, {examples} JSON examples).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
