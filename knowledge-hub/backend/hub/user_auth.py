"""Online identity validation against the trusted account service, never Onto."""
import base64
import hashlib
import hmac
import json
import os
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass

from .package_contract import PackageError
from .query_credentials import QUERY_CREDENTIAL_PREFIX, invalid_credential


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


@dataclass(frozen=True)
class Identity:
    subject: str
    service: str
    issuer: str = ""
    sub: str = ""
    delegation_id: str = ""
    delegation_ontology_id: str = ""
    delegation_nonce: str = ""
    delegation_expires_at: float = 0.0
    query_credential: bool = False


def authenticate(request, *, query_credentials=None, manage_query_credentials=False, allow_service_only=False):
    supplied = request.headers.get('x-hub-service-token', '')
    # The existing Hub credential identifies the modeling service for all APIs.
    configured = {
        'modeling': os.environ.get('HUB_SERVICE_TOKEN', ''),
        'evaluation': os.environ.get('HUB_EVALUATION_SERVICE_TOKEN', ''),
        'consumer': os.environ.get('HUB_CONSUMER_SERVICE_TOKEN', ''),
        'metadata_query': os.environ.get('HUB_METADATA_QUERY_SERVICE_TOKEN', ''),
    }
    enabled = [value for value in configured.values() if value]
    if len(enabled) != len(set(enabled)):
        raise PackageError('auth_configuration', 'Service credentials must be distinct', 503, 'authorization')
    service = next((name for name, value in configured.items()
                    if value and hmac.compare_digest(value.encode(), supplied.encode())), None)
    header = request.headers.get('authorization', '')
    delegated = request.headers.get('x-hub-delegation', '')
    if not service:
        raise PackageError('unauthenticated', 'User and service authentication required', 401, 'authorization')
    metadata_path = request.url.path == '/api/package-metadata' or request.url.path.startswith('/api/package-metadata/')
    if service == 'metadata_query' and (request.method != 'GET' or not metadata_path):
        raise PackageError('service_forbidden', 'Metadata query service is read-only', 403, 'authorization')
    token = header[7:].strip() if header.lower().startswith('bearer ') else ''
    if token.startswith(QUERY_CREDENTIAL_PREFIX):
        is_allowed_service = service == 'modeling' and query_credentials is not None
        if not is_allowed_service or delegated or request.method != 'GET':
            raise PackageError('query_credential_forbidden', 'Query credential is forbidden here', 403, 'authorization')
        return authenticate_query_credential(token, service, query_credentials)
    if manage_query_credentials and (service != 'modeling' or delegated):
        raise PackageError('service_forbidden', 'Query credentials require a signed-in modeling user', 403, 'authorization')
    if delegated:
        return authenticate_delegation(request, delegated, service, configured.get(service, ''))
    if not token:
        if allow_service_only and service == 'modeling':
            return Identity('', service)
        raise PackageError('unauthenticated', 'User and service authentication required', 401, 'authorization')

    base, issuer = account_service()
    data = userinfo(base, token)
    sub = data.get('sub')
    if not isinstance(sub, str) or not 0 < len(sub) <= 256:
        raise PackageError('identity_unavailable', 'Invalid identity response', 503, 'authorization')
    if data.get('password_change_required'):
        raise PackageError('password_change_required', 'Account action required', 403, 'authorization')
    return Identity(subject_id(issuer, sub), service, issuer, sub)


def account_service():
    base = os.environ.get('HUB_AUTH_URL', '').rstrip('/')
    url = urllib.parse.urlsplit(base)
    has_extras = any((url.username, url.password, url.query, url.fragment))
    if url.scheme not in ('http', 'https') or not url.hostname or has_extras:
        raise PackageError('auth_configuration', 'Account service is not configured', 503, 'authorization')
    return base, os.environ.get('HUB_AUTH_ISSUER', '').strip() or base


