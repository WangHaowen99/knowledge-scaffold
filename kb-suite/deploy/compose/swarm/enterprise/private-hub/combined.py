from pathlib import Path

import plugins_market.identity_extensions as identity_extensions

# The Hub builds its identity registry while its app is imported, so the mounted WorkSwarm adapter
# must be discoverable as plugins_market.identity_extensions.workswarm before that import.
identity_extensions.__path__.append(str(Path(__file__).resolve().parent / 'identity_extensions'))

from enterprise_market import app, marketplace  # noqa: E402
import enterprise_policy  # noqa: E402
from enterprise_sso import AccountChoice, router as sign_in  # noqa: E402

if not enterprise_policy.apply():
    raise RuntimeError('Hub publish policy could not be applied')
app.include_router(sign_in)
app.add_middleware(AccountChoice)
app.mount('/', marketplace)
