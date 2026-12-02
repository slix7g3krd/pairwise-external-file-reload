import pytest
import desktop.filereload as mod

CASES = [
    ("efr_version_compare", (1,)),
    ("efr_conflict_merge", (1,)),
    ("efr_delete_block", (1,)),
    ("efr_watch_rebind", (1,)),
    ("efr_read_after_write", (1,)),
    ("efr_prompt_throttle", (1,)),
    ("load_filereload", (1,)),
    ("build_filereload", (1,)),
    ("render_filereload", (1,)),
    ("validate_filereload", (1,)),
    ("metrics_filereload", (1,)),
    ("audit_filereload", (1,)),
    ("fallback_filereload", (1,)),
    ("determinism_filereload", (1,)),
    ("replay_filereload", (1,)),
]

@pytest.mark.parametrize("fn_name,args", CASES)
def test_contract(fn_name, args):
    fn = getattr(mod, fn_name)
    assert fn(*args) is not None
