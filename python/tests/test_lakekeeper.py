import pytest
from pyiceberg.exceptions import UnauthorizedError

from mimir_core import lakekeeper

URL = "https://lakekeeper.example.org"


@pytest.fixture
def local(tmp_path, monkeypatch):
    """A local run: off the cluster, with an empty .env and no credentials set."""
    # CI jobs can run in pods, where this is set
    monkeypatch.delenv("KUBERNETES_SERVICE_HOST", raising=False)
    for var in ["LAKEKEEPER_TOKEN", "AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY"]:
        monkeypatch.delenv(var, raising=False)
    return tmp_path / ".env"


def test_local_run_asks_for_credentials_and_saves_them(local, monkeypatch):
    answers = iter(["key", "secret", "token"])
    monkeypatch.setattr(lakekeeper, "getpass", lambda prompt: next(answers))
    monkeypatch.setattr(lakekeeper, "load_catalog", lambda name, **props: props)

    props = lakekeeper.catalog(URL, "dev", dotenv=local)

    assert props == {"type": "rest", "uri": f"{URL}/catalog", "warehouse": "dev", "token": "token"}
    assert local.read_text().splitlines() == [
        "AWS_ACCESS_KEY_ID=key",
        "AWS_SECRET_ACCESS_KEY=secret",
        "LAKEKEEPER_TOKEN=token",
    ]
    assert local.stat().st_mode & 0o777 == 0o600


def test_an_empty_answer_is_refused(local, monkeypatch):
    monkeypatch.setattr(lakekeeper, "getpass", lambda prompt: " ")

    with pytest.raises(RuntimeError, match="AWS_ACCESS_KEY_ID"):
        lakekeeper.catalog(URL, "dev", dotenv=local)

    assert not local.exists()


def test_saved_credentials_are_not_asked_for_again(local, monkeypatch):
    local.write_text("AWS_ACCESS_KEY_ID=key\nAWS_SECRET_ACCESS_KEY=secret\nLAKEKEEPER_TOKEN=saved\n")
    monkeypatch.setattr(lakekeeper, "load_catalog", lambda name, **props: props["token"])

    assert lakekeeper.catalog(URL, "dev", dotenv=local) == "saved"


def test_expired_token_is_replaced(local, monkeypatch):
    local.write_text("AWS_ACCESS_KEY_ID=key\nAWS_SECRET_ACCESS_KEY=secret\nLAKEKEEPER_TOKEN=old\n")
    monkeypatch.setattr(lakekeeper, "getpass", lambda prompt: "new")

    def load_catalog(name, **props):
        if props["token"] == "old":
            raise UnauthorizedError("expired")
        return props["token"]

    monkeypatch.setattr(lakekeeper, "load_catalog", load_catalog)

    assert lakekeeper.catalog(URL, "dev", dotenv=local) == "new"
    assert "LAKEKEEPER_TOKEN=new" in local.read_text()
    assert "LAKEKEEPER_TOKEN=old" not in local.read_text()


def test_on_a_cluster_the_machine_user_logs_in(tmp_path, monkeypatch):
    monkeypatch.setenv("KUBERNETES_SERVICE_HOST", "10.0.0.1")
    monkeypatch.setenv("LAKEKEEPER_MACHINE_TENANT_ID", "tenant")
    monkeypatch.setenv("LAKEKEEPER_MACHINE_CLIENT_ID", "machine")
    monkeypatch.setenv("LAKEKEEPER_MACHINE_CLIENT_SECRET", "secret")
    monkeypatch.setenv("LAKEKEEPER_CLIENT_ID", "lakekeeper")
    monkeypatch.setattr(lakekeeper, "load_catalog", lambda name, **props: props)

    props = lakekeeper.catalog(URL, "prod", dotenv=tmp_path / ".env")

    assert props["warehouse"] == "prod"
    assert props["auth"]["oauth2"] == {
        "client_id": "machine",
        "client_secret": "secret",
        "token_url": "https://login.microsoftonline.com/tenant/oauth2/v2.0/token",
        "scope": "api://lakekeeper/.default",
    }
    assert not (tmp_path / ".env").exists()
