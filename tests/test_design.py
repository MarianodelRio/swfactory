"""The task field `ci_checks` of a design."""

from test_design_parse import KNOWN, VALID, errors_of

from swfactory.app.design import parse_design


def test_a_task_may_set_ci_checks_local():
    local = VALID.replace("  complexity: normal\n", "  complexity: normal\n  ci_checks: local\n", 1)
    assert parse_design(local, "CHG-0012", KNOWN)["tasks"][0]["ci_checks"] == "local"
    errors = errors_of(local.replace("ci_checks: local", "ci_checks: skip"))
    assert any("ci_checks 'skip' must be 'local'" in e for e in errors)
