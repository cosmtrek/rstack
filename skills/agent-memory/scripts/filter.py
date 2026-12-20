"""Strip credentials before inference and recheck model output before publication."""
import collections
import math
import re
from urllib.parse import unquote_plus


REDACTED = "[REDACTED]"
GENERIC_FIELDS = {"key", "code", "session"}
NAMED = (
    r"(?:sk-[\w-]{16,}|gh[pousr]_[\w]{20,}|github_pat_[\w]{16,}|"
    r"(?:AKIA|ASIA)[A-Z0-9]{16}|xox[abposr]-[\w-]{10,}|AIza[\w-]{35}|"
    r"glpat-[\w-]{16,}|gloas-[\w-]{16,}|(?:npm|pypi|hf|sbp|dop_v1)_[\w-]{20,}|"
    r"eyJ[\w-]+\.eyJ[\w-]+\.[\w-]+)"
)
PRIVATE_KEY = re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----.*?(?:-----END [A-Z0-9 ]*PRIVATE KEY-----|\Z)", re.S)
PREFIX = re.compile(r"(?<![\w-])" + NAMED + r"(?![\w-])")
USERINFO = re.compile(r"(?i)([a-z][a-z0-9+.-]*://)[^\s/?#@]+:[^\s/?#@]*@")
SENSITIVE = re.compile(
    r"(?i)(?:pass(?:word|wd)?|pwd|(?:[\w-]*[_-])?(?:secret|token|password|credential|signature)|"
    r"(?:access|refresh|id|auth|api|session|security)token|clientsecret|"
    r"api[_-]?key|secret[_-]?key|access[_-]?key(?:[_-]?id)?|authorization|cookie|"
    r"sig|key|session(?:id)?|auth|code)"
)
QUERY = re.compile(r"([?&#])([^\s=?&#]+)=([^&#\s<>\"']*)")
HEADER_NAME = r"(?:(?:proxy-)?authorization|(?:set-)?cookie|x-api-key|api-key)"
HEADER = re.compile(r"(?im)^([ \t]*" + HEADER_NAME
                    + r")[ \t]*:(?![ \t]*\[REDACTED\])[ \t]*(?:\r?\n[ \t]+)?[^\r\n]+"
                    r"(?:\r?\n[ \t]+[^\r\n]+)*")
QUOTED_HEADER = re.compile(
    r"""(?ix)(?P<quote>["'])(?P<name>""" + HEADER_NAME + r""")[ \t]*:[ \t]*"""
    r"""(?:\\.|(?!(?P=quote))[^\r\n])*(?P=quote)"""
)
HEADER_FIELD = re.compile(
    r"""(?ix)(?P<label>["']""" + HEADER_NAME + r"""["'][ \t]*:[ \t]*)(?P<quote>["'])"""
    r"""(?:\\.|(?!(?P=quote))[^\r\n])*(?P=quote)"""
)
HEADER_TOKEN = r"""(?:"(?:\\.|[^"\\\r\n])*"|'(?:\\.|[^'\\\r\n])*'|(?:\\[^\r\n]|[!#$%&*+./0-9:<=>?@A-Z^_`a-z{|}~-])+)"""
# A cookie value may be empty ("theme=;"), so the token is optional and later pairs still match.
COOKIE_PAIR = r"[A-Za-z0-9_.!#$%&*+^\x60|~-]+[ \t]*=[ \t]*(?:" + HEADER_TOKEN + r")?"
INLINE_COOKIE = re.compile(
    r"(?i)(?<![A-Za-z0-9_-])((?:set-)?cookie)[ \t]*:[ \t]*"
    r"(?:" + COOKIE_PAIR + r"(?:[ \t]*;[ \t]*(?:\r?\n[ \t]+)?(?:" + COOKIE_PAIR
    + r"|secure\b|httponly\b))*|(?!(?:[a-z][a-z0-9+.-]*://))" + HEADER_TOKEN + r")"
)
INLINE_AUTH = re.compile(
    r"(?i)(?<![A-Za-z0-9_-])((?:proxy-)?authorization|x-api-key|api-key)[ \t]*:[ \t]*"
    r"(?:(?:digest|signature|aws4-hmac-sha256|googlelogin)[ \t]+" + COOKIE_PAIR
    + r"(?:[ \t]*,[ \t]*" + COOKIE_PAIR + r")*"
    r"|(?:(?:bearer|basic|negotiate|ntlm|token|oauth|apikey|dpop|hmac)[ \t]+)?" + HEADER_TOKEN + r")"
)
ASSIGN = re.compile(
    r"""(?ix)(?<![\w-])(["']?[\w-]*(?:PASSWORD|PASSWD|SECRET(?:[_-]?KEY)?|TOKEN(?:[_-]VALUE)?|API[_-]?KEY|ACCESS[_-]?KEY(?:[_-]?ID)?|PRIVATE[_-]?KEY)["']?\s*(?:=|:)\s*)"""
    r"""(?!\[REDACTED\])(?:"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'|(?:\\.|[^\\\s,;}\]&])+)"""
)
PLAIN = re.compile(r"""(?i)((?:密码|口令|令牌)\s*(?:是|为|：|:|=)\s*|\b(?:password|passphrase|token)\s+is\s+)(?!\[REDACTED\])[^\s，。；,;]+""")
ADDRESS = re.compile(r"(?i)[\w.+%-]+@[a-z0-9][a-z0-9.-]*\.[a-z]{2,}")
URL = re.compile(r"(?i)[a-z][a-z0-9+.-]*://[^\s<>\"'`]+")
HOSTNAME = r"(?<![\w.-])(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}(?![\w.-])"
COORDINATE = re.compile(URL.pattern + "|" + ADDRESS.pattern.removeprefix("(?i)") + "|" + HOSTNAME)
LONG = re.compile(r"(?<![A-Za-z0-9_+=-])[A-Za-z0-9_+=-]{24,}(?![A-Za-z0-9_+=-])")
BASE64 = re.compile(r"(?<![A-Za-z0-9_+/=-])[A-Za-z0-9+/]{24,}={0,2}(?![A-Za-z0-9_+/=-])")
UUID = re.compile(r"(?i)[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}")
RUN_COMPONENT = re.compile(r"[0-9]{8}-[0-9]{6}-(?:codex|agy)-[a-z0-9-]+")


