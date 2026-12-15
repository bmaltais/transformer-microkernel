"""`kernel_key` (scripts/kernel_build.py): what `./build.sh` compares to skip the kernel compile when nothing it is made from changed."""
import os
import shutil
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts"))
from kernel_build import kernel_key

from tmk.kernel import BUILTINS_DIR


def test_the_kernel_key_follows_what_the_kernel_is_made_from(tmp_path):
    b = tmp_path / "builtins"
    shutil.copytree(BUILTINS_DIR, b)
    key = kernel_key()
    assert kernel_key(builtins_dir=b) == key                       # the same files anywhere: the same key
    assert kernel_key(lane=True) != key and kernel_key(opt="-O2") != key
    (b / "app.c").write_text((b / "app.c").read_text() + "\n")
    assert kernel_key(builtins_dir=b) != key                       # a builtin changed
    shutil.copytree(BUILTINS_DIR, tmp_path / "again")
    (tmp_path / "again" / "builtins-lane.txt").write_text("nothing\n")
    assert kernel_key(builtins_dir=tmp_path / "again") != key      # a list changed
