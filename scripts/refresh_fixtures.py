"""Save a page's HTML as a sanitized test fixture stripped of personal data and secrets.

Usage:
    python scripts/refresh_fixtures.py --input raw_page.html --output tests/fixtures/sanitized.html
"""
from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))

from showwatch.redact import redact_html  # noqa: E402

# 1. Cookies (JS assignments, HTTP headers, meta set-cookie, JSON cookie fields)
_JS_COOKIE_ASSIGN = re.compile(
    r"""(\bdocument\.cookie\s*=\s*)(["']).*?\2""",
    re.IGNORECASE | re.DOTALL,
)
_META_SET_COOKIE = re.compile(
    r"""(<meta\b[^>]*?http-equiv\s*=\s*["']set-cookie["'][^>]*?\bcontent\s*=\s*)(["']).*?\2""",
    re.IGNORECASE | re.DOTALL,
)
_HEADER_COOKIE = re.compile(
    r"""(?im)^(\s*(?:Set-Cookie|Cookie)\s*:\s*).+$""",
)
_JSON_COOKIE_KV = re.compile(
    r"""(["'](?:cookies?|set_cookie|cf_clearance|__cf_bm|_bms_session|session_cookie)["']\s*:\s*)(["']).*?\2""",
    re.IGNORECASE | re.DOTALL,
)

# 2. Bearers, JWTs, API keys, tokens, and URL query-string secrets
_BEARER_RE = re.compile(
    r"""\b(Bearer\s+)[A-Za-z0-9._~+/=-]{8,}""",
    re.IGNORECASE,
)
_JWT_RE = re.compile(
    r"""\beyJ[A-Za-z0-9_-]{8,}\.eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\b""",
)
_QUERY_SECRET_RE = re.compile(
    r"""(?i)((?:\?|&amp;|&)(?:api[_-]?key|access[_-]?token|refresh[_-]?token|auth[_-]?token|id[_-]?token|csrf[_-]?token|session[_-]?token|bot[_-]?token|token|secret|client[_-]?secret|sig(?:nature)?|auth|phone|mobile|email|upi(?:_id)?|vpa)=)([^&#"'\s<>]+)""",
)
_JSON_SECRET_KV = re.compile(
    r"""(["'](?:access[_-]?token|refresh[_-]?token|auth[_-]?token|id[_-]?token|csrf[_-]?token|session[_-]?token|bot[_-]?token|api[_-]?key|apikey|client[_-]?secret|authorization|secret|password|passwd|pwd|token)["']\s*:\s*)(["']).*?\2""",
    re.IGNORECASE | re.DOTALL,
)

# 3. UPI deep links and UPI VPAs
_UPI_URI_RE = re.compile(r"""upi://pay\?[^\s"'<>]+""", re.IGNORECASE)
_UPI_VPA_RE = re.compile(
    r"""\b[A-Za-z0-9._+-]{2,}@(?:okhdfcbank|oksbi|okicici|okaxis|ybl|ibl|axl|paytm|apl|upi|sbi|hdfcbank|icici|axisbank|kotak|indus|federal|barodampay|fbl|pnb|cnrb|boi|indianbank|jio|airtel|freecharge|slice|jupiteraxis|naviaxis)\b""",
    re.IGNORECASE,
)
_JSON_UPI_KV = re.compile(
    r"""(["'](?:upi[_-]?id|vpa|payerVpa|payeeVpa)["']\s*:\s*)(["']).*?\2""",
    re.IGNORECASE | re.DOTALL,
)

# 4. Emails (including mailto:)
_MAILTO_RE = re.compile(r"""mailto:[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}""", re.IGNORECASE)
_EMAIL_RE = re.compile(r"""\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b""")

# 5. Phone numbers (tel: links, +country-code numbers, and 10-digit Indian mobile numbers)
_TEL_LINK_RE = re.compile(r"""tel:[+\d\s().-]{7,22}""", re.IGNORECASE)
_INTL_PHONE_RE = re.compile(
    r"""(?<!\w)\+\d{1,3}[\s.-]?\(?\d{2,5}\)?[\s.-]?\d{3,5}[\s.-]?\d{4,5}\b""",
)
_IN_MOBILE_RE = re.compile(
    r"""(?<![A-Za-z0-9])(?:0[\s.-]?)?[6-9]\d{4}[\s.-]?\d{5}(?![A-Za-z0-9])""",
)

