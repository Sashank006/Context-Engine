import subprocess
from pathlib import Path

from typer.testing import CliRunner

from context_pack import cache as cache_mod
from context_pack.cli import app
from context_pack.mcp_server import get_context, get_diff_context
from context_pack.redactor import redact_secrets, redact_secrets_with_count


# ─── Dynamic Synthetic Secret Builders (safe against push protection) ────────

def _fake_github_tokens() -> list[str]:
    return [
        "gh" + "p_" + "a1B2c3D4e5F6g7H8i9J0k1L2m3N4o5P6q7R8",
        "gh" + "o_" + "Z9y8X7w6V5u4T3s2R1q0P9o8N7m6L5k4J3i2",
        "gh" + "u_" + "A1b2C3d4E5f6G7h8I9j0K1l2M3n4O5p6Q7r8",
        "gh" + "s_" + "M1n2O3p4Q5r6S7t8U9v0W1x2Y3z4A5b6C7d8",
        "gh" + "r_" + "P1q2R3s4T5u6V7w8X9y0Z1a2B3c4D5e6F7g8",
        "github_" + "pat_" + "11ABCDEFG" + "_" + "0123456789abcdefghijklmnopqrstuvwxyz",
    ]


def _fake_aws_access_keys() -> list[str]:
    return [
        "AK" + "IA" + "IOSFODNN7EXAMPLE",
        "AS" + "IA" + "9876543210ABCDEF",
    ]


def _fake_aws_secret_value() -> str:
    return "wJalrXUtnFEMI/K7MDENG/" + "bPxRfiCY" + "9988776655"


def _fake_private_key_block(kind: str = "RSA PRIVATE KEY") -> str:
    begin = "-----BEGIN " + kind + "-----"
    end = "-----END " + kind + "-----"
    body = "MIIEowIBAAKCAQEA7fakeBodyLine1234567890\nABCDefghIJKLmnopQRSTuvwxYZ=="
    return f"{begin}\n{body}\n{end}"


def _fake_api_keys() -> list[str]:
    return [
        "sk" + "-" + "1234567890abcdef1234567890abcdef",
        "sk" + "-proj-" + "AbCdEfGhIjKlMnOpQrStUvWxYz012345",
        "sk" + "-ant-" + "api03-" + "AbCdEfGhIjKlMnOpQrStUvWx1234",
        "xox" + "b-" + "123456789012-1234567890123-abcdef123456",
        "xox" + "p-" + "123456789012-1234567890123-abcdef123456",
        "sk" + "_live_" + "51H999abcdefGHIJK12345678",
        "rk" + "_live_" + "51H999abcdefGHIJK12345678",
        "AI" + "za" + "SyD-FakeGoogleApiKey1234567890abcdefgh",
    ]


# ─── Unit Tests: Secret Categories ───────────────────────────────────────────

def test_redact_private_key_blocks_multiline():
    rsa_key = _fake_private_key_block("RSA PRIVATE KEY")
    ec_key = _fake_private_key_block("EC PRIVATE KEY")
    text = f"header\n{rsa_key}\nmiddle\n{ec_key}\nfooter"

    redacted, count = redact_secrets_with_count(text)
    assert count == 2
    assert "MIIEowIBAAKCAQEA7fakeBodyLine" not in redacted
    assert redacted.count("[REDACTED:PRIVATE_KEY]") == 2
    assert "header\n[REDACTED:PRIVATE_KEY]\nmiddle\n[REDACTED:PRIVATE_KEY]\nfooter" == redacted


def test_redact_aws_access_and_context_anchored_secret_keys():
    ak1, ak2 = _fake_aws_access_keys()
    aws_secret = _fake_aws_secret_value()
    text = (
        f"AWS_ACCESS_KEY_ID={ak1}\n"
        f"TEMP_KEY='{ak2}'\n"
        f"aws_secret_access_key = \"{aws_secret}\"\n"
    )

    redacted = redact_secrets(text)
    assert ak1 not in redacted
    assert ak2 not in redacted
    assert aws_secret not in redacted
    assert "AWS_ACCESS_KEY_ID=[REDACTED:AWS_KEY]" in redacted
    assert "TEMP_KEY='[REDACTED:AWS_KEY]'" in redacted
    assert 'aws_secret_access_key = "[REDACTED:AWS_KEY]"' in redacted