def entropy(value):
    return -sum((n / len(value)) * math.log2(n / len(value))
                for n in collections.Counter(value).values())


def obscure(match):
    value = match[0]
    classes = sum(bool(re.search(pattern, value)) for pattern in (r"[a-z]", r"[A-Z]", r"[0-9]", r"[_+=/-]"))
    if UUID.fullmatch(value) or RUN_COMPONENT.fullmatch(value):
        return value
    if re.fullmatch(r"(?i)[0-9a-f]{32,}", value) or (classes >= 2 and entropy(value) >= 3.8):
        return REDACTED
    return value


def opaque(text):
    def slash_base64(match):
        value = match[0]
        mixed = re.search(r"[A-Z].*[A-Z]", value) and re.search(r"[0-9]", value)
        if "/" in value and ("+" in value or value.endswith("=") or mixed):
            return obscure(match)
        return value
    return LONG.sub(obscure, BASE64.sub(slash_base64, text))


def scrub(text):
    text = PRIVATE_KEY.sub(REDACTED, text)
    text = USERINFO.sub(r"\g<1>" + REDACTED + "@", text)
    text = QUERY.sub(lambda m: m[1] + m[2] + "=" + REDACTED
                     if SENSITIVE.fullmatch(unquote_plus(m[2])) else m[0], text)
    text = HEADER_FIELD.sub(r"\g<label>\g<quote>" + REDACTED + r"\g<quote>", text)
    text = QUOTED_HEADER.sub(r"\g<quote>\g<name>: " + REDACTED + r"\g<quote>", text)
    # Whole header lines go first so nothing after a partial inline match survives.
    text = HEADER.sub(r"\1: " + REDACTED, text)
    text = INLINE_COOKIE.sub(r"\1: " + REDACTED, text)
    text = INLINE_AUTH.sub(r"\1: " + REDACTED, text)
    text = ASSIGN.sub(r"\1" + REDACTED, text)
    text = PLAIN.sub(r"\1" + REDACTED, text)
    text = PREFIX.sub(REDACTED, text)
    # The hostname and account portion are environment coordinates. Entropy
    # checks still apply to opaque components of URL paths, queries and fragments.
    def url(match):
        scheme, rest = match[0].split("://", 1)
        split = re.search(r"[/?#]", rest)
        if not split:
            return match[0]
        return scheme + "://" + rest[:split.start()] + opaque(rest[split.start():])

    parts = []
    start = 0
    for match in COORDINATE.finditer(text):
        parts.append(opaque(text[start:match.start()]))
        parts.append(url(match) if "://" in match[0] else match[0])
        start = match.end()
    parts.append(opaque(text[start:]))
    return "".join(parts)


# Preserve only exact hexadecimal identifiers in these structured fields.
def clean_field(key, value):
    lengths = {"old_hash": {64}, "repo_head": {40, 64}}
    if key in lengths and isinstance(value, str) and len(value) in lengths[key] and re.fullmatch(r"[0-9a-f]+", value):
        return value
    if key.lower() not in GENERIC_FIELDS and SENSITIVE.fullmatch(key) and value:
        return REDACTED
    return clean(value)


def clean(value):
    if isinstance(value, str):
        return scrub(value)
    if isinstance(value, list):
        return [clean(item) for item in value]
    if isinstance(value, dict):
        return {scrub(key): clean_field(key, item)
                for key, item in value.items()}
    return value
