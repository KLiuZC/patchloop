from patchloop.eval import read_id_file
from patchloop.eval_splits import PRODUCT_SMOKE_ID, SPLIT_DIR, leakage_errors, main, parse_list


def test_committed_lists_do_not_leak(tmp_path):
    dev = parse_list(SPLIT_DIR / "dev100.txt")
    test = parse_list(SPLIT_DIR / "test400.txt")
    used = parse_list(SPLIT_DIR / "used94.txt")
    assert leakage_errors(dev, test, used) == []
    assert PRODUCT_SMOKE_ID not in set(dev) | set(test) | set(used)
    leaked = leakage_errors(dev, [*test, dev[0]], used)
    assert leaked
    assert main(["--check"]) == 0
    id_file = tmp_path / "ids.txt"
    id_file.write_text("# comment\n\n" + "\t".join([dev[0], "repo", "1", "easy", "a" * 40]) + "\n")
    assert read_id_file(id_file) == [dev[0]]
