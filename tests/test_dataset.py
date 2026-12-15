from pathlib import Path

import pyarrow.parquet as pq
import pytest

from reflexarc.data import dataset
from reflexarc.data.pipeline import compact
from tests.test_pipeline import ep


@pytest.fixture
def source(tmp_path: Path) -> Path:
    eps = [ep("a", seed=0), ep("b", seed=1, success=False), ep("c", seed=2), ep("d", seed=3, success=False)]
    compact(eps, tmp_path / "data", secrets=[])
    return tmp_path / "data"


def test_same_input_same_version(source: Path, tmp_path: Path) -> None:
    m1 = dataset.create(source, "success", root=tmp_path / "ds")
    m2 = dataset.create(source, "success", root=tmp_path / "ds")
    assert m1.version == m2.version and m1.version.startswith("ds-")
    assert sorted(m1.episodes) == ["a", "c"]
    assert m1.code_commits == ["c"] and m1.env_versions == ["tpl_shop_v1"]
    assert dataset.create(source, "NOT success", root=tmp_path / "ds").version != m1.version
    # Same contents under a different source directory yield the same version ID
    copy = tmp_path / "copy"
    copy.mkdir()
    for name in ("episodes.parquet", "turns.parquet"):
        (copy / name).write_bytes((source / name).read_bytes())
    assert dataset.create(copy, "success", root=tmp_path / "ds2").version == m1.version


def test_load_by_version(source: Path, tmp_path: Path) -> None:
    m = dataset.create(source, "seed >= 1", root=tmp_path / "ds")
    eps = dataset.load(m.version, root=tmp_path / "ds")
    assert [e.episode_id for e in eps] == ["b", "c", "d"]


def test_load_detects_tampering(source: Path, tmp_path: Path) -> None:
    m = dataset.create(source, "TRUE", root=tmp_path / "ds")
    table = pq.read_table(source / "episodes.parquet").to_pylist()
    table[0]["raw"] = table[0]["raw"].replace('"seed":0', '"seed":9')
    import pyarrow as pa

    pq.write_table(pa.Table.from_pylist(table), source / "episodes.parquet")
    with pytest.raises(RuntimeError, match="modified episodes"):
        dataset.load(m.version, root=tmp_path / "ds")


def test_empty_selection(source: Path, tmp_path: Path) -> None:
    with pytest.raises(ValueError):
        dataset.create(source, "seed > 100", root=tmp_path / "ds")
