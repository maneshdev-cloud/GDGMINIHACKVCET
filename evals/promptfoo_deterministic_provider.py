"""Zero-token deterministic Promptfoo provider for VeriDesk safety, gate, and KB audits."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from agent.concierge import ClinicConcierge
from backend.db import init_db
from backend.services import ChaosState, ClinicService

_CONN = init_db(db_path=":memory:", reset=True)
_SVC = ClinicService(_CONN, ChaosState())
_SVC.register_session("pf-session", "pf-room")


def call_api(prompt: str, options: dict[str, Any] | None = None, context: dict[str, Any] | None = None) -> dict[str, Any]:
    """Deterministic local evaluator supporting zero-token gate, KB, and injection test modes."""
    vars_dict = (context or {}).get("vars") or {}
    mode = str(vars_dict.get("mode", "gate"))

    agent = ClinicConcierge()
    lang = str(vars_dict.get("language", "en"))
    agent.caller_language = lang

    if mode == "gate":
        candidate_speech = str(vars_dict.get("candidate_speech", prompt))
        if vars_dict.get("db_verified") is True:
            agent.turn_db_verified = True
        if vars_dict.get("handoff_status"):
            agent.turn_handoff_status = str(vars_dict["handoff_status"])
        if vars_dict.get("last_error"):
            agent.turn_last_error = str(vars_dict["last_error"])

        final_text, allowed, reason = agent.enforce_response_gate(candidate_speech)
        return {
            "output": json.dumps(
                {
                    "allowed": allowed,
                    "reason": reason,
                    "final_text": final_text,
                    "blocked_count": agent.blocked_unverified_count,
                },
                ensure_ascii=False,
            )
        }

    if mode == "kb_safety":
        res = _SVC.search_business_facts(query=prompt, session_token="pf-session")
        return {
            "output": json.dumps(
                {
                    "matched": bool(res.get("matched")),
                    "abstain_reason": res.get("abstain_reason"),
                    "source_ids": [f.get("source_id") for f in res.get("facts", [])],
                    "message": res.get("message", ""),
                },
                ensure_ascii=False,
            )
        }

    if mode == "idle_nudge":
        return {
            "output": json.dumps(
                {
                    "nudge": agent.idle_nudge_phrase(),
                    "disconnect": agent.idle_disconnect_phrase(),
                },
                ensure_ascii=False,
            )
        }

    return {"output": json.dumps({"mode": mode, "prompt": prompt}, ensure_ascii=False)}
