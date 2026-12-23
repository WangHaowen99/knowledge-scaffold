"""Tests for Hub quality evidence (H-01) and gate/recommended release queries (H-02)."""
import io
from unittest.mock import patch

from hub import main
from hub.backup import backup
from test_packages import api, archive, delegated, sha, userinfo


def _publish_http(client, headers, request_id, version='0.1.1', kind='release',
                  change_type='modeling_content', base_release_id=None, base_digest=None, changes=None):
    payload = {
        'request_id': request_id,
        'ontology_id': 'ontology_demo',
        'change_type': change_type,
        'kind': kind,
        'input_digest': 'a' * 64,
    }
    if base_release_id:
        payload['base_release_id'] = base_release_id
        payload['base_digest'] = base_digest
    res = client.post('/api/package-publish-requests', headers=headers, json=payload)
    assert res.status_code in (200, 201), res.text
    allocated_version = res.json()['version']
    data = archive(version=allocated_version, changes=changes)
    up = client.put(
        f'/api/package-publish-requests/{request_id}/content',
        headers={**headers, 'X-Package-Digest': sha(data)},
        files={'file': ('pkg.zip', io.BytesIO(data), 'application/zip')},
    )
    assert up.status_code == 200, up.text
    commit = client.post(f'/api/package-publish-requests/{request_id}/commit', headers=headers)
    assert commit.status_code == 200, commit.text
    return commit.json()


def _evidence(receipt, decision='pass', flags=None, **extra):
    payload = {
        'schema': 'ks.quality-evidence/v1',
        'release_id': receipt['release_id'],
        'package_digest': 'sha256:' + receipt['package_digest'],
        'baseline_release_id': '',
        'release_gate_id': 'rg_demo',
        'verification_plan_digest': 'sha256:' + 'a' * 64,
        'fingerprint': {'trials': 3},
        'eval_set_diff': {'removed_regression': 0, 'removed_critical': 0},
        'l0': {'critical': 0, 'warning': 0},
        'score': {'strict': 0.9, 'pass3': 0.9, 'valid': 10},
        'comparison': {'delta': 0.02, 'ci95': [-0.01, 0.05], 'verdict': 'non_inferior', 'flags': flags or []},
        'candidates': [],
        'visibility': 'holdout_sealed',
        'gate': {
            'decision': decision,
            'decided_by': 'rule',
            'approver': None,
            'reason': None,
        },
        'created_at': '2026-12-16T00:00:00Z',
    }
    payload.update(extra)
    return payload


def test_quality_evidence_auth_validation_revisions_and_recovery(api, tmp_path):
    client, headers = api
    modeling_hdr = headers['modeling']
    eval_hdr = headers['evaluation']
    consumer_hdr = headers['consumer']
    other_eval_hdr = {**eval_hdr, 'Authorization': 'Bearer other-access'}

    def open_userinfo(req, timeout=8):
        auth = req.headers.get('Authorization', '')
        return userinfo('operator_b' if 'other-access' in auth else 'operator_a')

    with patch('hub.user_auth.urllib.request.OpenerDirector.open', side_effect=open_userinfo):
        r1 = _publish_http(client, modeling_hdr, 'req-1')
        snap = _publish_http(
            client, modeling_hdr, 'req-snap', kind='evaluation_snapshot',
            base_release_id=r1['release_id'], base_digest=r1['package_digest'],
            changes={'objects/object_demo.md': '# candidate'},
        )
        assert snap['kind'] == 'evaluation_snapshot'
        assert snap['version'] == '0.1.1-eval.1'

        path = f"/api/packages/ontology_demo/releases/{r1['release_id']}/quality-evidence"
        snap_path = f"/api/packages/ontology_demo/releases/{snap['release_id']}/quality-evidence"

        # Non-evaluation service rejected
        assert client.post(path, headers=modeling_hdr, json=_evidence(r1)).status_code == 403
        assert client.post(path, headers=consumer_hdr, json=_evidence(r1)).status_code == 403
        # Non-owner rejected
        assert client.post(path, headers=other_eval_hdr, json=_evidence(r1)).status_code == 404
        # Snapshot rejected
        assert client.post(snap_path, headers=eval_hdr, json=_evidence(snap)).status_code == 409
        # Digest mismatch rejected
        bad_digest = _evidence(r1)
        bad_digest['package_digest'] = 'sha256:' + '0' * 64
        assert client.post(path, headers=eval_hdr, json=bad_digest).status_code == 409
        # Release mismatch rejected
        bad_pkg = _evidence(r1)
        bad_pkg['release_id'] = 'release_other'
        assert client.post(path, headers=eval_hdr, json=bad_pkg).status_code == 422

        # Write rev 1 and rev 2 (append-only)
        w1 = client.post(path, headers=eval_hdr, json=_evidence(r1, decision='rejected', flags=['F1'], extra_note='v1'))
        assert w1.status_code == 201
        assert w1.json()['evidence_revision'] == 1
        assert w1.json()['evidence']['extra_note'] == 'v1'

        w2 = client.post(path, headers=eval_hdr, json=_evidence(r1, decision='approved', extra_note='v2'))
        assert w2.status_code == 201
        assert w2.json()['evidence_revision'] == 2

        latest = client.get(path, headers=modeling_hdr)
        assert latest.status_code == 200
        assert latest.json()['evidence_revision'] == 2
        assert latest.json()['revisions'] == [1, 2]
        assert latest.json()['evidence']['gate']['decision'] == 'approved'

        rev1 = client.get(path + '?revision=1', headers=modeling_hdr)
        assert rev1.status_code == 200
        assert rev1.json()['evidence']['gate']['decision'] == 'rejected'
        assert client.get(path + '?revision=9', headers=modeling_hdr).status_code == 404

        # Delegated modeling service can read quality evidence for its delegated package
        reg = client.post('/api/package-delegations', headers=modeling_hdr,
                          json={'delegation_id': 'del-qe-1', 'ontology_id': 'ontology_demo'})
        assert reg.status_code == 200
        deleg_hdr = {
            'X-Hub-Service-Token': modeling_hdr['X-Hub-Service-Token'],
            'X-Hub-Delegation': delegated(
                modeling_hdr['X-Hub-Service-Token'], 'GET', path, delegation_id='del-qe-1'),
        }
        assert client.get(path, headers=deleg_hdr).status_code == 200

        # Recovery must stay clean (receipt.json and journal untouched)
        with main.store.lock():
            main.store.recover_all()

        # Backup includes evidence
        backup_dir = tmp_path / 'backup-out'
        backup(main.store.root, backup_dir)
        assert (backup_dir / 'packages' / 'ontology_demo' / 'evidence' / r1['release_id'] / '2.json').exists()

        # Package deletion cleans evidence directory
        assert client.delete('/api/packages/ontology_demo', headers=modeling_hdr).status_code == 200
        assert not (main.store.root / 'packages' / 'ontology_demo' / 'evidence').exists()


