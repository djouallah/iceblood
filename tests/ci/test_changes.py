"""Exercise the decisions the Changes job emits for the platform jobs."""
import unittest

from changes import PLATFORMS, keys, plan


def tree(*files):
    return keys(b"".join(f"100644 blob {oid:040x}\t{path}\0".encode() for path, oid in sorted(files)))


class Changes(unittest.TestCase):
    def test_same_patch_on_new_dependency(self):
        def merged(dependency):
            def revision(version):
                return tree(("pkg/engine/run.blood", version), ("pkg/exec/worker.blood", dependency))
            return plan(revision(1), revision(2), "pull_request", True)

        for job in PLATFORMS:
            self.assertNotEqual(merged(3)[job + "_key"], merged(4)[job + "_key"])

    def test_checks_and_package_contents_invalidate_success(self):
        before = tree(("pkg/engine/run.blood", 1))
        code = ("pkg/engine/run.blood", 2)
        previous = plan(before, tree(code), "pull_request", True)
        for path in ("tests/node/installed.sh", "tests/node/types.ts", "tests/node/check.mjs",
                     "tests/python/check.py", "node/README.md", "python/README.md", "THIRD_PARTY_NOTICES.md",
                     "workspace.blood", "package.lock", ".github/actions/check/action.yml", ".github/workflows/ci.yml"):
            with self.subTest(path=path):
                after = tree(code, (path, 3))
                for job in PLATFORMS:
                    self.assertEqual(plan(tree(code), after, "push", False)[job], "true")
                    self.assertNotEqual(previous[job + "_key"], plan(before, after, "pull_request", True)[job + "_key"])

    def test_notebook_checks_only_invalidate_macos(self):
        for name in ("launch.sh", "buttons.py", "app.sh", "saves.py"):
            result = plan(tree(), tree((f"tests/notebook/{name}", 1)), "pull_request", True)
            self.assertEqual([p for p in PLATFORMS if result[p] == "true"], ["macos"])
            self.assertIn("macos_key", result)

    def test_generator_has_its_own_workspace(self):
        for path in ("apps/site/page.blood", "apps/site/site_tests.blood", "apps/site/build.sh",
                     "apps/site/workspace/package.lock", "apps/site/workspace/workspace.blood"):
            result = plan(tree((path, 1)), tree(), "pull_request", True)
            self.assertEqual([p for p, flag in result.items() if flag == "true"], ["site"])

    def test_docs_and_comparison_scripts_do_not_invalidate_ci(self):
        after = tree(("docs/queries.md", 2), ("tests/quick.sh", 3), ("tests/notebook/check.py", 4))
        self.assertEqual(set(plan(tree(), after, "pull_request", True).values()), {"false"})

    def test_no_green_keys_for_main_forks_or_manual_runs(self):
        head = tree(("apps/iceblood/main.blood", 1))
        for event, same_repo in (("push", True), ("pull_request", False)):
            self.assertEqual(plan(tree(), head, event, same_repo), dict.fromkeys(PLATFORMS, "true") | {"site": "false"})
        self.assertEqual(plan(head, head, "workflow_dispatch", True), dict.fromkeys((*PLATFORMS, "site"), "true"))
