"""Every mixed-rw config's description comes from the config, and says the same thing for both legs of a cell
up to where the values live."""

import pytest

from scenarios import lib

describe = lib.runner("mixed-rw").describe


def points():
    """Every mixed-rw config point, as (cell id, config)."""
    out = []
    for name in lib.config_names("mixed-rw"):
        try:
            cfg = lib.load("mixed-rw", name)
        except ValueError:
            continue  # an abstract base does not run
        out += [(lib.cell_id(p), p) for p in lib.expand(cfg)]
    return out


POINTS = points()
IDS = [cid for cid, _ in POINTS]


def group_of(cfg):
    return lib.vpb_config("mixed-rw", cfg)["test_groups"][0]


def test_every_config_has_a_point():
    assert len(POINTS) > 40


@pytest.mark.parametrize("cid,cfg", POINTS, ids=IDS)
def test_no_config_writes_its_own_description(cid, cfg):
    raw = lib._read("mixed-rw", cfg["name"])
    assert (
        "description" not in raw
    ), f"{cid}: descriptions are generated, not written in the config"


@pytest.mark.parametrize("cid,cfg", POINTS, ids=IDS)
def test_description_is_the_generated_one(cid, cfg):
    assert group_of(cfg)["description"] == describe(cfg)


@pytest.mark.parametrize("cid,cfg", POINTS, ids=IDS)
def test_description_states_the_data_set_and_where_it_lives(cid, cfg):
    got = describe(cfg)
    read = int(cfg["read_pct"])
    dist = "Zipfian" if cfg["access_pattern"] == "zipfian" else "Uniform"
    assert got.startswith(f"{dist} {read}/{100 - read} mixed read/write, ")
    assert f"{int(cfg['item_size'])} B" in got
    if cfg.get("tiering"):
        assert got.endswith("on FlashCache")
        assert "maxmemory " in got
    else:
        assert got.endswith("all in memory")
        assert "FlashCache" not in got and "DRAM" not in got


@pytest.mark.parametrize("cid,cfg", POINTS, ids=IDS)
def test_key_count_rounds_the_configs_keyspace(cid, cfg):
    """The key count a description gives is the keyspace the cell runs, to three figures."""
    keys = int(cfg["keyspace"])
    shown = describe(cfg).split(", ")[1].split(" ")[0]
    unit = {"M": 10**6, "K": 10**3}.get(shown[-1], 1)
    num = float(shown[:-1]) if unit > 1 else float(shown)
    assert num * unit == pytest.approx(keys, rel=0.005)


@pytest.mark.parametrize("cid,cfg", POINTS, ids=IDS)
def test_the_sizing_rule_is_in_notes_not_the_description(cid, cfg):
    got = describe(cfg)
    assert "sized" not in got and "fit" not in got
    note = group_of(cfg).get("notes")
    if cfg.get("tiering") and int(cfg.get("hot_pct") or 0):
        assert note and "fit in" in note and f"{int(cfg['hot_pct'])}%" in note
    else:
        assert (
            note is None
        ), f"{cid}: only a tiering config with a hot share has a sizing rule"


def by_id():
    return dict(POINTS)


@pytest.mark.parametrize(
    "name,expected",
    [
        (
            "unif80-v128",
            "Uniform 80/20 mixed read/write, 6.38M keys x 128 B values, all in memory",
        ),
        (
            "unif80-v128-tiering",
            "Uniform 80/20 mixed read/write, 6.38M keys x 128 B values, maxmemory 1023 MiB, "
            "about 20% of values in DRAM and the rest on FlashCache",
        ),
        (
            "zipf80-v5120",
            "Zipfian 80/20 mixed read/write, 785K keys x 5120 B values, all in memory",
        ),
        (
            "zipf80-v5120-tiering",
            "Zipfian 80/20 mixed read/write, 785K keys x 5120 B values, maxmemory 1023 MiB, "
            "about 20% of values in DRAM and the rest on FlashCache",
        ),
        (
            "zipfttl",
            "Zipfian 80/20 mixed read/write, 4M keys x 512 B values, every write expiring after 120 s, "
            "all in memory",
        ),
        (
            "compound.datatype-hash",
            "Uniform 80/20 mixed read/write, 100K hash keys x 10 items of 100 B, all in memory",
        ),
    ],
)
def test_exact_wording(name, expected):
    assert describe(by_id()[name]) == expected


@pytest.mark.parametrize(
    "leg",
    [
        ("unif80-v128", "unif80-v128-tiering"),
        ("unif80-v256", "unif80-v256-tiering"),
        ("unif80-v512", "unif80-v512-tiering"),
        ("unif80-v1024", "unif80-v1024-tiering"),
        ("unif80-v5120", "unif80-v5120-tiering"),
        ("zipf80-v128", "zipf80-v128-tiering"),
        ("zipf80-v256", "zipf80-v256-tiering"),
        ("zipf80-v512", "zipf80-v512-tiering"),
        ("zipf80-v1024", "zipf80-v1024-tiering"),
        ("zipf80-v5120", "zipf80-v5120-tiering"),
    ],
)
def test_both_legs_say_the_same_workload(leg):
    """The two legs run one workload over one data set, so their descriptions differ only in the last part."""
    cells = by_id()
    mem, tier = describe(cells[leg[0]]), describe(cells[leg[1]])
    head = mem[: mem.rindex(", ")]
    assert tier.startswith(head + ", ")
    assert mem.endswith("all in memory")
    assert tier[len(head) + 2 :].startswith("maxmemory ")
