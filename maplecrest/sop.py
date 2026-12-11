"""Standard operating procedure (SOP) for moving an account to a different parent.

If the account has revenue history AND outstanding AR > 0, billing needs the
old account preserved: do not change its parent; create a new account under the correct parent and
set chow_current_account on the old one (change of ownership (CHOW)). Otherwise re-parent directly.
"""

CHOW = "chow"
REPARENT = "reparent"


def decide(lifetime_revenue, outstanding_ar):
    return CHOW if (lifetime_revenue or 0) > 0 and (outstanding_ar or 0) > 0 else REPARENT