def userinfo(base, token):
    try:
        req = urllib.request.Request(f'{base}/userinfo', headers={'Authorization': f'Bearer {token}'})
        with urllib.request.build_opener(NoRedirect()).open(req, timeout=8) as response:
            raw = response.read(16385)
            if len(raw) > 16384:
                raise ValueError('Oversized identity response')
            data = json.loads(raw)
        if not isinstance(data, dict):
            raise ValueError('Invalid identity response')
    except urllib.error.HTTPError as exc:
        status = 401 if exc.code in (401, 403) else 503
        raise PackageError('identity_unavailable', 'Identity verification failed', status, 'authorization') from exc
    # URLError is an OSError.
    except (OSError, ValueError) as exc:
        raise PackageError('identity_unavailable', 'Identity verification unavailable', 503, 'authorization') from exc
    return data


def authenticate_query_credential(token, service, credentials):
    record = credentials.verify(token)
    _, issuer = account_service()
    subject = subject_id(issuer, record['sub'])
    if record['subject'] != subject:
        raise invalid_credential()
    return Identity(subject, service, issuer, record['sub'], query_credential=True)


def _valid_delegation_payload(payload, request, timestamp):
    if not isinstance(payload, dict) or payload.get('v') != 1:
        return False
    if payload.get('method') != request.method or payload.get('path') != request.url.path:
        return False
    issued_at = payload.get('iat')
    expires_at = payload.get('exp')
    if not isinstance(issued_at, (int, float)) or not isinstance(expires_at, (int, float)):
        return False
    outside_time_window = issued_at > timestamp + 60 or expires_at < timestamp - 60
    if expires_at - issued_at > 300 or outside_time_window:
        return False
    identity_fields = ('delegation_id', 'ontology_id', 'issuer', 'sub', 'nonce')
    return all(isinstance(payload.get(field), str) for field in identity_fields)


def authenticate_delegation(request, supplied, service, secret):
    import time
    if service != 'modeling':
        raise PackageError('delegation_forbidden', 'Delegated access is not allowed for this service', 403, 'authorization')
    try:
        encoded, signature = supplied.split('.', 1)
        expected = hmac.new(secret.encode(), b'hub-delegation-v1.' + encoded.encode(), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(expected, signature):
            raise ValueError
        raw = base64.urlsafe_b64decode(encoded + '=' * (-len(encoded) % 4))
        payload = json.loads(raw)
        if not _valid_delegation_payload(payload, request, time.time()):
            raise ValueError
    except (ValueError, TypeError, KeyError):
        raise PackageError('invalid_delegation', 'Delegated authorization is invalid or expired', 401, 'authorization') from None
    return Identity(subject_id(payload['issuer'], payload['sub']), service, payload['issuer'], payload['sub'],
                    payload['delegation_id'], payload['ontology_id'], payload['nonce'], payload['exp'])


def require_direct(identity):
    if identity.query_credential:
        raise PackageError('query_credential_forbidden', 'Query credential is forbidden here', 403, 'authorization')
    if identity.delegation_id:
        raise PackageError('delegation_forbidden', 'This operation requires direct user authorization', 403, 'authorization')


def subject_id(issuer, sub):
    return hashlib.sha256(json.dumps([issuer, sub], ensure_ascii=False).encode()).hexdigest()


def validate_targets(users):
    """Validate identity syntax and issuer; callers resolve target accounts."""
    from .package_contract import AuthorizedUser
    users = [AuthorizedUser.model_validate(user).model_dump() for user in users]
    issuer = os.environ.get('HUB_AUTH_ISSUER', '').strip() or os.environ.get('HUB_AUTH_URL', '').rstrip('/')
    if not issuer:
        raise PackageError('auth_configuration', 'Trusted issuer is not configured', 503, 'authorization')
    if any(user['issuer'] != issuer for user in users):
        raise PackageError('invalid_target', 'Unknown account issuer', 422, 'authorization')
    return users
