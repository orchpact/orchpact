"""Historical integration host for reproducing pre-plugin runs with their original contracts."""

from orchpact.executor import Executor


class LegacyExecutor(Executor):
    allow_new_legacy_models = True
