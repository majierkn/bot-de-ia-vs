from cogs.feature_flags import limits_for


def test_feature_flags_keep_billing_independent_and_have_safe_fallback() -> None:
    assert limits_for("free").queue_limit == 100
    assert limits_for("premium").advanced_filters
    assert limits_for("admin").always_on
    assert limits_for("unknown").queue_limit == 100
