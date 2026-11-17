# core/burned_dev_secrets.py — denylist of development credentials that shipped in git.
#
# These values are burned: they were committed, so they are public in forks and
# clones. Production startup must reject them. The custom gitleaks rule
# allowlists this file only so the denylist can name the values; any other file
# that reintroduces them fails CI. Do not copy the literals anywhere else.

from __future__ import annotations

# Built-in signing key. Local dev can opt in via CORTEX_ALLOW_DEV_JWT_SECRET.
# Production must not accept it, even when that opt-in is set.
DEV_JWT_PLACEHOLDER = "cortex-dev-jwt-signing-placeholder-not-for-production"  # nosec B105

# Strings named by the secret-scan rule. Kept separate so the rule and the
# runtime check cannot drift without a test noticing.
GITLEAKS_DEV_STRINGS = (
    "dev-secret-key-minimum-32-characters-long-xx",  # nosec B105
    "cortex-dev",  # nosec B105
    "dev-stub-token",  # nosec B105
)

# Exact JWT_SECRET / CORTEX_SECRET_KEY values refused in production.
# The short stub password was committed beside the unused compliance-engine stub settings.
BURNED_DEV_SECRETS = frozenset(
    {
        *GITLEAKS_DEV_STRINGS,
        "dev-stub",  # nosec B105
        DEV_JWT_PLACEHOLDER,
    }
)
