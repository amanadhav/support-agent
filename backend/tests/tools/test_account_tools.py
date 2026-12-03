"""get_subscription and get_contract_status across the demo customers."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import pytest

from app.tools import facts

from .support import CUSTOMER_IDS, NOW, Harness


def day(offset: int) -> str:
    return (NOW + timedelta(days=offset)).date().isoformat()


SUBSCRIPTIONS: dict[str, dict[str, Any]] = {
    "cus_alice": {
        "tier": "enterprise",
        "status": "active",
        "seats": 240,
        "seat_limit": None,
        "billing_cycle": "annual",
        "unit_price_usd": None,
        "price_basis": "custom annual contract",
        "renewal_date": day(150),
    },
    "cus_bob": {
        "tier": "pro",
        "status": "active",
        "seats": 12,
        "seat_limit": 100,
        "billing_cycle": "monthly",
        "unit_price_usd": 49.0,
        "price_basis": "per seat per month",
        "renewal_date": day(27),
    },
    "cus_carol": {
        "tier": "free",
        "status": "trial_expired",
        "seats": 1,
        "seat_limit": 3,
        "billing_cycle": None,
        "unit_price_usd": 0.0,
        "price_basis": "free",
        "renewal_date": None,
    },
    "cus_dan": {
        "tier": "pro",
        "status": "past_due",
        "seats": 5,
        "seat_limit": 100,
        "billing_cycle": "monthly",
        "unit_price_usd": 49.0,
        "price_basis": "per seat per month",
        "renewal_date": day(-9),
    },
    "cus_erin": {
        "tier": "enterprise",
        "status": "active",
        "seats": 85,
        "seat_limit": None,
        "billing_cycle": "annual",
        "unit_price_usd": None,
        "price_basis": "custom annual contract",
        "renewal_date": day(60),
    },
    "cus_frank": {
        "tier": "pro",
        "status": "active",
        "seats": 8,
        "seat_limit": 100,
        "billing_cycle": "annual",
        "unit_price_usd": 490.0,
        "price_basis": "per seat per year",
        "renewal_date": day(320),
    },
}

CONTRACTS: dict[str, dict[str, Any]] = {
    "cus_alice": {
        "contract_type": "enterprise",
        "status": "active",
        "term_months": 36,
        "start_date": day(150 - 3 * 365),
        "end_date": day(150),
        "auto_renew": True,
        "notice_period_days": 90,
        "in_renewal_window": False,
        "sla_tier": "enterprise",
    },
    "cus_bob": {
        "contract_type": "monthly",
        "status": "active",
        "term_months": 1,
        "start_date": day(-273),
        "end_date": day(27),
        "auto_renew": True,
        "notice_period_days": 0,
        "in_renewal_window": False,
        "sla_tier": "standard",
    },
    "cus_carol": {
        "contract_type": "none",
        "status": "none",
        "term_months": None,
        "start_date": None,
        "end_date": None,
        "auto_renew": False,
        "notice_period_days": 0,
        "in_renewal_window": False,
        "sla_tier": "none",
    },
    "cus_dan": {
        "contract_type": "monthly",
        "status": "past_due",
        "term_months": 1,
        "start_date": day(-219),
        "end_date": day(-9),
        "auto_renew": True,
        "notice_period_days": 0,
        "in_renewal_window": False,
        "sla_tier": "standard",
    },
    "cus_erin": {
        "contract_type": "enterprise",
        "status": "active",
        "term_months": 12,
        "start_date": day(60 - 365),
        "end_date": day(60),
        "auto_renew": True,
        "notice_period_days": 90,
        "in_renewal_window": True,
        "sla_tier": "enterprise",
    },
    "cus_frank": {
        "contract_type": "annual",
        "status": "active",
        "term_months": 12,
        "start_date": day(-45),
        "end_date": day(320),
        "auto_renew": True,
        "notice_period_days": 0,
        "in_renewal_window": False,
        "sla_tier": "standard",
    },
}


def subset(data: dict[str, Any], keys: dict[str, Any]) -> dict[str, Any]:
    return {key: data[key] for key in keys}


@pytest.mark.parametrize("customer_id", CUSTOMER_IDS)
async def test_subscription_reports_plan_and_status(h: Harness, customer_id: str) -> None:
    await h.verify(customer_id)

    result = await h.call("get_subscription", {"customer_id": customer_id})

    expected = SUBSCRIPTIONS[customer_id]
    assert result.status == "ok" and result.attempts == 1
    assert result.data["customer_id"] == customer_id
    assert subset(result.data, expected) == expected
    assert h.progress.messages[-1] == "Fetching plan and billing history"
    # Fills the status on the session customer and mirrors it on the result.
    assert h.session.customer.subscription_status == expected["status"]
    assert h.session.customer.contract_status is None
    assert result.customer == h.session.customer


@pytest.mark.parametrize("customer_id", CUSTOMER_IDS)
async def test_contract_reports_terms_and_status(h: Harness, customer_id: str) -> None:
    await h.verify(customer_id)

    result = await h.call("get_contract_status", {"customer_id": customer_id})

    expected = CONTRACTS[customer_id]
    assert result.status == "ok"
    assert subset(result.data, expected) == expected
    assert h.progress.messages[-1] == "Checking contract terms"
    assert h.session.customer.contract_status == expected["status"]
    assert h.session.customer.subscription_status is None
    assert result.customer == h.session.customer


async def test_a_repeated_lookup_reports_no_new_side_effect(h: Harness) -> None:
    await h.verify("cus_bob")
    first = await h.call("get_subscription", {"customer_id": "cus_bob"})
    second = await h.call("get_subscription", {"customer_id": "cus_bob"})

    assert first.customer is not None and second.customer is None
    assert second.data == first.data


async def test_recent_charges_are_newest_first_and_flag_the_duplicate(h: Harness) -> None:
    await h.verify("cus_bob")
    result = await h.call("get_subscription", {"customer_id": "cus_bob"})

    assert result.data["recent_charges"] == [
        {
            "charge_id": "ch_80011",
            "amount_usd": 588.0,
            "date": day(-3),
            "status": "paid",
            "description": "Pro monthly, 12 seats",
        },
        {
            "charge_id": "ch_80012",
            "amount_usd": 588.0,
            "date": day(-3),
            "status": "paid",
            "description": "Pro monthly, 12 seats (duplicate of ch_80011)",
            "duplicate_of": "ch_80011",
        },
        {
            "charge_id": "ch_79644",
            "amount_usd": 588.0,
            "date": day(-33),
            "status": "paid",
            "description": "Pro monthly, 12 seats",
        },
    ]


async def test_frank_sees_his_annual_charge(h: Harness) -> None:
    await h.verify("cus_frank")
    result = await h.call("get_subscription", {"customer_id": "cus_frank"})
    (charge,) = result.data["recent_charges"]
    assert (charge["charge_id"], charge["amount_usd"], charge["date"]) == (
        "ch_70455",
        3920.0,
        day(-45),
    )


async def test_trial_details_say_whether_the_extension_is_available(h: Harness) -> None:
    await h.verify("cus_carol")
    carol = (await h.call("get_subscription", {"customer_id": "cus_carol"})).data["trial"]
    assert carol == {
        "status": "expired",
        "started_on": day(-20),
        "ends_on": day(-6),
        "extension_used": False,
        "extension_available": True,
    }

    dan_session = h.other_session("sess_dan")
    await dan_session.verify("cus_dan")
    dan = (await dan_session.call("get_subscription", {"customer_id": "cus_dan"})).data["trial"]
    assert (dan["status"], dan["extension_used"], dan["extension_available"]) == (
        "converted",
        True,
        False,
    )

    alice_session = h.other_session("sess_alice")
    await alice_session.verify("cus_alice")
    alice = await alice_session.call("get_subscription", {"customer_id": "cus_alice"})
    assert alice.data["trial"] == {"status": "none"}


async def test_past_due_details_follow_the_dunning_schedule(h: Harness) -> None:
    await h.verify("cus_dan")
    result = await h.call("get_subscription", {"customer_id": "cus_dan"})

    assert result.data["past_due"] == {
        "payment_failed_on": day(-9),
        "days_past_due": 9,
        "payment_retry_days": [3, 5, 7],
        "retries_remaining": 0,
        "workspace": "full_access",
        "read_only_on": day(-9 + 14),
        "suspended_on": day(-9 + 30),
    }
    failed = [c for c in result.data["recent_charges"] if c["status"] == "failed"]
    assert [c["charge_id"] for c in failed] == ["ch_61877"]
    assert "past_due" not in (await _subscription(h.other_session(), "cus_bob"))


@pytest.mark.parametrize(
    ("days_later", "workspace", "retries_remaining"),
    [(-5, "full_access", 2), (0, "full_access", 0), (5, "read_only", 0), (21, "suspended", 0)],
)
async def test_past_due_state_moves_with_time(
    h: Harness, days_later: int, workspace: str, retries_remaining: int
) -> None:
    h.clock.advance(days=days_later)
    data = await _subscription(h, "cus_dan")
    assert data["past_due"]["workspace"] == workspace
    assert data["past_due"]["retries_remaining"] == retries_remaining


async def test_enterprise_contract_names_the_csm_and_the_sla_incident(h: Harness) -> None:
    await h.verify("cus_alice")
    data = (await h.call("get_contract_status", {"customer_id": "cus_alice"})).data

    assert data["csm_name"] == "Priya Raman"
    assert data["uptime_sla_percent"] == 99.95
    assert data["days_until_renewal"] == 150
    assert data["notice_deadline"] == day(150 - 90)
    assert data["notice_deadline_passed"] is False
    assert "24/7" in data["support"] and "1 hour" in data["support"]
    # NOW is December 2, so "last month" is November and the incident is 2 days old.
    assert data["sla_incidents"] == [
        {
            "month": "2026-11",
            "incident_date": "2026-11-30",
            "uptime_percent": 99.2,
            "credit_percent": 10,
            "credit_request_deadline": "2026-12-30",
            "credit_window_open": True,
            "request_through": "the account CSM",
        }
    ]


async def test_erin_is_inside_the_notice_window(h: Harness) -> None:
    await h.verify("cus_erin")
    data = (await h.call("get_contract_status", {"customer_id": "cus_erin"})).data

    assert data["days_until_renewal"] == 60
    assert data["in_renewal_window"] is True
    assert data["notice_deadline"] == day(60 - 90)
    assert data["notice_deadline_passed"] is True
    assert data["csm_name"] == "Marcus Webb"
    assert data["sla_incidents"] == []


async def test_pro_and_free_contracts_have_no_csm(h: Harness) -> None:
    await h.verify("cus_bob")
    bob = (await h.call("get_contract_status", {"customer_id": "cus_bob"})).data
    assert "csm_name" not in bob and "sla_incidents" not in bob
    assert "8 business hours" in bob["support"]
    assert "Monday to Friday, 6am to 6pm Pacific" in bob["support"]

    carol_session = h.other_session()
    await carol_session.verify("cus_carol")
    carol = (await carol_session.call("get_contract_status", {"customer_id": "cus_carol"})).data
    assert carol["support"] == "community forum only, no SLA"


@pytest.mark.parametrize(
    ("uptime", "credit"),
    [(99.99, 0), (99.95, 0), (99.94, 10), (99.2, 10), (99.0, 10), (98.99, 25), (90.0, 25)],
)
def test_sla_credit_bands(uptime: float, credit: int) -> None:
    assert facts.sla_credit_percent(uptime) == credit


async def test_results_serialise_for_the_model(h: Harness) -> None:
    await h.verify("cus_alice")
    for name in ("get_subscription", "get_contract_status"):
        result = await h.call(name, {"customer_id": "cus_alice"})
        assert '"customer_id": "cus_alice"' in result.to_model_content()


async def _subscription(h: Harness, customer_id: str) -> dict[str, Any]:
    await h.verify(customer_id)
    return (await h.call("get_subscription", {"customer_id": customer_id})).data
