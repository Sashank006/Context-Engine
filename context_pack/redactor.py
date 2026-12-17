import re

# Order matters: multiline private keys and specific token prefixes run before
# generic .env/config assignments so typed placeholders are preserved accurately.

_PRIVATE_KEY_RE = re.compile(
    r"-----BEGIN ([A-Z0-9 ]*PRIVATE KEY)-----[\s\S]*?-----END \1-----",
    re.MULTILINE,
)

_AWS_ACCESS_KEY_RE = re.compile(r"\b((?:AKIA|ASIA)[0-9A-Z]{16})\b")

_AWS_SECRET_KEY_RE = re.compile(
    r"""(?i)(['"]?(?:aws_)?secret_access_key['"]?\s*[:=]\s*['"]?)([A-Za-z0-9/+=]{40})(['"]?)"""
)

_GITHUB_TOKEN_RE = re.compile(
    r"\b((?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9_]{20,}|github_pat_[A-Za-z0-9_]{20,})\b"
)

_API_KEY_RE = re.compile(
    r"\b("
    r"sk-ant-(?:api\d+-)?[A-Za-z0-9_-]{16,}"
    r"|sk-(?:proj-|svcacct-)?[A-Za-z0-9_-]{20,}"
    r"|xox[baprs]-[A-Za-z0-9-]{10,}"
    r"|(?:sk|rk)_(?:live|test)_[A-Za-z0-9]{16,}"
    r"|AIza[0-9A-Za-z_-]{30,}"
    r")\b"
)

_BEARER_TOKEN_RE = re.compile(
    r"(?i)((?:authorization\s*:\s*)?bearer\s+)([A-Za-z0-9._~+/=-]{8,})"
)

_URL_CREDENTIALS_RE = re.compile(
    r"([a-zA-Z][a-zA-Z0-9+.-]*://)([^\s:/@?#]+):([^\s/@?#]+)@"
)

_ENV_QUOTED_RE = re.compile(
    r"""(?<![A-Za-z0-9_])(['"]?[A-Za-z0-9_]*(?:API_KEY|SECRET_KEY|SECRET|AUTH_TOKEN|ACCESS_KEY|PRIVATE_KEY|PASSWORD|PASSWD|TOKEN)['"]?\s*[:=]\s*)(['"])([^'"\r\n]*)\2""",
    re.IGNORECASE,
)

_ENV_UNQUOTED_RE = re.compile(
    r"""(?<![A-Za-z0-9_])([A-Za-z0-9_]*(?:API_KEY|SECRET_KEY|SECRET|AUTH_TOKEN|ACCESS_KEY|PRIVATE_KEY|PASSWORD|PASSWD|TOKEN)\s*[:=]\s*)([^\s'"#\r\n,;{}()[\]]+)""",
    re.IGNORECASE,
)

_PLACEHOLDER_EXACT = {
    "",
    "changeme",
    "change_me",
    "change-me",
    "your_api_key",
    "your-api-key",
    "your_secret",
    "your-secret",
    "your_token",
    "your-token",
    "your_password",
    "your-password",
    "example",
    "dummy",
    "test",
    "placeholder",
    "redacted",
    "none",
    "null",
    "true",
    "false",
    "undefined",
    "...",
    "todo",
    "fixme",
}

_PLACEHOLDER_PREFIXES = ("your_", "your-", "example_", "dummy_", "<", "$", "[REDACTED:")


def _is_placeholder(value: str) -> bool:
    stripped = value.strip()
    lower = stripped.lower()
    if lower in _PLACEHOLDER_EXACT:
        return True
    if any(lower.startswith(p.lower()) for p in _PLACEHOLDER_PREFIXES):
        return True
    if re.fullmatch(r"x+", lower):
        return True
    if re.fullmatch(r"\*+", lower):
        return True
    if re.fullmatch(r"\d+", stripped):
        return True
    if stripped.startswith(("os.environ", "os.getenv", "process.env", "self.", "config.")):
        return True
    return False


def _is_probable_bearer_token(token: str) -> bool:
    if _is_placeholder(token):
        return False
    # Avoid matching plain English words like "credentials" or "information"
    has_digit_or_symbol = any(c.isdigit() or c in "._~+/=-" for c in token)
    has_mixed_case = any(c.isupper() for c in token) and any(c.islower() for c in token)
    return has_digit_or_symbol or has_mixed_case or len(token) >= 20


def redact_secrets_with_count(text: str) -> tuple[str, int]:
    """Redact common secrets from text, returning (redacted_text, replacement_count)."""
    if not text:
        return text, 0

    total = 0

    def _sub_fixed(pattern: re.Pattern[str], replacement: str, data: str) -> str:
        nonlocal total
        updated, count = pattern.subn(replacement, data)
        total += count
        return updated

    result = _sub_fixed(_PRIVATE_KEY_RE, "[REDACTED:PRIVATE_KEY]", text)
    result = _sub_fixed(_AWS_ACCESS_KEY_RE, "[REDACTED:AWS_KEY]", result)

    def _replace_aws_secret(match: re.Match[str]) -> str:
        nonlocal total
        prefix, val, suffix = match.group(1), match.group(2), match.group(3)
        if _is_placeholder(val):
            return match.group(0)
        total += 1
        return f"{prefix}[REDACTED:AWS_KEY]{suffix}"

    result = _AWS_SECRET_KEY_RE.sub(_replace_aws_secret, result)
    result = _sub_fixed(_GITHUB_TOKEN_RE, "[REDACTED:GITHUB_TOKEN]", result)
    result = _sub_fixed(_API_KEY_RE, "[REDACTED:API_KEY]", result)

    def _replace_bearer(match: re.Match[str]) -> str:
        nonlocal total
        prefix, token = match.group(1), match.group(2)
        if not _is_probable_bearer_token(token):
            return match.group(0)
        total += 1
        return f"{prefix}[REDACTED:BEARER_TOKEN]"

    result = _BEARER_TOKEN_RE.sub(_replace_bearer, result)

    def _replace_url_creds(match: re.Match[str]) -> str:
        nonlocal total
        scheme, user, password = match.group(1), match.group(2), match.group(3)
        if _is_placeholder(password):
            return match.group(0)
        total += 1
        return f"{scheme}{user}:[REDACTED:ENV_SECRET]@"

    result = _URL_CREDENTIALS_RE.sub(_replace_url_creds, result)

    def _replace_env_quoted(match: re.Match[str]) -> str:
        nonlocal total
        prefix, quote, val = match.group(1), match.group(2), match.group(3)
        if _is_placeholder(val):
            return match.group(0)
        total += 1
        return f"{prefix}{quote}[REDACTED:ENV_SECRET]{quote}"

    result = _ENV_QUOTED_RE.sub(_replace_env_quoted, result)

    def _replace_env_unquoted(match: re.Match[str]) -> str:
        nonlocal total
        prefix, val = match.group(1), match.group(2)
        trailing = result[match.end():].lstrip(" \t")
        if trailing.startswith(("(", "[")):
            return match.group(0)
        if _is_placeholder(val):
            return match.group(0)
        total += 1
        return f"{prefix}[REDACTED:ENV_SECRET]"

    result = _ENV_UNQUOTED_RE.sub(_replace_env_unquoted, result)

    return result, total


def redact_secrets(text: str) -> str:
    """Replace sensitive credentials and tokens in text with typed placeholders."""
    redacted, _ = redact_secrets_with_count(text)
    return redacted
