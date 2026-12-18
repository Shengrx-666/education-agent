"""One durable, fail-closed CNY allowance shared by all subprocesses of one V2 generation task."""
from contextlib import closing
from decimal import Decimal, InvalidOperation, ROUND_CEILING
import json
from pathlib import Path
import sqlite3
from urllib.parse import urlsplit

from profiling.api_client import model_config


MICROS = 1_000_000
EXHAUSTED = "GENERATION_BUDGET_EXHAUSTED"
UNKNOWN = "GENERATION_COST_UNKNOWN"
NO_PRICE = "GENERATION_PRICE_UNCONFIGURED"
# Peak, uncached CNY per million tokens. See https://api-docs.deepseek.com/zh-cn/quick_start/pricing/
_DEEPSEEK = {"deepseek-flash": (2, 8), "deepseek-v4-flash": (2, 8), "deepseek-v4-pro": (9, 27)}


class BudgetError(ValueError):
    """Only stable, non-sensitive codes may be returned to the teacher."""


def allowance(amount):
    """Match PostgreSQL numeric(14,6) exactly; do not round an approval upwards."""
    try:
        value = Decimal(str(amount)) * MICROS
        if value.is_finite() and 1 <= value < 10**14 and value == int(value):
            return int(value)
    except (InvalidOperation, ValueError):
        pass
    raise BudgetError("INVALID_GENERATION_BUDGET")


def tariff(settings):
    """Freeze endpoint and both generation/review model rates at authorization."""
    endpoint = settings.get("ZZZ_BASE_URL", "").rstrip("/") + "/chat/completions"
    url = urlsplit(endpoint)
    if url.scheme != "https" or not url.hostname or url.username or url.password or url.query or url.fragment:
        raise BudgetError(NO_PRICE)
    defaults = _DEEPSEEK if url.netloc.lower() == "api.deepseek.com" else {}
    config = model_config(settings, generation=True)
    rates = {}
    try:
        custom = json.loads(settings.get("ZZZ_GENERATION_CNY_PER_MILLION") or "{}", parse_float=Decimal)
        if not isinstance(custom, dict):
            raise BudgetError(NO_PRICE)
        for model in {config["model"], *config["stage_models"].values()}:
            pair = custom.get(model, defaults.get(model))
            if not model or not isinstance(pair, (tuple, list)) or len(pair) != 2:
                raise BudgetError(NO_PRICE)
            prices = [Decimal(str(x)) for x in pair]
            if any(not p.is_finite() or not 0 < p < MICROS for p in prices):
                raise BudgetError(NO_PRICE)
            rates[model] = [str(p) for p in prices]
    except (ValueError, InvalidOperation):
        raise BudgetError(NO_PRICE) from None
    return endpoint, rates


def _cost(rates, prompt, completion):
    # A quoted unit of CNY / million tokens is also micro-CNY / token.
    return int((prompt * Decimal(rates[0]) + completion * Decimal(rates[1])).to_integral_value(
        rounding=ROUND_CEILING))


class GenerationBudget:
    def __init__(self, path):
        self.path = Path(path).resolve()

    @classmethod
    def create(cls, path, amount, pricing):
        limit = allowance(amount)
        endpoint, rates = pricing
        path = Path(path)
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        # An existing or interrupted task must never start again with an empty ledger.
        path.touch(mode=0o600, exist_ok=False)
        ledger = cls(path)
        with closing(ledger._connect()) as db, db:
            db.execute("""CREATE TABLE allowance (
                ceiling INTEGER, spent INTEGER, pending INTEGER, error TEXT, endpoint TEXT, rates TEXT
            )""")
            db.execute("INSERT INTO allowance VALUES (?,0,0,NULL,?,?)", (limit, endpoint, json.dumps(rates)))
        return ledger

    def _connect(self):
        return sqlite3.connect(self.path.as_uri() + "?mode=rw", uri=True, timeout=10)

    def state(self):
        with closing(self._connect()) as db:
            spent, pending, error = db.execute("SELECT spent,pending,error FROM allowance").fetchone()
        return Decimal(spent + pending) / MICROS, UNKNOWN if pending else error

    def _reserve(self, url, payload):
        with closing(self._connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            limit, spent, pending, error, endpoint, catalog = db.execute("SELECT * FROM allowance").fetchone()
            if error or pending:
                raise BudgetError(error or UNKNOWN)
            rates = json.loads(catalog).get(payload["model"])
            if not rates or url != endpoint:
                error = NO_PRICE
            else:
                # Plain text chat only. UTF-8 bytes + framing allowance bound the prompt
                # before dispatch. Completion tokens include any billed reasoning tokens.
                messages = payload["messages"]
                tokens = len(json.dumps(messages, ensure_ascii=False).encode("utf-8")) + 256 * (1 + len(messages))
                output = payload.get("max_completion_tokens", payload.get("max_tokens"))
                if type(output) is not int or output <= 0:
                    raise BudgetError(UNKNOWN)
                reservation = _cost(rates, tokens, output)
                if spent + reservation > limit:
                    error = EXHAUSTED
                else:
                    db.execute("UPDATE allowance SET pending=?", (reservation,))
                    return rates, tokens, output
            db.execute("UPDATE allowance SET error=?", (error,))
        raise BudgetError(error)

    def wrap(self, transport):
        def bounded(url, key, payload, timeout):
            rates, max_input, max_output = self._reserve(url, payload)
            if payload.get("stream"):
                payload = dict(payload, stream_options={"include_usage": True})
            # If a timeout, process kill, malformed stream or incomplete usage occurs,
            # the committed reservation remains. No later item/retry can send again.
            try:
                response = transport(url, key, payload, timeout)
            except Exception:
                raise BudgetError(UNKNOWN) from None
            usage = response.get("usage") if isinstance(response, dict) else None
            prompt = usage.get("prompt_tokens") if isinstance(usage, dict) else None
            output = usage.get("completion_tokens") if isinstance(usage, dict) else None
            if (type(prompt) is not int or type(output) is not int
                    or not 0 < prompt <= max_input or not 0 <= output <= max_output):
                raise BudgetError(UNKNOWN)
            amount = _cost(rates, prompt, output)
            with closing(self._connect()) as db, db:
                updated = db.execute("""UPDATE allowance SET spent=spent+?, pending=0
                    WHERE pending>0 AND pending>=? AND spent+?<=ceiling""", (amount, amount, amount))
                if updated.rowcount != 1:
                    raise BudgetError(UNKNOWN)
            return response
        return bounded
