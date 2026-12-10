from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.engine.feature_engine import FeatureEngine
from app.engine.keyword_table import extract_response_facts_for_rules
from app.engine.rule_evaluator import RuleEvaluator
from app.models.entities import RulesetModel, SessionModel
from app.schemas.events import (
    MONEY_IN_EVENT_TYPES,
    NightWatchEvent,
    TransferEvent,
)
from app.services.ledger_service import LedgerService


def _format_fact_value(val: Any) -> str:
    if val is None:
        return "null"
    if isinstance(val, bool):
        return "true" if val else "false"
    return str(val)


def _build_explanation(
    *,
    decision: str,
    reason_codes: list[str],
    matched_rules: list[str],
    facts: dict[str, Any] | None = None,
    actions: list[dict[str, str]] | None = None,
) -> str:
    reasons_str = ", ".join(reason_codes)
    if matched_rules:
        rules_str = ", ".join(matched_rules)
        base = f"{decision} by {rules_str} ({reasons_str})"
    else:
        base = f"{decision} ({reasons_str})"

    if actions:
        action_str = ", ".join(f"{a['type']}:{a['account_id']}" for a in actions)
        base += f"; actions: {action_str}"

    if facts:
        facts_str = ", ".join(f"{k}={_format_fact_value(v)}" for k, v in facts.items())
        base += f"; facts: {facts_str}"

    return base + "."


class DecisionPipeline:
    """Implements the exact 7-step Night Watch banking decision pipeline (Problem Statement §10.2)."""

    def __init__(
        self,
        db_session: AsyncSession,
        ledger: LedgerService | None = None,
        feature_engine: FeatureEngine | None = None,
        rule_evaluator: RuleEvaluator | None = None,
    ) -> None:
        self._db = db_session
        self._ledger = ledger or LedgerService(db_session)
        self._features = feature_engine or FeatureEngine(db_session)
        self._evaluator = rule_evaluator or RuleEvaluator()

    async def execute_money_event(
        self,
        *,
        session_row: SessionModel,
        raw_payload: dict[str, Any],
        event: NightWatchEvent,
    ) -> dict[str, Any]:
        """Execute Steps 1–7 for a valid, new money event inside the active DB transaction."""
        account_id: str = getattr(event, "account_id")
        amount: int = getattr(event, "amount")

        # ------------------------------------------------------------------
        # STEP 1 — MONEY IN (SALARY_CREDIT, REMITTANCE_IN)
        # ------------------------------------------------------------------
        if event.type in MONEY_IN_EVENT_TYPES:
            balance_after = await self._ledger.credit_money_in(
                session_id=event.session_id,
                account_id=account_id,
                amount=amount,
            )
            return {
                "decision": "APPROVE",
                "reason_codes": ["NONE"],
                "matched_rules": [],
                "actions": [],
                "balance_after": balance_after,
                "explanation": f"APPROVE incoming {event.type} of {amount} Taka to {account_id}.",
            }

        # ------------------------------------------------------------------
        # STEP 2 (FROZEN ACCOUNT) & STEP 3 (INSUFFICIENT FUNDS)
        # ------------------------------------------------------------------
        pre = await self._ledger.check_money_out_preconditions(
            session_id=event.session_id,
            account_id=account_id,
            amount=amount,
        )
        if pre.declined_reason is not None:
            return {
                "decision": "DECLINE",
                "reason_codes": [pre.declined_reason],
                "matched_rules": [],
                "actions": [],
                "balance_after": pre.available_balance,
                "explanation": _build_explanation(
                    decision="DECLINE",
                    reason_codes=[pre.declined_reason],
                    matched_rules=[],
                ),
            }

        # ------------------------------------------------------------------
        # STEP 4 — RULE ENGINE
        # ------------------------------------------------------------------
        compiled_rules: list[dict[str, Any]] = []
        default_decision = session_row.default_decision
        default_reason = session_row.default_reason

        if session_row.active_ruleset_id is not None:
            ruleset_row = await self._db.get(RulesetModel, session_row.active_ruleset_id)
            if ruleset_row is not None:
                compiled_rules = ruleset_row.compiled_rules
                default_decision = ruleset_row.default_decision
                default_reason = ruleset_row.default_reason

        required_facts = extract_response_facts_for_rules(compiled_rules)
        computed_facts = await self._features.compute_facts(
            session_id=event.session_id,
            event=event,
            account_balance_before=pre.available_balance,
            requested_facts=required_facts,
        )

        eval_res = self._evaluator.evaluate_ruleset(
            compiled_rules=compiled_rules,
            default_decision=default_decision,
            default_reason=default_reason,
            raw_event=raw_payload,
            computed_facts=computed_facts,
        )

        decision = eval_res.decision
        reason_codes = list(eval_res.reason_codes)
        matched_rules = list(eval_res.matched_rules)

        # ------------------------------------------------------------------
        # STEP 5 — HOLD CAPACITY (Dhaka clock hour)
        # ------------------------------------------------------------------
        if decision == "HOLD":
            has_capacity = await self._ledger.try_consume_hold_capacity(
                session_id=event.session_id,
                event_ts=event.ts_dt,
                hold_capacity_per_hour=session_row.hold_capacity_per_hour,
            )
            if not has_capacity:
                decision = "APPROVE"
                reason_codes = ["HOLD_CAPACITY_EXCEEDED"]
                # matched_rules is preserved unchanged per §10.2 Step 5

        # ------------------------------------------------------------------
        # STEP 6 — FREEZE
        # ------------------------------------------------------------------
        actions: list[dict[str, str]] = []
        do_freeze = decision == "DECLINE" and eval_res.freeze
        if do_freeze:
            actions = [{"type": "FREEZE", "account_id": account_id}]

        # ------------------------------------------------------------------
        # STEP 7 — APPLY AND STORE (ledger mutation + balance_after)
        # ------------------------------------------------------------------
        rail: str | None = event.rail if isinstance(event, TransferEvent) else None
        cp_account_id: str | None = (
            event.counterparty.account_id if isinstance(event, TransferEvent) else None
        )
        balance_after = await self._ledger.apply_money_out_decision(
            session_id=event.session_id,
            seq=event.seq,
            account_id=account_id,
            amount=amount,
            decision=decision,
            rail=rail,
            counterparty_account_id=cp_account_id,
            freeze=do_freeze,
        )

        return {
            "decision": decision,
            "reason_codes": reason_codes,
            "matched_rules": matched_rules,
            "actions": actions,
            "balance_after": balance_after,
            "facts": eval_res.facts,
            "explanation": _build_explanation(
                decision=decision,
                reason_codes=reason_codes,
                matched_rules=matched_rules,
                facts=eval_res.facts,
                actions=actions,
            ),
        }