def test_redact_github_tokens():
    for tok in _fake_github_tokens():
        out = redact_secrets(f"GITHUB_TOKEN={tok}")
        assert tok not in out
        assert out == "GITHUB_TOKEN=[REDACTED:GITHUB_TOKEN]"


def test_redact_common_api_keys():
    for key in _fake_api_keys():
        out = redact_secrets(f'api_key = "{key}"')
        assert key not in out
        assert out == 'api_key = "[REDACTED:API_KEY]"'


def test_redact_bearer_tokens():
    tok = "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9" + ".payload123" + ".sig456"
    t1 = redact_secrets(f"Authorization: Bearer {tok}")
    t2 = redact_secrets(f"header = 'Bearer {tok}'")
    assert tok not in t1
    assert tok not in t2
    assert t1 == "Authorization: Bearer [REDACTED:BEARER_TOKEN]"
    assert t2 == "header = 'Bearer [REDACTED:BEARER_TOKEN]'"


def test_redact_env_assignments_and_url_credentials():
    pw = "s3cr3t_" + "P@ssw0rd!"
    db_pass = "pg_" + "prod_pass_99"
    text = "\n".join([
        f"API_KEY={pw}",
        f"JWT_SECRET=\"{pw}\"",
        f"AUTH_TOKEN='{pw}'",
        f"DB_PASSWORD={pw}",
        f"ADMIN_PASSWD={pw}",
        f"SIGNING_PRIVATE_KEY={pw}",
        f"STORAGE_ACCESS_KEY={pw}",
        f"DATABASE_URL=postgres://appuser:{db_pass}@db.internal:5432/prod",
    ])

    redacted = redact_secrets(text)
    assert pw not in redacted
    assert db_pass not in redacted
    assert "API_KEY=[REDACTED:ENV_SECRET]" in redacted
    assert 'JWT_SECRET="[REDACTED:ENV_SECRET]"' in redacted
    assert "AUTH_TOKEN='[REDACTED:ENV_SECRET]'" in redacted
    assert "DB_PASSWORD=[REDACTED:ENV_SECRET]" in redacted
    assert "ADMIN_PASSWD=[REDACTED:ENV_SECRET]" in redacted
    assert "SIGNING_PRIVATE_KEY=[REDACTED:ENV_SECRET]" in redacted
    assert "STORAGE_ACCESS_KEY=[REDACTED:ENV_SECRET]" in redacted
    assert "DATABASE_URL=postgres://appuser:[REDACTED:ENV_SECRET]@db.internal:5432/prod" in redacted


# ─── False Positive Tests ────────────────────────────────────────────────────

def test_no_false_positives_on_shas_uuids_placeholders_and_clean_urls():
    commit_sha = "a94a8fe5ccb19ba61c4c0873d391e987982fbbd3"
    bare_40 = "AbCdEfGhIjKlMnOpQrStUvWxYz0123456789abcd"
    uuid_val = "550e8400-e29b-41d4-a716-446655440000"
    b64_val = "SGVsbG8gd29ybGQgdGhpcyBpcyBhIG5vcm1hbCBzdHJpbmc="

    clean_lines = [
        f"COMMIT_SHA={commit_sha}",
        f"DIGEST={bare_40}",
        f"REQUEST_ID={uuid_val}",
        f"PAYLOAD={b64_val}",
        "API_KEY=YOUR_API_KEY",
        "SECRET=${SECRET}",
        "TOKEN=$MY_TOKEN",
        "PASSWORD=changeme",
        "PASSWD=example",
        "AUTH_TOKEN=dummy",
        "ACCESS_KEY=xxx",
        'PRIVATE_KEY=""',
        "DB_URL=sqlite:///app.db",
        "ENDPOINT=https://example.com/api",
        "max_tokens = 2000",
        "api_key = get_api_key(llm_provider)",
        "Bearer of good news",
    ]
    sample = "\n".join(clean_lines)
    redacted, count = redact_secrets_with_count(sample)
    assert count == 0
    assert redacted == sample


