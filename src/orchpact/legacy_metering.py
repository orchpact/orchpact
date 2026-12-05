"""Resolve the optional accounting policy only for historical metered operations."""

from .machine import ExecutionError


def policy():
    try:
        import orchpact_legacy_metering
    except ModuleNotFoundError as error:
        if error.name != "orchpact_legacy_metering":
            raise
        raise ExecutionError("此旧版操作需要安装 orchpact-legacy-metering 以维持原额度约束。",
                             code="legacy_policy_required") from error
    return orchpact_legacy_metering
