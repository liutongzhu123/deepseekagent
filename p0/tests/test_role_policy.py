from app import role_policy


def test_only_four_customer_roles_exist():
    assert set(role_policy.ROLE_CODES) == {
        "customer", "business_manager", "admin", "technical"
    }
    assert set(role_policy.ROLE_PERMISSIONS) == set(role_policy.ROLE_CODES)


def test_legacy_roles_fail_closed():
    for role in ("reviewer", "sales", "viewer", "owner", "contributor", "unknown"):
        assert not role_policy.has_permission({"role": role}, "standard:ask")
        assert not role_policy.has_permission({"role": role}, "user:manage")


def test_customer_cannot_use_employee_workbench_permissions():
    user = {"role": "customer", "active": True}
    assert not role_policy.has_permission(user, "quote:generate")
    assert not role_policy.has_permission(user, "user:manage")
    assert not role_policy.has_permission(user, "standard:ask")


def test_customer_never_receives_account_specific_review_exceptions():
    user = {
        "role": "customer",
        "permission_grants": [{
            "permission": "standard:review",
            "granted_by": "admin",
            "granted_at": "2026-11-25T12:00:00Z",
            "reason": "misconfiguration must fail closed",
        }],
    }
    assert not role_policy.has_permission(user, "standard:review")
    assert role_policy.valid_account_review_grants(user) == frozenset()


def test_business_manager_can_quote_and_manage_quote_data_but_not_global_rules():
    user = {"role": "business_manager", "active": True}
    assert role_policy.has_permission(user, "quote:generate")
    assert role_policy.has_permission(user, "crm:prices:manage")
    assert not role_policy.has_permission(user, "crm:base:manage")
    assert not role_policy.has_permission(user, "config:manage:discount")
    assert not role_policy.has_permission(user, "report:audit")
    assert not role_policy.has_permission(user, "customer-service:registration:review")
    assert role_policy.has_permission(user, "customer-service:order:review")
    assert role_policy.has_permission(user, "customer-service:conversation:manage")


def test_technical_role_can_read_rules_and_manage_schedule_and_rush_rules():
    user = {"role": "technical", "active": True}
    assert role_policy.has_permission(user, "rules:read")
    assert role_policy.has_permission(user, "schedule:manage")
    assert role_policy.has_permission(user, "rush-rule:manage")
    assert not role_policy.has_permission(user, "standard:parse")
    assert not role_policy.has_permission(user, "config:manage:discount")
    assert not role_policy.has_permission(user, "crm:quote:write")
    assert not role_policy.has_permission(user, "standard:review")
    assert not role_policy.has_permission(user, "crm:read")
    assert not role_policy.has_permission(user, "customer-service:order:review")


def test_admin_holds_every_permission_and_can_review():
    # F1 no module that another role can open may be closed to the administrator
    staff_roles = ("customer", "business_manager", "technical")
    staff_permissions = frozenset().union(
        *(role_policy.ROLE_PERMISSIONS[role] for role in staff_roles)
    )
    assert staff_permissions <= role_policy.ROLE_PERMISSIONS["admin"]
    # F2 the review exceptions are held by the role, not by an account grant
    assert role_policy.ACCOUNT_REVIEW_EXCEPTIONS <= role_policy.ROLE_PERMISSIONS["admin"]
    user = {"role": "admin", "active": True}
    assert not user.get("permission_grants")
    for action in ("report:read", "report:audit", "standard:review"):
        assert role_policy.has_permission(user, action)
        assert action not in role_policy.valid_account_review_grants(user)
    for action in (
        "user:manage",
        "config:manage:discount",
        "customer-service:registration:review",
        "feedback:read",
        "kb:rebuild",
        "kb:stats",
        "quote:generate",
        "quote:parse",
        "quote:download",
        "standard:publish",
        "customer-service:order:review",
        "customer-service:conversation:manage",
        "customer-service:quote:manage",
        "schedule:manage",
        "rush-rule:manage",
    ):
        assert role_policy.has_permission(user, action)


def test_widening_admin_leaves_the_other_roles_unchanged():
    # F3 the customer, manager and technical roles keep their confirmed duties
    for role in ("customer", "business_manager", "technical"):
        held = role_policy.ROLE_PERMISSIONS[role]
        assert not held & role_policy.ACCOUNT_REVIEW_EXCEPTIONS
        assert not held & {
            "user:manage",
            "audit:read",
            "config:manage",
            "feedback:read",
            "kb:rebuild",
            "kb:stats",
        }
    assert role_policy.ROLE_PERMISSIONS["customer"] == frozenset()
    manager = {"role": "business_manager", "active": True}
    technical = {"role": "technical", "active": True}
    for user in (manager, technical):
        assert not role_policy.has_permission(user, "report:audit")
        assert not role_policy.has_permission(user, "standard:review")


def test_inactive_administrator_is_still_refused():
    # F4 deactivating the administrator account must close everything
    user = {"role": "admin", "active": False}
    for action in ("report:audit", "standard:review", "user:manage"):
        assert not role_policy.has_permission(user, action)


def test_every_gated_api_action_is_held_by_the_administrator():
    # F5 a permission string checked in the API but held by no role is a dead gate
    import pathlib
    import re

    from app import main

    source = pathlib.Path(__file__).resolve().parents[1].joinpath("app", "main.py").read_text(encoding="utf-8")
    checked = set(re.findall(r'_require_permission\(request, *"([a-z:_-]+)"', source))
    checked |= set(re.findall(r'_require_permission\(request, *"[^"]+" if [^)]*? else "([a-z:_-]+)"', source))
    checked |= set(re.findall(r'has_permission\([a-z_]+, *"([a-z:_-]+)"', source))
    # The section actions are built by a comprehension, so read the live mapping.
    checked |= set(main.CONFIG_SECTION_ACTIONS.values())
    assert {"config:manage:report", "schedule:read", "crm:base:manage"} <= checked
    assert checked <= role_policy.ROLE_PERMISSIONS["admin"], sorted(checked - role_policy.ROLE_PERMISSIONS["admin"])


def test_review_permission_requires_approved_account_metadata():
    incomplete = {
        "role": "technical",
        "permission_grants": [{"permission": "report:audit", "reason": "approved"}],
    }
    assert not role_policy.has_permission(incomplete, "report:audit")
    approved = {
        "role": "technical",
        "permission_grants": [{
            "permission": "report:audit",
            "granted_by": "system-admin-2",
            "granted_at": "2026-11-24T12:00:00Z",
            "reason": "逐账号确认的历史岗位职责",
        }],
    }
    assert role_policy.has_permission(approved, "report:audit")
    assert not role_policy.has_permission(approved, "standard:review")


def test_inactive_account_cannot_use_exception_grants():
    user = {
        "role": "business_manager",
        "active": False,
        "permission_grants": [{
            "permission": "report:read",
            "granted_by": "admin",
            "granted_at": "2026-11-24T12:00:00Z",
            "reason": "approved",
        }],
    }
    assert not role_policy.has_permission(user, "report:read")


def test_review_permission_input_is_allow_listed_and_deduplicated():
    assert role_policy.normalize_review_permissions(
        ["report:audit", "report:audit", "standard:review"]
    ) == ["report:audit", "standard:review"]
    try:
        role_policy.normalize_review_permissions(["user:manage"])
    except ValueError:
        pass
    else:
        raise AssertionError("non-review permission must be rejected")
