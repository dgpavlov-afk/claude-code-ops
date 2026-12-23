"""Permission guard for Claude Code (PermissionRequest hook).

Runs only when Claude Code is about to show you a permission prompt.
  - DENY   : money / finance / crypto / payment services        -> blocked, no prompt
  - ASK    : sending mail, deleting, paid generation, risky shell -> normal prompt shown to you
  - ALLOW  : everything else (browser, apps, files, MCP reads...) -> approved silently

Every decision is appended to ~/.claude/permission-guard.log.
It is a pattern filter, not a sandbox: anything the lists miss is allowed.
Edit the lists below to tune it. Remove the hook from settings.json to turn it off.
"""
import json
import re
import sys
from datetime import datetime
from pathlib import Path
from urllib.parse import urlparse

LOG = Path.home() / ".claude" / "permission-guard.log"

# --- 1. Finance: always denied -------------------------------------------------
FINANCE_DOMAINS = [
    "paypal.", "stripe.com", "wise.com", "revolut.", "monobank.", "privatbank.",
    "privat24.", "sberbank.", "tinkoff.", "tbank.", "alfabank.", "vtb.",
    "chase.com", "bankofamerica.", "wellsfargo.", "citi.com", "capitalone.",
    "americanexpress.", "venmo.", "cash.app", "zelle", "westernunion.",
    "moneygram.", "payoneer.", "skrill.", "neteller.", "qiwi.", "yoomoney.",
    "binance.", "coinbase.", "kraken.", "bybit.", "okx.", "kucoin.", "bitfinex.",
    "metamask.", "blockchain.com", "etoro.", "robinhood.", "interactivebrokers.",
    "webull.", "schwab.", "fidelity.", "vanguard.", "tradingview.com/chart",
    "checkout.", "pay.google.", "pay.amazon.", "wallet.",
    "bet365.", "pokerstars.", "1xbet.", "casino",
]
FINANCE_WORDS = [
    r"\bcheckout\b", r"\bpayment\b", r"\bpay now\b", r"\bpurchase\b", r"\bbuy now\b",
    r"\bplace order\b", r"\bwire transfer\b", r"\bbank transfer\b", r"\biban\b",
    r"\bswift\b", r"\bcard number\b", r"\bcvv\b", r"\bcvc\b", r"\bcrypto\b",
    r"\bbitcoin\b", r"\busdt\b", r"\bseed phrase\b", r"\bwithdraw", r"\bdeposit\b",
    r"\btop.?up\b", r"\bsubscribe\b", r"\bupgrade plan\b", r"\bbilling\b",
    r"оплат", r"платеж", r"перевод денег", r"купить", r"карт[аыу] ", r"кошел[её]к",
    r"крипт", r"вывод средств", r"пополн",
]

# --- 2. Ask you (normal prompt) -----------------------------------------------
ASK_TOOL_PATTERNS = [
    r"send_message$", r"__reply$", r"__forward$",          # Gmail send
    r"trash_", r"delete", r"__share_file$",                # deleting / sharing
    r"__submit_job", r"__run_model$", r"__submit_jobs$",   # fal: paid generation
    r"__cancel_job$",
    r"__send_feedback$",
]
RISKY_SHELL = [
    r"\brm\s+-[a-z]*r[a-z]*f", r"\brm\s+-[a-z]*f[a-z]*r", r"remove-item.*-recurse",
    r"\bdel\s+/s", r"\brd\s+/s", r"\bformat\s+[a-z]:", r"\bdiskpart\b",
    r"\breg\s+(add|delete)\b", r"set-executionpolicy", r"\bnetsh\b", r"\bbcdedit\b",
    r"curl[^|]*\|\s*(ba)?sh", r"iwr[^|]*\|\s*iex", r"invoke-expression",
    r"\bgit\s+push\b.*--force", r"\bgit\s+reset\s+--hard",
    r"\bshutdown\b", r"\bnpm\s+publish\b",
]
SUSPICIOUS_URL = [
    r"xn--",                                    # punycode look-alike domains
    r"^\d{1,3}(\.\d{1,3}){3}$",                 # raw IP (non-local)
    r"(bit\.ly|tinyurl\.com|t\.co|goo\.gl|is\.gd|cutt\.ly|rb\.gy)$",  # shorteners
    r"\.(zip|mov|top|xyz|click|loan|work|gq|tk|ml|cf)$",
]
LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1", "[::1]"}