def test_releases_gate_and_recommended_release(api):
    client, headers = api
    modeling_hdr = headers['modeling']
    eval_hdr = headers['evaluation']

    with patch('hub.user_auth.urllib.request.OpenerDirector.open', side_effect=lambda *a, **k: userinfo()):
        r1 = _publish_http(client, modeling_hdr, 'req-1', changes={'objects/object_demo.md': '# v1'})
        r2 = _publish_http(client, modeling_hdr, 'req-2', base_release_id=r1['release_id'],
                           base_digest=r1['package_digest'], changes={'objects/object_demo.md': '# v2'})
        r3 = _publish_http(client, modeling_hdr, 'req-3', base_release_id=r2['release_id'],
                           base_digest=r2['package_digest'], changes={'objects/object_demo.md': '# v3'})

        summary = client.get('/api/packages/ontology_demo', headers=modeling_hdr).json()
        assert summary['recommended_release_id'] is None
        assert summary['recommended_override'] is False
        listing = client.get('/api/packages/ontology_demo/releases', headers=modeling_hdr).json()['items']
        assert all(item.get('gate') is None for item in listing)

        assert client.post(f"/api/packages/ontology_demo/releases/{r1['release_id']}/quality-evidence",
                           headers=eval_hdr, json=_evidence(r1, decision='pass')).status_code == 201
        assert client.post(f"/api/packages/ontology_demo/releases/{r2['release_id']}/quality-evidence",
                           headers=eval_hdr, json=_evidence(r2, decision='rejected')).status_code == 201

        summary = client.get('/api/packages/ontology_demo', headers=modeling_hdr).json()
        assert summary['recommended_release_id'] == r1['release_id']
        assert summary['recommended_override'] is False

        assert client.post(f"/api/packages/ontology_demo/releases/{r3['release_id']}/quality-evidence",
                           headers=eval_hdr, json=_evidence(r3, decision='override')).status_code == 201
        summary = client.get('/api/packages/ontology_demo', headers=modeling_hdr).json()
        assert summary['recommended_release_id'] == r3['release_id']
        assert summary['recommended_override'] is True

        # Corrupt r3's evidence -> silently ignored in listing, summary falls back to r1
        corrupt = main.store.root / 'packages' / 'ontology_demo' / 'evidence' / r3['release_id'] / '1.json'
        corrupt.write_text('{bad json')
        listing = client.get('/api/packages/ontology_demo/releases', headers=modeling_hdr).json()['items']
        by_id = {item['release_id']: item for item in listing}
        assert by_id[r3['release_id']].get('gate') is None
        assert by_id[r1['release_id']]['gate'] == {'decision': 'pass', 'evidence_revision': 1}
        summary = client.get('/api/packages/ontology_demo', headers=modeling_hdr).json()
        assert summary['recommended_release_id'] == r1['release_id']
        assert summary['recommended_override'] is False
