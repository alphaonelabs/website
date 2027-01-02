"""main.py compiles worker.py part by part. The result must match a normal import."""

import importlib.util
import sys
from pathlib import Path
from types import ModuleType

import pytest

from tests.helpers import load_worker as load_whole_worker

SRC = Path(__file__).resolve().parents[1] / "src"
load_whole_worker()  # installs the stand-ins for the Cloudflare modules


def _main():
    spec = importlib.util.spec_from_file_location("main_under_test", SRC / "main.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


main = _main()


@pytest.fixture
def no_worker(monkeypatch):
    monkeypatch.syspath_prepend(str(SRC))
    monkeypatch.delitem(sys.modules, "worker", raising=False)
    monkeypatch.setitem(sys.modules, "compiled_modules", None)  # ignore a file left by a local build
    yield
    sys.modules.pop("worker", None)


def test_parts_are_small_and_lose_nothing():
    source = (SRC / "worker.py").read_text(encoding="utf-8")
    parts = list(main._parts(source))
    assert "".join(parts) == source
    assert len(parts) > 5
    assert max(map(len, parts)) < 4 * main.PART_SIZE


def test_loaded_worker_matches_a_normal_import(no_worker):
    loaded = main.load_worker()
    assert main.load_worker() is loaded is sys.modules["worker"]

    whole = ModuleType("worker")
    whole.__file__ = loaded.__file__
    exec(compile((SRC / "worker.py").read_text(encoding="utf-8"), loaded.__file__, "exec"), whole.__dict__)
    names = {n for n in vars(whole) if n != "__builtins__"}
    assert names <= set(vars(loaded))
    for name in names:
        ours, theirs = getattr(loaded, name), getattr(whole, name)
        code = getattr(theirs, "__code__", None)
        if code is not None:
            # Not co_code: Python words module calls differently when the import is in another part.
            assert ours.__code__.co_names == code.co_names, name
            assert ours.__code__.co_varnames == code.co_varnames, name
            assert ours.__code__.co_firstlineno == code.co_firstlineno, name


def test_cut_inside_a_string_or_after_a_decorator(monkeypatch):
    monkeypatch.setattr(main, "PART_SIZE", 1)
    source = (
        'TEXT = """\ndef not_code():\nclass Nor This\n"""\n'
        "def double(fn):\n    return lambda: fn() * 2\n\n"
        "@double\ndef four():\n    return 2\n"
    )
    namespace = {}
    main._run_in_parts(source, "x.py", namespace)
    assert namespace["TEXT"] == "\ndef not_code():\nclass Nor This\n"
    assert namespace["four"]() == 4


def test_real_syntax_errors_are_reported():
    with pytest.raises(SyntaxError):
        main._run_in_parts("a = 1\ndef broken(:\n    pass\n", "x.py", {})


def test_failed_load_is_not_kept(no_worker, monkeypatch):
    def fail(*_args):
        raise RuntimeError("boom")

    monkeypatch.setattr(main, "_run_in_parts", fail)
    with pytest.raises(RuntimeError):
        main.load_worker()
    assert "worker" not in sys.modules


# --- modules compiled before the deploy ---

def _build():
    spec = importlib.util.spec_from_file_location("compile_worker", SRC.parent / "scripts" / "compile_worker.py")
    script = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(script)
    return script.build()


@pytest.fixture
def compiled(no_worker, monkeypatch):
    saved = ModuleType("compiled_modules")
    exec(_build(), saved.__dict__)
    monkeypatch.setitem(sys.modules, "compiled_modules", saved)
    monkeypatch.setattr(sys, "meta_path", list(sys.meta_path))
    for name in list(saved.HASHES):
        monkeypatch.delitem(sys.modules, name, raising=False)
    yield saved
    for name in saved.HASHES:
        sys.modules.pop(name, None)


def test_compiled_modules_are_used_and_match_the_source(compiled, monkeypatch):
    monkeypatch.setattr(main, "_run_in_parts", lambda *a: pytest.fail("compiled the source again"))
    loaded = main.load_worker()
    assert main.load_worker() is loaded is sys.modules["worker"]
    assert isinstance(loaded.__loader__, main.CompiledModules)
    assert isinstance(loaded.mentorship.__loader__, main.CompiledModules)
    whole = compile((SRC / "worker.py").read_text(encoding="utf-8"), "worker.py", "exec", dont_inherit=True)
    assert loaded.__loader__.modules["worker"] == whole


@pytest.mark.parametrize("field,value", [
    ("MAGIC", b"another Python"),
    ("HASHES", {"worker": b"older source"}),
    ("DATA", b"damaged"),
])
def test_source_is_compiled_when_the_compiled_modules_do_not_fit(compiled, field, value):
    setattr(compiled, field, value)
    loaded = main.load_worker()
    assert not isinstance(loaded.__loader__, main.CompiledModules)
    assert callable(loaded.on_fetch)


def test_failed_load_of_compiled_modules_can_be_retried(compiled, monkeypatch):
    hooks = list(sys.meta_path)
    with monkeypatch.context() as patch:
        patch.setattr(main.CompiledModules, "exec_module", lambda *a: (_ for _ in ()).throw(RuntimeError("boom")))
        with pytest.raises(RuntimeError):
            main.load_worker()
    assert sys.meta_path == hooks
    assert callable(main.load_worker().on_fetch)
