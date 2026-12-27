"""What both packaged builds contain: program resources, Google client, notices and the file manifest."""
import io
import json
import os
import shutil
import sys
import tempfile
import traceback
import unittest
import zipfile
from contextlib import redirect_stderr, redirect_stdout
from hashlib import sha256
from importlib.metadata import distributions
from pathlib import Path
from unittest.mock import patch

from qt_delivery import build_linux_layout, build_windows, package_common
from qt_delivery.verify_notices import notice_problems

ROOT = Path(__file__).resolve().parents[1]
RESOURCES = ("assets", "LICENSE", "THIRD_PARTY_NOTICES.md", "app_qt.py")


class PackageContentTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.site_packages = self.root / "site-packages"
        self.notices = self.root / "notices"
        self.interpreter = self.root / "LICENSE.txt"
        self.interpreter.write_text("interpreter terms")
        self.enterContext(patch.dict(os.environ))
        for name in ("GOOGLE_OAUTH_CLIENT", "GOOGLE_OAUTH_CLIENT_REQUIRED", "RELEASE_TAG"):
            os.environ.pop(name, None)

    def install(self, name: str, files: dict[str, str], declared: tuple[str, ...] = ()) -> None:
        metadata = f"{name}-1.dist-info/METADATA"
        content = {metadata: self.metadata(name, declared), **files}
        record = f"{name}-1.dist-info/RECORD"
        for path, text in (content | {record: "".join(f"{path},,\n" for path in (*content, record))}).items():
            target = self.site_packages / path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(text)

    @staticmethod
    def metadata(name: str, declared: tuple[str, ...]) -> str:
        return "\n".join([
            "Metadata-Version: 2.4", f"Name: {name}", "Version: 1", *(f"License-File: {text}" for text in declared), "",
        ])

    def installed(self):
        return distributions(path=[str(self.site_packages)])

    def collect(self) -> None:
        package_common.copy_notices(self.notices, self.installed(), self.interpreter)

    def collected(self) -> set[str]:
        root = self.notices / "distributions"
        return {path.relative_to(root).as_posix() for path in root.rglob("*") if path.is_file()}

    def test_every_licence_form_is_collected_and_confirmed_by_the_file_check(self):
        self.install("current", {
            "current/LICENSES.py": "code", "current/licenses/data.txt": "not a licence",
            "current-1.dist-info/licenses/deep/AUTHORS": "authors",
        }, ("deep/AUTHORS",))
        self.install("older", {
            "older-1.dist-info/LICENCE.rst": "terms", "older-1.dist-info/AUTHORS.txt": "authors",
        }, ("LICENCE.rst", "AUTHORS.txt"))
        self.install("vendoring", {
            "vendoring/config/NOTICE": "notice", "vendoring/_vendor/plain/COPYING": "terms",
            "vendoring/_vendor/inner-2.dist-info/METADATA": self.metadata("inner", ("CREDITS",)),
            "vendoring/_vendor/inner-2.dist-info/CREDITS": "credits",
        })
        self.install("PySide6_Essentials", {"PySide6/__init__.py": "", "../../bin/tool": ""})
        self.collect()
        package_common.copy_tracked_licenses("velopack", self.notices)
        self.assertEqual({
            "current/current-1.dist-info/METADATA",
            "current/current-1.dist-info/licenses/deep/AUTHORS",
            "older/older-1.dist-info/METADATA",
            "older/older-1.dist-info/LICENCE.rst",
            "older/older-1.dist-info/AUTHORS.txt",
            "vendoring/vendoring-1.dist-info/METADATA",
            "vendoring/vendoring/config/NOTICE",
            "vendoring/vendoring/_vendor/plain/COPYING",
            "vendoring/vendoring/_vendor/inner-2.dist-info/METADATA",
            "vendoring/vendoring/_vendor/inner-2.dist-info/CREDITS",
            "PySide6_Essentials/PySide6_Essentials-1.dist-info/METADATA",
        }, self.collected())
        self.assertEqual("interpreter terms", (self.notices / "python/LICENSE.txt").read_text())
        for name in ("LGPL-3.0.txt", "GPL-3.0.txt"):
            self.assertEqual(
                (ROOT / "qt_delivery/licenses/qt" / name).read_bytes(), (self.notices / "qt" / name).read_bytes(),
            )
        self.assertEqual((16, []), notice_problems(self.site_packages, self.notices, appimage=False))

    def test_file_check_names_every_difference(self):
        self.install("sample", {"sample/LICENSE": "terms", "sample/NOTICE": "notice", "sample/COPYING": "terms"})
        self.collect()
        directory = self.notices / "distributions/sample"
        (directory / "sample/LICENSE").unlink()
        (directory / "sample/COPYING").unlink()
        (directory / "sample/NOTICE").write_text("changed")
        (directory / "sample/EXTRA").write_text("extra")
        (directory / "sample/OTHER").write_text("other")
        (self.notices / "python/LICENSE.txt").unlink()
        (self.notices / "qt/GPL-3.0.txt").unlink()
        (self.notices / "qt/LGPL-3.0.txt").write_text("changed")
        (self.notices / "qt/deep").mkdir()
        (self.notices / "qt/deep/EXTRA").write_text("extra")
        package_common.copy_tracked_licenses("appimage-runtime", self.notices)
        runtime = self.notices / "appimage-runtime"
        for path in runtime.iterdir():
            if path.name not in ("PROVENANCE.md", "musl-COPYRIGHT.txt"):
                path.unlink()
        problems = [
            "different: qt/LGPL-3.0.txt", "different: sample/sample/NOTICE",
            "missing: licence of the Python interpreter", "missing: qt/GPL-3.0.txt",
            "missing: sample/COPYING", "missing: sample/LICENSE",
            "surplus: qt/deep/EXTRA", "surplus: sample/sample/EXTRA", "surplus: sample/sample/OTHER",
        ]
        self.assertEqual((9, sorted([
            *problems, "surplus: appimage-runtime/PROVENANCE.md", "surplus: appimage-runtime/musl-COPYRIGHT.txt",
            "missing: velopack/LICENSE.txt", "missing: velopack/PROVENANCE.md",
        ])), notice_problems(self.site_packages, self.notices, appimage=False))
        self.assertEqual((17, sorted([*problems, *(f"missing: appimage-runtime/{name}" for name in (
            "libfuse-LGPL2.txt", "libfuse-LICENSE.txt", "mimalloc-LICENSE.txt", "squashfuse-LICENSE.txt",
            "type2-runtime-LICENSE.txt", "type2-runtime-header.txt", "zlib-LICENSE.txt", "zstd-LICENSE.txt",
        ))])), notice_problems(self.site_packages, self.notices, appimage=True))

    def test_incomplete_notices_stop_the_build(self):
        cases = (
            ("no licence text", {}, ()),
            ("declared License-File", {"sample/LICENSE": "terms"}, ("ABSENT",)),
            ("unsafe licence path", {"../LICENSE": "terms"}, ()),
        )
        for number, (expected, files, declared) in enumerate(cases):
            with self.subTest(expected=expected):
                self.site_packages = self.root / f"case-{number}/site-packages"
                self.notices = self.root / f"case-{number}/notices"
                self.install("sample", files, declared)
                with self.assertRaisesRegex(RuntimeError, expected):
                    self.collect()
        self.site_packages = self.root / "complete"
        self.install("complete", {"complete/LICENSE": "terms"})
        self.interpreter.unlink()
        with self.assertRaisesRegex(RuntimeError, "interpreter"):
            self.collect()

    def test_tracked_licence_texts_must_match_their_index(self):
        for name in ("qt", "appimage-runtime", "velopack"):
            package_common.copy_tracked_licenses(name, self.notices)
        tracked = self.root / "licenses"
        for change in (Path.unlink, lambda path: path.write_text("changed")):
            shutil.copytree(ROOT / "qt_delivery/licenses", tracked, dirs_exist_ok=True)
            change(tracked / "appimage-runtime/libfuse-LGPL2.txt")
            with (
                patch.object(package_common, "TRACKED_LICENSES", tracked),
                self.assertRaisesRegex(RuntimeError, "libfuse-LGPL2.txt"),
            ):
                package_common.copy_tracked_licenses("appimage-runtime", self.notices)

    def build(
        self, module, freeze=lambda _command: None, translation: str = "qtbase_uk.qm",
    ) -> tuple[Path, list[str]]:
        """Run a builder in a copy of the tracked material, with PyInstaller and ELF tools replaced."""
        root = Path(tempfile.mkdtemp(dir=self.root))
        for name in RESOURCES:
            source = ROOT / name
            shutil.copytree(source, root / name) if source.is_dir() else shutil.copy2(source, root / name)
        commands = []
        qt = "_internal/PySide6/Qt"

        def run(command, **_options):
            commands.append(command)
            if command[2] == "PyInstaller":
                freeze(command)
                program = root / "dist/UtilityTracker"
                for path in (
                    "UtilityTracker", f"{qt}/lib/libQt6Gui.so.6", f"{qt}/plugins/platforms/libqxcb.so",
                    f"{qt}/plugins/platformthemes/libqgtk3.so",
                    f"{qt}/plugins/platformthemes/libqxdgdesktopportal.so", f"{qt}/translations/{translation}",
                ):
                    (program / path).parent.mkdir(parents=True, exist_ok=True)
                    (program / path).write_text(path)
            else:
                self.assertEqual([sys.executable, "-m", "qt_delivery.bundle_linux_dependencies"], command)
                library = root / "AppDir/usr/bin/UtilityTracker" / qt / "lib/libQt6Gui.so.6"
                library.write_text("patched")
                library.with_name("libxcb-cursor.so.0").write_text("bundled")

        with (
            patch.object(module, "ROOT", root), patch("subprocess.run", side_effect=run),
            patch.object(package_common, "distributions", self.installed),
            patch.object(package_common, "_interpreter_license", return_value=self.interpreter),
        ):
            module.main()
        return root, commands[0]

    def assert_manifest(self, program: Path, notices: Path) -> set[str]:
        lines = (notices / "FILES.sha256").read_text(encoding="utf-8").splitlines()
        manifest = {name: digest for digest, name in (line.split("  ", 1) for line in lines)}
        self.assertEqual(len(lines), len(manifest))
        self.assertEqual({
            path.relative_to(program).as_posix(): sha256(path.read_bytes()).hexdigest()
            for path in program.rglob("*") if path.is_file() and notices not in path.parents
        }, manifest)
        return set(manifest)

    def test_both_builds_carry_the_same_content_and_list_their_final_files(self):
        self.install("sample", {"sample/LICENSE": "terms"})
        contents, notice_sets = [], []
        for module in (build_windows, build_linux_layout):
            with self.subTest(module=module.__name__):
                root, command = self.build(module)
                self.assertEqual([sys.executable, "-m", "PyInstaller"], command[:3])
                self.assertEqual(str(root / "app_qt.py"), command[-1])
                self.assertEqual(module is build_windows, "--windowed" in command)
                platform_options = ["--windowed", "--icon", str(root / "assets/icon-light.ico")]
                if module is build_windows:
                    start = command.index("--windowed")
                    self.assertEqual(platform_options, command[start:start + 3])
                    del command[start:start + 3]
                    # Velopack answers the installer before the program imports Qt.
                    start = command.index("--runtime-hook")
                    self.assertEqual(ROOT / "qt_delivery/windows_start.py", Path(command[start + 1]))
                    del command[start:start + 2]
                contents.append([option.replace(str(root), "") for option in command])
                if module is build_windows:
                    unpacked = self.root / "unpacked"
                    with zipfile.ZipFile(root / "dist/UtilityTracker-windows-portable.zip") as archive:
                        archive.extractall(unpacked)
                    program = unpacked / "UtilityTracker"
                    notices = program / "licenses"
                else:
                    program = root / "AppDir/usr/bin/UtilityTracker"
                    notices = root / "AppDir/usr/share/licenses/UtilityTracker"
                    self.assertEqual(
                        (ROOT / "assets/icon-light.svg").read_bytes(), (root / "AppDir/utilitytracker.svg").read_bytes(),
                    )
                files = self.assert_manifest(program, notices)
                self.assertEqual(module is build_windows, any("libqgtk3" in name for name in files))
                appimage = module is build_linux_layout
                self.assertEqual(
                    (15 if appimage else 7, []), notice_problems(self.site_packages, notices, appimage=appimage),
                )
                notice_sets.append({path.name for path in notices.iterdir()})
        self.assertEqual(contents[0], contents[1])
        separator = os.pathsep
        for option in (
            "tzdata", f"/assets/icons/lucide{separator}assets/icons/lucide",
            f"/assets/icons/adwaita{separator}assets/icons/adwaita", f"/assets/logo-light.svg{separator}assets",
            f"/assets/logo-dark.svg{separator}assets", f"/assets/icon-light.svg{separator}assets", f"/LICENSE{separator}.",
            f"/THIRD_PARTY_NOTICES.md{separator}.",
        ):
            self.assertIn(option, contents[0])
        self.assertEqual(({"velopack"}, {"appimage-runtime"}), (
            notice_sets[0] - notice_sets[1], notice_sets[1] - notice_sets[0],
        ))

    def test_package_without_the_ukrainian_texts_of_qt_stops_the_build(self):
        for module in (build_windows, build_linux_layout):
            with self.subTest(module=module.__name__), self.assertRaisesRegex(RuntimeError, "qtbase_uk.qm"):
                self.build(module, translation="qtbase_de.qm")

    def test_package_has_the_version_of_an_exact_release_tag_or_none(self):
        self.install("sample", {"sample/LICENSE": "terms"})
        invalid = "not an exact"
        for module in (build_windows, build_linux_layout):
            for tag, expected, error in (
                (None, [], None), ("", [], None), ("v1.20.3", [("1.20.3\n", ".")], None),
                *((tag, [], invalid) for tag in ("1.20.3", "v1.20", "v1.20.3-rc1", "v01.20.3", "v1.20.3\n", "main")),
            ):
                bundled = []

                def freeze(command, bundled=bundled):
                    for option in command:
                        source, _, target = option.rpartition(os.pathsep)
                        if Path(source).name == "VERSION":
                            bundled.append((Path(source).read_text(encoding="utf-8"), target))

                with self.subTest(module=module.__name__, tag=tag), redirect_stdout(io.StringIO()), \
                        patch.dict(os.environ, {} if tag is None else {"RELEASE_TAG": tag}):
                    if error is None:
                        self.build(module, freeze)
                    else:
                        with self.assertRaisesRegex(RuntimeError, error):
                            self.build(module, freeze)
                    self.assertEqual(expected, bundled)

    def test_google_client_of_the_build_is_validated_bundled_and_never_shown(self):
        self.install("sample", {"sample/LICENSE": "terms"})
        temporary = self.root / "temporary"
        temporary.mkdir()
        self.enterContext(patch("tempfile.tempdir", str(temporary)))
        client = json.dumps({"installed": {"client_id": "SENTINEL-id", "client_secret": "SENTINEL-secret"}})
        invalid = "not the client file"
        cases = (
            (None, False, None), (None, True, "GOOGLE_OAUTH_CLIENT, which is missing"),
            ("", False, None), ("", True, "GOOGLE_OAUTH_CLIENT, which is missing"),
            (client, False, None), (client, True, None), (client, True, "PyInstaller failed"),
            *((content, required, invalid) for required in (False, True) for content in (
                "SENTINEL", '{"web": {"client_id": "SENTINEL"}}', '{"installed": {"client_secret": "SENTINEL"}}',
                '{"installed": {"client_id": " \\t\\n", "client_secret": "SENTINEL"}}',
                "SENTINEL\udcff", " ",
            )),
        )
        for module in (build_windows, build_linux_layout):
            for content, required, error in cases:
                bundled = []

                def freeze(command, error=error, bundled=bundled):
                    for option in command:
                        source, _, target = option.rpartition(os.pathsep)
                        if source.endswith("google-client.json"):
                            self.assertTrue(Path(source).is_relative_to(temporary))
                            bundled.append((Path(source).read_text(encoding="utf-8"), target))
                    if error is not None:
                        raise RuntimeError("PyInstaller failed")

                with self.subTest(module=module.__name__, content=content, required=required, error=error):
                    environment = {"GOOGLE_OAUTH_CLIENT_REQUIRED": str(required).lower()}
                    if content is not None:
                        environment["GOOGLE_OAUTH_CLIENT"] = content
                    shown = io.StringIO()
                    with patch.dict(os.environ, environment), redirect_stdout(shown), redirect_stderr(shown):
                        try:
                            _root, command = self.build(module, freeze)
                            shown.write(" ".join(command))
                            failure = None
                        except RuntimeError as raised:
                            failure = str(raised)
                            shown.write("".join(traceback.format_exception(raised)))
                    if error is None:
                        self.assertIsNone(failure)
                    else:
                        self.assertIn(error, failure or "")
                    # A refused build ends before PyInstaller starts.
                    self.assertEqual([(client, ".")] if content == client else [], bundled)
                    self.assertEqual(not content and not required, "does not include Google Drive" in shown.getvalue())
                    self.assertNotIn("SENTINEL", shown.getvalue())
                    self.assertEqual([], list(temporary.iterdir()))


if __name__ == "__main__":
    unittest.main()
