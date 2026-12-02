"""No test may resolve to the host project's real STM, whatever the launching shell exports."""
import os

from nexus_lite import _db
from nexus_lite.memory import stm


def test_stm_root_is_the_tmp_workspace_not_the_host_project():
    ws = _db.get_workspace()
    assert "NEXUS_PROJECT_ID" not in os.environ
    assert "NEXUS_STM_DIR" not in os.environ
    assert stm.get_stm_root(ws) == ws / "stm"
