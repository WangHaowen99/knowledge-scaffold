"""Hub identity adapter for WorkSwarm accounts, backed by the in-process code bridge."""

import base64
import hashlib
import secrets
from urllib.parse import urlencode, urlsplit

from plugins_market.identity_extensions.contracts import AuthorizationStart, IdentityError, LoginResult


def _url(value):
    parts = urlsplit(value if isinstance(value, str) else '')
    absolute = parts.scheme in {'http', 'https'} and bool(parts.hostname)
    if not absolute or parts.query or parts.fragment:
        raise ValueError('WorkSwarm sign-in URLs must be absolute HTTP(S) URLs without a query')
    return value


class WorkSwarmAdapter:
    def __init__(self, settings: dict):
        if set(settings) - {'authorize_url', 'redirect_uri'}:
            raise ValueError('Unknown WorkSwarm sign-in setting')
        self.authorize_url = _url(settings.get('authorize_url'))
        self.redirect_uri = _url(settings.get('redirect_uri'))

    async def start_authorization(self, *, state: str) -> AuthorizationStart:
        verifier = secrets.token_urlsafe(48)
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b'=').decode()
        query = urlencode({'state': state, 'redirect_uri': self.redirect_uri,
                           'code_challenge': challenge, 'code_challenge_method': 'S256'})
        return AuthorizationStart(self.authorize_url + '?' + query, {'code_verifier': verifier},
                                  callback_uri=self.redirect_uri)

    async def complete_authorization(self, *, callback_params: dict, transaction: dict) -> LoginResult:
        import enterprise_sso

        try:
            profile = enterprise_sso.redeem(callback_params.get('code') or '',
                                            transaction.get('code_verifier') or '', self.redirect_uri)
        except ValueError:
            raise IdentityError('WorkSwarm sign-in failed') from None
        return LoginResult(enterprise_sso.issue_token(profile), profile)

    async def fetch_profile(self, access_token: str):
        import enterprise_sso

        return enterprise_sso.verify_token(access_token)


def create_adapter(*, provider_id: str, settings: dict):
    return WorkSwarmAdapter(settings)