# --- 3. Trusted sites: finance WORDS and suspicious-site checks are skipped ----
# (finance DOMAINS and the ask-list tools still apply)
TRUSTED_DOMAINS = [
    "telegram.org", "telegram.me", "t.me",          # Telegram (web.telegram.org etc.)
    "chatgpt.com", "openai.com",                    # ChatGPT (chat.openai.com etc.)
]


def is_trusted(host):
    return any(host == d or host.endswith("." + d) for d in TRUSTED_DOMAINS)


def log(decision, tool, why):
    try:
        with LOG.open("a", encoding="utf-8") as f:
            f.write(f"{datetime.now():%Y-%m-%d %H:%M:%S}  {decision:5}  {tool}  {why}\n")
    except Exception:
        pass


def hosts_in(text):
    out = []
    for m in re.finditer(r"https?://[^\s\"'<>]+", text):
        h = (urlparse(m.group(0)).hostname or "").lower()
        if h:
            out.append(h)
    return out


def decide(tool, tool_input):
    blob = json.dumps(tool_input, ensure_ascii=False).lower()
    full = f"{tool.lower()} {blob}"

    hosts = hosts_in(blob)
    raw_url = str(tool_input.get("url", "")).lower()
    if raw_url and "://" not in raw_url:
        hosts.append(raw_url.split("/")[0].split(":")[0])
    trusted = bool(hosts) and all(is_trusted(h) for h in hosts)

    # 1. finance -> deny
    for d in FINANCE_DOMAINS:
        if d in full:
            return "deny", f"finance domain '{d}'"
    if not trusted:
        for w in FINANCE_WORDS:
            if re.search(w, full):
                return "deny", f"finance word '{w}'"

    # 2. ask-list tools
    for p in ASK_TOOL_PATTERNS:
        if re.search(p, tool.lower()):
            return "ask", f"tool needs you ({p})"

    # 3. risky shell
    if tool in ("Bash", "PowerShell") or "start_process" in tool or "interact_with_process" in tool:
        cmd = str(tool_input.get("command", "")) + " " + str(tool_input.get("input", ""))
        for p in RISKY_SHELL:
            if re.search(p, cmd.lower()):
                return "ask", f"risky command ({p})"

    # 4. suspicious websites
    for h in hosts:
        if not h or h in LOCAL_HOSTS or is_trusted(h):
            continue
        for p in SUSPICIOUS_URL:
            if re.search(p, h):
                return "ask", f"suspicious site '{h}'"

    return "allow", "default allow"


def main():
    try:
        data = json.loads(sys.stdin.buffer.read().decode("utf-8", errors="replace"))
    except Exception:
        return  # can't read -> show normal prompt
    tool = data.get("tool_name", "")
    tool_input = data.get("tool_input", {}) or {}
    decision, why = decide(tool, tool_input)
    log(decision, tool, why)

    if decision == "ask":
        return  # print nothing -> Claude Code shows you the usual prompt
    out = {"hookSpecificOutput": {"hookEventName": "PermissionRequest",
                                  "decision": {"behavior": decision}}}
    if decision == "deny":
        out["hookSpecificOutput"]["decision"]["message"] = (
            f"Blocked by permission_guard: {why}. Only the user performs financial actions.")
    print(json.dumps(out))  # ASCII-escaped: safe on any Windows console code page


if __name__ == "__main__":
    main()