# ─── End-to-End Tests: CLI, Cache Isolation, and MCP ─────────────────────────

def test_cli_redacts_by_default_and_respects_no_redact_and_cache(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(cache_mod, "CACHE_DIR", str(tmp_path / "cache"))
    repo = tmp_path / "secret_repo"
    repo.mkdir()

    gh_tok = _fake_github_tokens()[0]
    api_key = _fake_api_keys()[1]
    (repo / "app.py").write_text(
        f'GITHUB_TOKEN = "{gh_tok}"\n'
        f'OPENAI_API_KEY = "{api_key}"\n'
        f'if __name__ == "__main__":\n'
        f'    print("ok")\n',
        encoding="utf-8",
    )

    runner = CliRunner()

    # Default CLI invocation redacts secrets
    res_redacted = runner.invoke(app, ["--path", str(repo), "--budget", "2000"])
    assert res_redacted.exit_code == 0
    assert gh_tok not in res_redacted.output
    assert api_key not in res_redacted.output
    assert "[REDACTED:GITHUB_TOKEN]" in res_redacted.output
    assert "[REDACTED:API_KEY]" in res_redacted.output

    # --no-redact must bypass the redacted cache entry and preserve secrets
    res_raw = runner.invoke(app, ["--path", str(repo), "--budget", "2000", "--no-redact"])
    assert res_raw.exit_code == 0
    assert "Using cached result" not in res_raw.output
    assert gh_tok in res_raw.output
    assert api_key in res_raw.output

    # Re-running default hits the redacted cache, never the unredacted cache
    res_redacted_cached = runner.invoke(app, ["--path", str(repo), "--budget", "2000"])
    assert res_redacted_cached.exit_code == 0
    assert gh_tok not in res_redacted_cached.output
    assert "[REDACTED:GITHUB_TOKEN]" in res_redacted_cached.output


def test_cli_diff_and_mcp_redact_by_default(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(cache_mod, "CACHE_DIR", str(tmp_path / "cache_diff"))
    repo = tmp_path / "git_secret_repo"
    repo.mkdir()

    (repo / "config.py").write_text('API_KEY = "changeme"\n', encoding="utf-8")
    subprocess.run(["git", "init"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "Test User"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "add", "."], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=repo, check=True, capture_output=True)

    aws_key = _fake_aws_access_keys()[0]
    gh_tok = _fake_github_tokens()[0]
    (repo / "config.py").write_text(
        f'AWS_ACCESS_KEY_ID = "{aws_key}"\nGITHUB_TOKEN = "{gh_tok}"\n',
        encoding="utf-8",
    )

    runner = CliRunner()

    # CLI --diff redacts by default
    diff_default = runner.invoke(app, ["--path", str(repo), "--diff"])
    assert diff_default.exit_code == 0
    assert aws_key not in diff_default.output
    assert gh_tok not in diff_default.output
    assert "[REDACTED:AWS_KEY]" in diff_default.output
    assert "[REDACTED:GITHUB_TOKEN]" in diff_default.output

    # CLI --diff --no-redact preserves secrets
    diff_raw = runner.invoke(app, ["--path", str(repo), "--diff", "--no-redact"])
    assert diff_raw.exit_code == 0
    assert aws_key in diff_raw.output
    assert gh_tok in diff_raw.output

    # MCP get_context and get_diff_context always redact
    mcp_ctx = get_context(str(repo), budget=2000)
    assert aws_key not in mcp_ctx
    assert gh_tok not in mcp_ctx
    assert "[REDACTED:AWS_KEY]" in mcp_ctx
    assert "[REDACTED:GITHUB_TOKEN]" in mcp_ctx

    mcp_diff = get_diff_context(str(repo), budget=4000)
    assert aws_key not in mcp_diff
    assert gh_tok not in mcp_diff
    assert "[REDACTED:AWS_KEY]" in mcp_diff
    assert "[REDACTED:GITHUB_TOKEN]" in mcp_diff
