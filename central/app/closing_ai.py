"""Run monthly analysis against a local model using aggregate figures."""
import json
import logging
import os
from typing import Literal
from urllib.error import URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

from pydantic import BaseModel, ConfigDict, Field

from .closing import available_stores
from .db import first, run, transaction
from .events import canonical

LOG = logging.getLogger(__name__)
ANALYSIS_LOCK = "facetech:monthly-analysis"
LOCAL_HOSTS = {"127.0.0.1", "::1", "localhost", "ollama"}

TOPICS = {
    "traffic": "人流與鏡頭覆蓋",
    "sales": "營業額",
    "returns": "退款與退貨",
    "staffing": "員工打卡",
}


class MonthlyPriorities(BaseModel):
    model_config = ConfigDict(extra="forbid")

    priorities: list[Literal["traffic", "sales", "returns", "staffing"]] = Field(min_length=1, max_length=4)


def analysis_figures(facts):
    currency = facts["currency"]
    sales = {row["date"]: row["net_minor"].get(currency, 0) for row in facts["days"]}
    high = max(sales.values(), default=0)
    keys = ("cash", "payment_count", "refund_count", "return_count", "returned_units",
            "staff_count", "check_in_count")
    traffic = {key: value for key, value in facts["traffic"].items() if key != "observed_periods"}
    return {**{key: facts[key] for key in keys}, "traffic": traffic, "store_currency": currency,
            "peak_sales_days": [day for day, amount in sales.items() if high > 0 and amount == high]}


def describe_figures(figures, priorities):
    traffic = figures["traffic"]
    covered = traffic["covered_device_minutes"]
    expected = traffic["expected_device_minutes"]
    coverage = f"有效鏡頭覆蓋 {covered / expected:.1%}。" if expected else "缺少可用的鏡頭覆蓋資料。"
    limited = not expected or covered < expected

    peak_days = figures["peak_sales_days"]
    sales = f"錄得 {figures['payment_count']:,} 張付款小票。"
    if peak_days:
        ties = f"等 {len(peak_days)} 天並列" if len(peak_days) > 1 else ""
        sales += f"{figures['store_currency']} 淨營業額最高日為 {peak_days[0]}{ties}。"
    else:
        sales += f"{figures['store_currency']} 未有淨營業額為正數的日期。"

    def observed(key):
        value = traffic.get("display_" + key, traffic[key] if covered and (traffic[key] or not limited) else None)
        return f"{value:,} 人次" if value is not None else "未有資料"

    observations = {
        "traffic": f"本期已記錄入店 {observed('in')}、離店 {observed('out')}。{coverage}",
        "sales": sales,
        "returns": (f"錄得 {figures['refund_count']:,} 張退款單、{figures['return_count']:,} 張退貨單，"
                    f"人工申報退貨 {figures['returned_units']:,} 件。"),
        "staffing": f"共有 {figures['staff_count']:,} 名員工打卡，累計 {figures['check_in_count']:,} 人次。",
    }
    actions = {
        "traffic": ("先核對營業時段的鏡頭覆蓋和同步狀態，再解讀人流波動。" if limited
                    else "結合每日人流紀錄檢視繁忙日的人手分配。"),
        "sales": ("查看淨營業額最高日的收銀明細與活動紀錄。" if peak_days
                  else "檢查收銀資料的同步與退款入帳情況。"),
        "returns": "按原付款小票核對退款金額和實際退回件數。",
        "staffing": "用打卡紀錄比對值班表，補核可能遺漏的打卡。",
    }
    order = list(dict.fromkeys([*priorities, *TOPICS]))
    focus = "、".join(TOPICS[key] for key in order[:2])
    return {"summary": f"本期優先檢視{focus}。",
            "observations": [observations[key] for key in order],
            "actions": [actions[key] for key in order[:2]]}


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class LocalAnalysis:
    def __init__(self, base_url, model, token=None):
        url = urlsplit(base_url)
        if (url.scheme != "http" or url.hostname not in LOCAL_HOSTS or url.username is not None
                or url.password is not None or url.path not in {"", "/"} or url.query or url.fragment):
            raise ValueError("FT_LOCAL_AI_URL must name a loopback or private Ollama service.")
        self.url = base_url.rstrip("/") + "/v1/chat/completions"
        self.model = model
        self.headers = {"Content-Type": "application/json"}
        if token:
            self.headers["Authorization"] = f"Bearer {token}"
        self.http = build_opener(ProxyHandler({}), NoRedirect())

    @classmethod
    def from_env(cls):
        return cls(os.getenv("FT_LOCAL_AI_URL", "http://127.0.0.1:11434"),
                   os.getenv("FT_LOCAL_AI_MODEL", "qwen2.5:0.5b"),
                   os.getenv("FT_LOCAL_AI_KEY"))

    def generate(self, report):
        figures = analysis_figures(report["facts"])
        context = {"start": report["period_start"].isoformat(), "end_exclusive": report["period_end"].isoformat(),
                   "phase": report["phase"], "figures": figures}
        prompt = (
            "Rank two areas the store manager should check first, based on the given figures. "
            "The allowed areas are traffic (camera coverage and footfall), sales (net sales), "
            "returns (refunds and returned items), and staffing (check-in records). "
            "Missing or incomplete data matters. Return only JSON with priorities in rank order."
        )
        payload = {
            "model": self.model, "temperature": 0, "max_tokens": 96, "stream": False,
            "messages": [{"role": "system", "content": prompt},
                         {"role": "user", "content": canonical(context)}],
            "response_format": {"type": "json_schema", "json_schema": {
                "name": "monthly_priorities", "schema": MonthlyPriorities.model_json_schema()
            }},
        }
        request = Request(self.url, data=canonical(payload).encode("utf-8"),
                          headers=self.headers, method="POST")
        try:
            with self.http.open(request, timeout=45) as response:
                content = json.loads(response.read(65_536))["choices"][0]["message"]["content"]
            ranked = MonthlyPriorities.model_validate_json(content).priorities
        except (URLError, OSError, ValueError, KeyError, IndexError, TypeError) as exc:
            raise RuntimeError("Local model did not return usable priorities.") from exc
        return describe_figures(figures, ranked)


