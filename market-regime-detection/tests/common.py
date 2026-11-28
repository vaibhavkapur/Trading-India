from india_regime.__main__ import ROOT
from india_regime.contracts import Config, read_json
from india_regime.fixtures import generate


def settings():
    return Config.load(ROOT / "config/default.v1.json")


def sample(**changes):
    recipe = read_json(ROOT / "fixtures/cash.v1.json")
    return generate({**recipe, **changes})
