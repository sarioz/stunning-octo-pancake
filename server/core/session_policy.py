"""Session lifetime policy durations.

The source of truth is the ``const_session_*`` IMMUTABLE SQL functions in
`design/data-model.md`; these mirror them for the app layer (the custom session
engine, the activity middleware, login, and the sweep command). Keep the two in
sync — change both together.
"""

from datetime import timedelta

# const_session_absolute_ttl — hard cap, never extended.
SESSION_ABSOLUTE_TTL = timedelta(days=90)
# const_session_idle_remember — idle window for a "remember me" session.
SESSION_IDLE_REMEMBER = timedelta(days=14)
# const_session_idle_default — idle window otherwise.
SESSION_IDLE_DEFAULT = timedelta(hours=12)
# const_session_renew_throttle — min gap between sliding-renewal writes.
SESSION_RENEW_THROTTLE = timedelta(hours=1)

# Session flag (stored in the encoded session dict) recording the remember-me choice
# so the engine and the activity middleware pick the right idle window.
PERSISTENT_FLAG = "_persistent"