def next_monthly_report(app, store_id):
    with transaction(app, "ft_summary_worker", store_id=store_id) as db:
        return first(db, """SELECT r.id, r.phase, r.period_start, r.period_end, r.facts
            FROM operating_reports r
            LEFT JOIN operating_report_insights a ON a.report_id = r.id AND a.store_id = r.store_id
            LEFT JOIN operating_analysis_retry t ON t.report_id = r.id AND t.store_id = r.store_id
            WHERE r.store_id = :store AND r.cadence = 'monthly' AND a.report_id IS NULL
              AND (t.retry_after IS NULL OR t.retry_after <= now())
            ORDER BY r.period_start DESC, (r.phase = 'final') DESC LIMIT 1""", store=store_id)


def schedule_retry(app, store_id, report_id):
    with transaction(app, "ft_summary_worker", store_id=store_id) as db:
        run(db, """INSERT INTO operating_analysis_retry (store_id, report_id, attempts, retry_after)
            VALUES (:store, :report, 1, now() + interval '30 seconds')
            ON CONFLICT (report_id) DO UPDATE SET
                attempts = least(100, operating_analysis_retry.attempts + 1),
                retry_after = now() + least(900, 30 * power(2, least(5, operating_analysis_retry.attempts)))
                    * interval '1 second'""", store=store_id, report=report_id)


def analyse_next(app, model):
    """Hold a connection-level lock during inference, without a long-running SQL transaction."""
    engine = app.state.engine.execution_options(isolation_level="AUTOCOMMIT")
    with engine.connect() as connection:
        acquired = run(connection, "SELECT pg_try_advisory_lock(hashtextextended(:name, 0))",
                       name=ANALYSIS_LOCK).scalar_one()
        if not acquired:
            return False
        try:
            for store in available_stores(app):
                report = next_monthly_report(app, store.id)
                if not report:
                    continue
                try:
                    insight = model.generate(report)
                except RuntimeError:
                    schedule_retry(app, store.id, report["id"])
                    LOG.info("A monthly analysis is waiting for the local model.")
                    return False
                with transaction(app, "ft_summary_worker", store_id=store.id) as db:
                    run(db, """INSERT INTO operating_report_insights (store_id, report_id, model, analysis)
                        VALUES (:store, :report, :model, CAST(:analysis AS jsonb))
                        ON CONFLICT DO NOTHING""", store=store.id, report=report["id"],
                        model=model.model, analysis=canonical(insight))
                return True
            return False
        finally:
            if not connection.invalidated:
                run(connection, "SELECT pg_advisory_unlock(hashtextextended(:name, 0))", name=ANALYSIS_LOCK)