# 6. Personal profile fields in embedded JSON & header greetings
_JSON_PII_KV = re.compile(
    r"""(["'](?:user[_-]?name|full[_-]?name|first[_-]?name|last[_-]?name|customer[_-]?name|member[_-]?id|user[_-]?id|mobile(?:No|Number)?|phone(?:No|Number)?|email(?:Id|Address)?|ip[_-]?address|client[_-]?ip)["']\s*:\s*)(["']).*?\2""",
    re.IGNORECASE | re.DOTALL,
)
_HI_GREETING_RE = re.compile(r"""(\bHi,\s+)[A-Z][A-Za-z .'-]{1,30}(?=\s*(?:<|$|\r|\n))""")


def sanitize_fixture_html(html: str) -> str:
    """Strip cookies, tokens, API keys, UPI IDs, phone numbers, emails, and PII from HTML."""
    out = redact_html(html)

    # Cookies
    out = _JS_COOKIE_ASSIGN.sub(r'\1"[REDACTED-COOKIE]"', out)
    out = _META_SET_COOKIE.sub(r'\1"[REDACTED-COOKIE]"', out)
    out = _HEADER_COOKIE.sub(r"\1[REDACTED-COOKIE]", out)
    out = _JSON_COOKIE_KV.sub(r'\1"[REDACTED-COOKIE]"', out)

    # Tokens, JWTs, Bearers, query secrets
    out = _QUERY_SECRET_RE.sub(r"\1[REDACTED]", out)
    out = _BEARER_RE.sub(r"\1[REDACTED-TOKEN]", out)
    out = _JWT_RE.sub("[REDACTED-JWT]", out)
    out = _JSON_SECRET_KV.sub(r'\1"[REDACTED-TOKEN]"', out)

    # UPI URIs and VPAs (before generic email matching)
    out = _UPI_URI_RE.sub("upi://pay?[REDACTED-UPI]", out)
    out = _JSON_UPI_KV.sub(r'\1"[REDACTED-UPI]"', out)
    out = _UPI_VPA_RE.sub("[REDACTED-UPI]", out)

    # Emails
    out = _MAILTO_RE.sub("mailto:[REDACTED-EMAIL]", out)
    out = _EMAIL_RE.sub("[REDACTED-EMAIL]", out)

    # Phone numbers
    out = _TEL_LINK_RE.sub("tel:[REDACTED-PHONE]", out)
    out = _INTL_PHONE_RE.sub("[REDACTED-PHONE]", out)
    out = _IN_MOBILE_RE.sub("[REDACTED-PHONE]", out)

    # Embedded profile PII & user greeting
    out = _JSON_PII_KV.sub(r'\1"[REDACTED]"', out)
    out = _HI_GREETING_RE.sub(r"\1[REDACTED-USER]", out)

    return out


def sanitize_file(input_path: Path, output_path: Path) -> Path:
    """Read raw HTML from `input_path`, sanitize it, and write to `output_path`."""
    raw_html = Path(input_path).read_text(encoding="utf-8", errors="replace")
    cleaned = sanitize_fixture_html(raw_html)
    banner = "<!-- SANITIZED FIXTURE: personal data & secrets stripped by scripts/refresh_fixtures.py -->\n"
    if "SANITIZED FIXTURE" not in cleaned[:300]:
        cleaned = banner + cleaned
    out_p = Path(output_path)
    out_p.parent.mkdir(parents=True, exist_ok=True)
    out_p.write_text(cleaned, encoding="utf-8")
    return out_p


def build_arg_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        description="Save an HTML page as a sanitized fixture with cookies, tokens, phones, emails, and PII stripped."
    )
    p.add_argument("--input", "-i", type=Path, required=True, help="Path to raw input HTML file.")
    p.add_argument("--output", "-o", type=Path, required=True, help="Destination fixture HTML path.")
    return p


def main(argv: list[str] | None = None) -> int:
    parser = build_arg_parser()
    args = parser.parse_args(argv)
    if not args.input.is_file():
        print(f"Input file not found: {args.input}", file=sys.stderr)
        return 1
    saved = sanitize_file(args.input, args.output)
    print(f"Saved sanitized fixture to {saved} ({saved.stat().st_size} bytes)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
