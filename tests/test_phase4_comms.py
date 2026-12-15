import json
from unittest.mock import MagicMock, patch

from core import outcome
from plugins.email_manager import (
    PLUGIN as EMAIL_PLUGIN,
)
from plugins.email_manager import (
    email_list,
    email_read,
    email_send,
)
from plugins.email_manager import (
    run as email_run,
)


def _parse_res(raw: str) -> dict:
    nr = outcome.normalize_result(raw, "action")
    return {
        "status": nr.status,
        "success": nr.success,
        "raw": raw,
    }


def test_email_manager_declaration_and_gating():
    assert EMAIL_PLUGIN["name"] == "email_manager"
    props = EMAIL_PLUGIN["parameters"]["properties"]
    assert "to" in props
    assert "subject" in props
    assert "body" in props
    assert "confirmed" in props

    # email_send unconfirmed must ask for confirmation
    res_ask = email_send("recipient@example.com", "Project Status", "Everything is on schedule.", confirmed=False)
    assert "status=ask" in res_ask or "Are you sure" in res_ask

    # email_list unconfigured returns clean outcome failure (never raises)
    res_list = email_list()
    assert _parse_res(res_list)["status"] in ("failed", "done")

    # email_read missing msg_id
    res_read = email_read("")
    assert _parse_res(res_read)["status"] == "failed"

    # dispatcher test
    res_disp = email_run({"action": "unknown_action_xyz"})
    assert _parse_res(res_disp)["status"] == "failed"
