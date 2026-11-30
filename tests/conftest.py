import pytest

from metro_router.load import Config
from metro_router.transfers import load_annotations, load_measured


@pytest.fixture(scope="session")
def cfg():
    return Config.load()


@pytest.fixture(scope="session")
def measured(cfg):
    return load_measured(cfg)


@pytest.fixture(scope="session")
def network():
    from metro_router.network import build_network
    return build_network(Config.load())
