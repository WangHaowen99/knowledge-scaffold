"""Evaluation workspace provisioning failures from consumer are explained; all identities are synthetic."""
import pytest

from evaluation.core import Failure
from test_evaluation import environment

PATH = '/agentic/internal/evaluation/workspaces'


def consumer_answers(deps, handler):
    original = deps.json

    def dependency(method, base, path, **kwargs):
        return handler() if path == PATH else original(method, base, path, **kwargs)

    deps.json = dependency


def test_missing_consumer_endpoint_asks_for_a_consumer_redeploy(environment):
    client, app, deps, cfg = environment

    def missing():
        raise Failure('dependency_rejected', 'Synthetic not found', 404, 'dependency', upstream_status=404)

    consumer_answers(deps, missing)
    engine=app.state.engine
    with pytest.raises(Failure) as error:
        engine.consumer.ensure('synthetic-user-a','1'*32)
    assert error.value.code == 'consumer_workspace_rejected'
    assert '工作空间服务的版本和部署' in error.value.message
    assert 'Synthetic not found' not in error.value.message


def test_unexpected_workspace_identifier_is_rejected(environment):
    client, app, deps, cfg = environment
    consumer_answers(deps, lambda: {'workspace': {'id': 'workspace_demo'}})
    engine=app.state.engine
    with pytest.raises(Failure) as error:
        engine.consumer.ensure('synthetic-user-a','1'*32)
    assert error.value.code == 'consumer_workspace_protocol'
    # No question was sent to an unverified workspace.
    assert deps.submitted_models == []
