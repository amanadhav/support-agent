"""Nimbus Cloud canonical facts used by the mock CRM, the policy engine, and the receipts.

The knowledge base states the same facts in prose. Keeping the numbers in one module means
an eligibility rule, a confirmation summary, and a receipt can never disagree.
Money is held in integer cents everywhere and only formatted at the edge.
"""

from __future__ import annotations

from app.contracts.domain import Tier

# Plans
PRO_MONTHLY_SEAT_CENTS = 4_900
PRO_ANNUAL_SEAT_CENTS = 49_000
FREE_SEAT_LIMIT = 3
FREE_STORAGE = "5 GB"
PRO_SEAT_LIMIT = 100
# The mock bills in fixed periods so that every date stays a simple offset from "now".
MONTHLY_PERIOD_DAYS = 30
ANNUAL_PERIOD_DAYS = 365

# Trials
TRIAL_DAYS = 14
TRIAL_EXTENSION_DAYS = 7
TRIAL_EXTENSION_GRACE_DAYS = 30

# Refunds
REFUND_WINDOW_DAYS = 30
DUPLICATE_REFUND_WINDOW_DAYS = 90
REFUND_METHOD = "original payment method"
REFUND_TIMELINE = "5 to 10 business days"

# Enterprise contracts
ENTERPRISE_NOTICE_DAYS = 90
SLA_UPTIME_TARGET_PERCENT = 99.95
SLA_CREDIT_REQUEST_DAYS = 30
# (uptime strictly below this, credit percent), most severe first
SLA_CREDIT_BANDS: tuple[tuple[float, int], ...] = ((99.0, 25), (SLA_UPTIME_TARGET_PERCENT, 10))

# Past due
PAYMENT_RETRY_DAYS = (3, 5, 7)
READ_ONLY_AFTER_DAYS = 14
SUSPENDED_AFTER_DAYS = 30

# Account security
PIN_MAX_ATTEMPTS = 3
PASSWORD_RESET_LINK_MINUTES = 60
LOCKOUT_FAILED_SIGN_INS = 5
LOCKOUT_MINUTES = 30
API_KEY_GRACE_HOURS = 24
API_KEY_SETTINGS_PATH = "Settings > Security > API keys"

# Support
FIRST_RESPONSE_TARGET: dict[Tier, str] = {
    Tier.ENTERPRISE: "1 hour",
    Tier.PRO: "8 business hours",
    Tier.FREE: "2 business days",
}
BUSINESS_HOURS = "Monday to Friday, 6am to 6pm Pacific"
SUPPORT_CHANNELS: dict[Tier, str] = {
    Tier.ENTERPRISE: "24/7 support with a dedicated customer success manager",
    Tier.PRO: "email and chat support",
    Tier.FREE: "community forum",
}


def sla_credit_percent(uptime_percent: float) -> int:
    """Credit owed for one month at the given uptime. 0 when the SLA was met."""
    for threshold, credit in SLA_CREDIT_BANDS:
        if uptime_percent < threshold:
            return credit
    return 0
