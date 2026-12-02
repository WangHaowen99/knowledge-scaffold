"""The package answer guide (ontology-package/v1 §8): prepend keeps RSI's evaluation order."""

from onto_kit.caller import Caller

from onto_hub.registry.port import GUIDE_MAX_CHARS, join_guide


class _Evaluations:
    def __init__(self):
        self.adopted = []

    def mark_adopted(self, package_id, task_id):
        self.adopted.append((package_id, task_id))
        return 1

    def settings_view(self, package_id):
        return None

    def forget_package(self, package_id):
        return None


def _owner():
    return Caller(key="plugin", capabilities=frozenset({"read", "write", "manage"}), user="alice",
                  tenant="default", name="Alice")


def test_prepend_puts_new_guidance_first_and_marks_rsi_adopted(hub):
    registry = hub.registry
    evaluations = _Evaluations()
    registry.evaluations = evaluations
    package_id = hub.run(registry.create_package, name="p", description="", owner="alice")["id"]
    assert registry.answer_guide(package_id)["text"] == ""
    hub.run(registry.put_answer_guide, package_id, {"instructions": "先查数据再下结论", "mode": "replace"}, _owner())
    guide = hub.run(registry.put_answer_guide, package_id,
                    {"instructions": "数值要带单位", "mode": "prepend", "rsi_task_id": "rsi-1"}, _owner())
    assert guide["text"] == "数值要带单位\n\n先查数据再下结论"
    assert guide["source"] == "rsi" and guide["updated_by"]["id"] == "alice"
    assert [h["source"] for h in guide["history"]] == ["manual", "rsi"]
    assert evaluations.adopted == [(package_id, "rsi-1")]


def test_join_guide_caps_length_by_cutting_the_old_tail():
    joined = join_guide("新" * 10, "旧" * GUIDE_MAX_CHARS)
    assert len(joined) == GUIDE_MAX_CHARS and joined.startswith("新" * 10)


def test_bad_body_is_rejected(hub):
    import pytest
    from onto_kit.errors import ApiError

    registry = hub.registry
    package_id = hub.run(registry.create_package, name="p", description="", owner="alice")["id"]
    with pytest.raises(ApiError):
        hub.run(registry.put_answer_guide, package_id, {"instructions": "x", "mode": "append"}, _owner())
