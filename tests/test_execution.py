"""The execution policy: which path serves a piece of delegated voice work, and why."""

from typing import Any

from vagent.application.execution import ExecutionPolicy


def decide(policy: ExecutionPolicy, capability: Any, **more: Any) -> tuple[str, str, str | None]:
    found = policy.decide(
        capability,
        roles=("general", "sales", "support"),
        specialists=("support_returns",),
        **more,
    )
    return found.path, found.role.name, found.escalation


def test_the_policy_names_a_path_and_its_reason() -> None:
    policy = ExecutionPolicy(strong_available=True)
    assert decide(policy, "products") == ("hybrid_role", "sales", None)
    assert decide(policy, "other") == ("hybrid_role", "general", None)
    assert decide(policy, "returns") == ("hybrid_specialist", "support", None)
    strong = "hybrid_specialist_strong_model"
    assert decide(policy, "returns", failed_before=True) == (strong, "support", "failed_earlier")
    always = ExecutionPolicy(strong_available=True, escalation="always")
    assert decide(always, "returns") == (strong, "support", "forced")
    # The visitor's words outrank the front's label: no specialist on a mislabelled request.
    assert decide(policy, "returns", words_role="sales") == ("hybrid_role", "general", None)
    off = ExecutionPolicy(specialists=False, strong_available=True)
    assert decide(off, "returns") == ("hybrid_role", "support", None)


def test_a_task_escalates_at_most_once_and_never_without_a_stronger_model() -> None:
    policy = ExecutionPolicy(strong_available=True)
    first = policy.decide("returns", roles=(), specialists=("support_returns",))
    second = policy.escalate(first, "timeout")
    assert second is not None and second.escalation == "timeout"
    # Only the model changes: the same specialist, so the same tools and authority.
    assert second.specialist is first.specialist and second.role is first.role
    assert policy.escalate(second, "timeout") is None
    assert ExecutionPolicy().escalate(first, "timeout") is None
    assert ExecutionPolicy(strong_available=True, escalation="off").escalate(first, "x") is None
