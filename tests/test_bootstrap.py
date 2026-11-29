from shopassist.bootstrap import bootstrap


def test_bootstrap_seeds_once(tmp_path, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{(tmp_path / 'boot.db').as_posix()}")
    assert bootstrap() == "seeded demo data"
    assert bootstrap() == "existing data kept"          # restart keeps data
