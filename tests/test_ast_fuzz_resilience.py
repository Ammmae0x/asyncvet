"""Deterministic stdlib AST fuzz & crash-resilience suite for asyncvet."""

from __future__ import annotations

import random
import sys
import textwrap
from pathlib import Path

import pytest

from asyncvet.analyzer import analyze_paths
from asyncvet.callgraph import find_transitive_blocking_calls
from asyncvet.config import AsyncVetConfig
from asyncvet.indexer import discover_python_files, index_project


def _generate_fuzz_module(seed: int, *, include_pep695: bool) -> str:
    """Deterministically generate valid Python 3.11+ code stressing tricky AST forms."""
    rng = random.Random(seed)  # noqa: S311
    blocks: list[str] = [
        "from __future__ import annotations",
        "import asyncio",
        "import time",
        "from contextlib import asynccontextmanager",
    ]

    if include_pep695:
        blocks.append(
            textwrap.dedent(
                """
                type Box[T] = list[T]

                def identity[T](value: T) -> T:
                    return value

                class GenericBox[T]:
                    def __init__(self, item: T) -> None:
                        self.item = item
                """
            ).strip()
        )

    templates = [
        # Structural match/case with guards and `as` patterns inside async def
        lambda idx: textwrap.dedent(
            f"""
            async def match_worker_{idx}(payload):
                match payload:
                    case {{"kind": "sleep", "secs": secs}} as matched if secs > 0:
                        await asyncio.sleep(0)
                        return matched
                    case [first, *rest] as seq if len(seq) > 1:
                        return first, rest
                    case _ as fallback:
                        return fallback
            """
        ).strip(),
        # try/except* nested inside async for and async with
        lambda idx: textwrap.dedent(
            f"""
            @asynccontextmanager
            async def _cm_{idx}():
                yield [1, 2]

            async def _aiter_{idx}():
                for i in range(2):
                    yield i

            async def trystar_worker_{idx}():
                async with _cm_{idx}() as items:
                    async for item in _aiter_{idx}():
                        try:
                            if item < 0:
                                raise ExceptionGroup("eg", [ValueError(item)])
                        except* ValueError as eg:
                            _ = (items, eg)
                        except* KeyError:
                            pass
            """
        ).strip(),
        # Walrus assignments in list/dict/set comprehensions and lambdas
        lambda idx: textwrap.dedent(
            f"""
            async def walrus_worker_{idx}(nums):
                doubled = [y for n in nums if (y := n * 2) > 0]
                mapped = {{k: v for n in nums if (k := str(n)) and (v := n + 1)}}
                unique = {{z for n in nums if (z := n % 3) >= 0}}
                fn = lambda x: (t := x + 1) + t
                return doubled, mapped, unique, fn(1)
            """
        ).strip(),
        # Deeply nested classes, closures, and dynamic metaclasses
        lambda idx: textwrap.dedent(
            f"""
            class Meta_{idx}(type):
                def __new__(mcls, name, bases, ns):
                    return super().__new__(mcls, name, bases, ns)

            Dyn_{idx} = type("Dyn_{idx}", (), {{"value": {idx}}})

            class Outer_{idx}(metaclass=Meta_{idx}):
                class Inner_{idx}:
                    async def method_{idx}(self):
                        def level1(a):
                            def level2(b):
                                return (lambda c: a + b + c)(1)
                            return level2(2)
                        return level1(3)
            """
        ).strip(),
        # Sync helper calling blocking function to exercise callgraph resolution
        lambda idx: textwrap.dedent(
            f"""
            def _sync_leaf_{idx}():
                time.sleep(0.01)

            def _sync_mid_{idx}():
                return _sync_leaf_{idx}()

            async def async_caller_{idx}():
                return _sync_mid_{idx}()
            """
        ).strip(),
    ]

    chosen = [templates[rng.randrange(len(templates))](i) for i in range(8)]
    blocks.extend(chosen)
    return "\n\n".join(blocks) + "\n"


def _exercise_pipeline(root: Path) -> None:
    cfg = AsyncVetConfig()
    files = discover_python_files([root], root, cfg)
    index = index_project(files, root, cfg)
    hits, nested = find_transitive_blocking_calls(
        index,
        max_depth=5,
        extra_blocking=frozenset(),
        safe_calls=frozenset(),
    )
    assert isinstance(hits, list)
    assert isinstance(nested, list)
    report = analyze_paths([root], config=cfg, root=root)
    assert report.files_scanned >= 0


@pytest.mark.parametrize("seed", [101, 202, 303, 404, 505])
def test_deterministic_ast_fuzz_modules_never_crash(tmp_path: Path, seed: int) -> None:
    include_pep695 = sys.version_info >= (3, 12)
    source = _generate_fuzz_module(seed, include_pep695=include_pep695)
    mod = tmp_path / f"fuzz_{seed}.py"
    mod.write_text(source, encoding="utf-8")

    _exercise_pipeline(tmp_path)


def test_pep695_syntax_handled_cleanly_across_python_versions(tmp_path: Path) -> None:
    pep695_src = textwrap.dedent(
        """
        type Alias[T] = dict[str, T]

        def wrap[T](item: T) -> list[T]:
            return [item]

        async def use_generic[T](item: T) -> Alias[T]:
            return {"value": item}
        """
    )
    (tmp_path / "pep695_mod.py").write_text(pep695_src, encoding="utf-8")
    _exercise_pipeline(tmp_path)


def test_cyclic_star_imports_empty_and_syntax_error_siblings(tmp_path: Path) -> None:
    pkg = tmp_path / "cyclic_pkg"
    pkg.mkdir()
    (pkg / "__init__.py").write_text("", encoding="utf-8")
    (pkg / "empty.py").write_text("", encoding="utf-8")
    (pkg / "comments_only.py").write_text("# only comments\n# second line\n", encoding="utf-8")
    (pkg / "mod_a.py").write_text(
        textwrap.dedent(
            """
            from cyclic_pkg.mod_b import *  # noqa: F403

            async def entry_a():
                return helper_b()
            """
        ),
        encoding="utf-8",
    )
    (pkg / "mod_b.py").write_text(
        textwrap.dedent(
            """
            from cyclic_pkg.mod_a import *  # noqa: F403
            import time

            def helper_b():
                time.sleep(0.01)
                return 1
            """
        ),
        encoding="utf-8",
    )
    (pkg / "broken_syntax.py").write_text(
        "# valid utf-8 café\ndef broken(:\n    pass\n",
        encoding="utf-8",
    )

    cfg = AsyncVetConfig()
    files = discover_python_files([tmp_path], tmp_path, cfg)
    assert len(files) == 6
    index = index_project(files, tmp_path, cfg)
    assert index.parse_errors  # broken_syntax.py captured cleanly without crashing
    find_transitive_blocking_calls(
        index,
        max_depth=5,
        extra_blocking=frozenset(),
        safe_calls=frozenset(),
    )
    report = analyze_paths([tmp_path], config=cfg, root=tmp_path)
    assert report.files_scanned >= 5
